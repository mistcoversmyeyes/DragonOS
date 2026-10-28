from pathlib import Path
import os,sys,time,json,socket,select,subprocess,re,csv,hashlib,traceback,codecs

out=Path(Path('/tmp/lmbench-shared-output').read_text().strip())
raw=Path(Path('/tmp/lmbench-shared-runtime').read_text().strip())
manifest=json.loads((out/'manifest.json').read_text())
inputs=json.loads((out/'inputs.json').read_text())
rows={};phase_results=[];phase=None;case=None;last_case=None;proc=None
start=time.monotonic();last_progress=start;last_data=start;case_start=None;panic_at=None
initialized=False;preflight=False;reason='';pending='';completed=False
ansi=re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
decoder=codecs.getincrementaldecoder('utf-8')(errors='replace')
events=(out/'guard-events.jsonl').open('a',buffering=1)

def atomic(path,data):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,indent=2,ensure_ascii=False));tmp.replace(path)

def event(kind,**data):
    record={'time':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'event':kind,**data}
    events.write(json.dumps(record,ensure_ascii=False)+'\n');print(json.dumps(record,ensure_ascii=False),flush=True)

def render():
    data=list(rows.values());atomic(out/'results.json',data)
    fields=['test_case_name','mode','is_able_to_run','reason_of_block','status']
    with (out/'results.csv').open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(data)
    lines=['# LMbench 同 VM 连续运行：阻塞检查','',f"提交 `{manifest['head']}`；2 GiB / 2 vCPU；samples=1，timeout=120s，warmup=0。",'',
           '同一个 VM 和可写 qcow2 镜像贯穿全部阶段；fixture 只初始化一次，最后统一清理。保留前序测试的内存和文件系统影响。旧隔离实验结果不混入此表。','',
           '| test_case_name | 逐项连续运行 | 43 项全量 | 48 项全量 | 阻塞原因 |','|---|---|---|---|---|']
    for name in manifest['all']:
        cells=[];reasons=[]
        for mode in ['individual','full-active','full-all']:
            row=rows.get((mode,name))
            if mode=='full-active' and name not in manifest['active']:cells.append('不在清单');continue
            if row is None:cells.append('待运行');continue
            cells.append('通过' if row['is_able_to_run'] else '受阻')
            if row['reason_of_block']:reasons.append(mode+': '+row['reason_of_block'].replace('|','/').replace('\n',' ')[:500])
        lines.append('| `'+name+'` | '+' | '.join(cells)+' | '+'; '.join(reasons)+' |')
    (out/'report.md').write_text('\n'.join(lines)+'\n')

def status(state='running'):
    stats={mode:{'observed':sum(k[0]==mode for k in rows),'passed':sum(k[0]==mode and r['is_able_to_run'] for k,r in rows.items()),
                 'blocked':sum(k[0]==mode and not r['is_able_to_run'] for k,r in rows.items())} for mode in ['individual','full-active','full-all']}
    atomic(out/'status.json',{'state':state,'guard_pid':os.getpid(),'qemu_pid':proc.pid if proc else None,'phase':phase,
                            'current_case':case,'last_case':last_case,'completed_phases':len(phase_results),'groups':stats,
                            'initialized':initialized,'elapsed_s':round(time.monotonic()-start),'reason':reason,
                            'writable_image':inputs['writable_session_image'],'evidence':str(out)})

old=Path(manifest['previous_isolated_attempt'])
template=json.loads((old/'runs/001-case-mem_copy_bw/qemu-argv.json').read_text())
cmd=template[:]
cmd[cmd.index('-kernel')+1]=str(raw/'kernel.elf')
cmd[cmd.index('-append')+1]='console=/dev/hvc0 rw init=/bin/busybox init AUTO_TEST=benchmark BENCHMARK_TEST_DIR=/opt/lmbench-session/entry loglevel=4'
cmd[cmd.index('-monitor')+1]=f'unix:{raw}/monitor.sock,server=on,wait=off'
cmd[cmd.index('-chardev')+1]=f'socket,id=audit,path={raw}/console.sock,server=on,wait=on,logfile={out}/serial-qemu.txt'
cmd[cmd.index('-drive')+1]=f'id=disk,file={raw}/session.qcow2,if=none,format=qcow2'
(out/'qemu-argv.json').write_text(json.dumps(cmd,indent=2))
sock=None;render()
try:
    with (out/'qemu.log').open('wb') as qlog,(out/'serial.bin').open('wb',buffering=0) as serial,(out/'serial-readable.txt').open('w',buffering=1) as readable:
        proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=qlog,stderr=qlog,start_new_session=True)
        (out/'qemu.pid').write_text(str(proc.pid));event('session_start',head=manifest['head'],qemu_pid=proc.pid)
        console=raw/'console.sock'
        while not console.exists():
            if proc.poll() is not None:raise RuntimeError('QEMU exited before serial socket')
            if time.monotonic()-start>20:raise TimeoutError('serial socket startup')
            time.sleep(.1)
        sock=socket.socket(socket.AF_UNIX);sock.connect(str(console));sock.setblocking(False)
        while True:
            now=time.monotonic()
            if (out/'STOP').exists():reason='stopped_by_user';break
            if select.select([sock],[],[],1)[0]:
                chunk=sock.recv(65536)
                if not chunk:reason='serial_closed';break
                serial.write(chunk);last_data=now
                text=decoder.decode(chunk);readable.write(text);pending+=text
                while '\n' in pending:
                    line,pending=pending.split('\n',1);line=ansi.sub('',line).replace('\r','')
                    if line=='AUDIT_SESSION_PREFLIGHT_END':preflight=True;last_progress=now
                    match=re.match(r'AUDIT_PHASE_BEGIN (.+)$',line)
                    if match:
                        phase=match[1];case=None;case_start=None;last_progress=now
                        event('phase_start',phase=phase)
                    if 'lmbench test environment initialized' in line:initialized=True;last_progress=now
                    match=re.search(r'\[lmbench-runner\] dispatching (\w+)',line)
                    if match:
                        case=match[1];last_case=case;case_start=now;last_progress=now
                        event('case_start',phase=phase,case=case)
                    if 'LMBENCH_JSON ' in line and phase:
                        try:
                            metric=json.loads(line.split('LMBENCH_JSON ',1)[1]);mode='individual' if phase.startswith('individual:') else phase
                            ok=metric['status']=='ok';block=None if ok else '; '.join(str(v) for v in [metric.get('error'),metric.get('raw_tail')] if v)
                            row={'test_case_name':metric['name'],'mode':mode,'is_able_to_run':ok,'reason_of_block':block,'status':metric['status'],'metric':metric}
                            rows[mode,metric['name']]=row;render();event('metric',phase=phase,case=metric['name'],status=metric['status'],reason=block)
                            case=None;case_start=None;last_progress=now
                        except (ValueError,KeyError):event('malformed_metric',line=line[-400:])
                    match=re.match(r'AUDIT_PHASE_END (.+) rc=(\d+)$',line)
                    if match:
                        phase_results.append({'phase':match[1],'rc':int(match[2])});atomic(out/'phases.json',phase_results)
                        event('phase_end',phase=match[1],rc=int(match[2]));phase=None;last_progress=now
                    if 'Kernel Panic Occurred' in line and panic_at is None:panic_at=now;event('kernel_panic',phase=phase,case=case,last_case=last_case)
                    if '[lmbench-runner] ERROR: test environment initialization failed' in line:reason='initialization_failed'
                    if line=='AUDIT_FINAL_CLEANUP_BEGIN':phase='final-cleanup';last_progress=now;event('final_cleanup_begin')
                    if line=='AUDIT_SESSION_END':completed=True
            if panic_at is not None and now-panic_at>5:reason='kernel_panic';break
            if completed:reason='completed';break
            if reason=='initialization_failed':break
            if proc.poll() is not None:reason='qemu_exited';break
            if case_start is not None and now-case_start>180:reason='case_guard_timeout_180s';break
            if not preflight and now-start>240:reason='boot_preflight_timeout_240s';break
            if preflight and not initialized and now-start>480:reason='initialization_timeout_480s';break
            if initialized and case is None and now-last_progress>240:reason='phase_progress_timeout_240s';break
            if now-last_data>300:reason='serial_idle_timeout_300s';break
            if now-start>18000:reason='session_total_timeout_18000s';break
            status()
except BaseException as exc:
    reason='harness_error: '+repr(exc);(out/'exception.txt').write_text(traceback.format_exc())
finally:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:proc.wait(timeout=5)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()
    if sock:sock.close()
    if case and phase and reason!='stopped_by_user':
        mode='individual' if phase.startswith('individual:') else phase
        rows.setdefault((mode,case),{'test_case_name':case,'mode':mode,'is_able_to_run':False,'reason_of_block':reason,'status':'interrupted'})
    render();status('complete' if completed else 'stopped')
    base=Path(inputs['base']);base_ok=hashlib.file_digest(base.open('rb'),'sha256').hexdigest()==inputs['base_sha256']
    summary={'completed':completed,'reason':reason,'phase_at_end':phase,'last_case':last_case,'phase_results':phase_results,'base_unchanged':base_ok,
             'overlay_retained':inputs['writable_session_image'],'preexisting_changes_unchanged':{f:hashlib.sha256((out.parents[1]/f).read_bytes()).hexdigest()==sha for f,sha in manifest['preexisting_hashes'].items()}}
    atomic(out/'summary.json',summary);event('session_end',reason=reason,completed=completed)
