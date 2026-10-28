from pathlib import Path
import os,time,json,socket,select,subprocess,re,csv,hashlib,traceback,codecs,shlex,shutil

ROOT=Path(Path('/tmp/lmbench-shared-output').read_text().strip())
RAW=Path(Path('/tmp/lmbench-shared-runtime').read_text().strip())
MANIFEST=json.loads((ROOT/'manifest.json').read_text())
INPUTS=json.loads((ROOT/'inputs.json').read_text())
ANSI=re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def atomic(path,data):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,indent=2,ensure_ascii=False));tmp.replace(path)

def make_plan(rows):
    plan=[]
    for mode in ['individual','full-active','full-all']:
        names=MANIFEST['active'] if mode=='full-active' else MANIFEST['all']
        missing=[n for n in names if (mode,n) not in rows]
        if missing:plan.append((mode,missing))
    return plan

def guest_script(plan,segment=0):
    setup='''#!/bin/sh
export PATH=/bin:/usr/bin:/usr/local/bin:/usr/sbin:/sbin
export LMBENCH_RUN_TMP=/tmp/lmbench_run
RUNNER=/opt/lmbench-session/runner/run.sh
echo AUDIT_RECOVERY_BEGIN
uname -a
cat /proc/cmdline
mkdir -p /ext4 "$LMBENCH_RUN_TMP"
if ! /bin/busybox mountpoint -q /ext4; then
 mount -o loop /opt/tests/benchmark/lmbench/ext4.img /ext4 || { echo AUDIT_RECOVERY_FAILED_mount; exit 1; }
fi
for audit_path in /ext4/zero_file /ext4/test_file /tmp/zero_file /tmp/test_file; do
 if [ ! -e "$audit_path" ]; then
  echo "AUDIT_RECREATE_MISSING_FIXTURE $audit_path"
  dd if=/dev/zero of="$audit_path" bs=1M count=64 || { echo AUDIT_RECOVERY_FAILED_fixture; exit 1; }
 fi
done
printf '%s\\n' /ext4/zero_file /ext4/test_file /tmp/zero_file /tmp/test_file > "$LMBENCH_RUN_TMP/created_files"
: > "$LMBENCH_RUN_TMP/mounted_ext4"
: > "$LMBENCH_RUN_TMP/created_ext4_dir"
printf '%s\\n' /opt/tests/benchmark/lmbench/ext4.img > "$LMBENCH_RUN_TMP/created_ext4_image"
: > /run/lmbench-audit-fixture-ready
/bin/busybox ip -4 addr show
/bin/busybox ip -4 route show
getent ahostsv4 localhost
sha256sum "$RUNNER"
cat /proc/meminfo
df -h / /ext4 /tmp
df -i / /ext4
echo AUDIT_RECOVERY_END
phase() {
 audit_phase=$1; audit_filter=$2; shift 2
 echo "AUDIT_PHASE_BEGIN $audit_phase"
 sh "$RUNNER" --samples 1 --timeout 120 --warmup 0 "$@" &
 audit_native=$!
 echo "AUDIT_RUNNER_PID $audit_phase $audit_native"
 wait "$audit_native"; audit_rc=$?
 echo "AUDIT_NATIVE_RETURN $audit_phase rc=$audit_rc"
 for audit_file in "$LMBENCH_RUN_TMP"/$audit_filter.*.out "$LMBENCH_RUN_TMP"/$audit_filter.*.rc; do
  [ -f "$audit_file" ] || continue
  echo "AUDIT_FILE_BEGIN $audit_file"; cat "$audit_file"; echo; echo "AUDIT_FILE_END $audit_file"
 done
 cat /proc/meminfo
 df -h / "$LMBENCH_EXT4_DIR" /tmp
 df -i / "$LMBENCH_EXT4_DIR"
 echo "AUDIT_PHASE_END $audit_phase rc=$audit_rc"
}
'''
    # The original unclean loop fixture was observed hanging in mount after
    # recovery. Preserve it untouched; original init.sh creates a separate
    # equally sized fixture inside the same persistent QEMU disk.
    fresh_setup=f'''#!/bin/sh
export PATH=/bin:/usr/bin:/usr/local/bin:/usr/sbin:/sbin
export LMBENCH_RUN_TMP=/tmp/lmbench_run
export LMBENCH_EXT4_DIR=/ext4-recovery-{segment}
export LMBENCH_EXT4_IMAGE=/opt/tests/benchmark/lmbench/ext4-recovery-{segment}.img
RUNNER=/opt/lmbench-session/runner/run.sh
echo AUDIT_RECOVERY_BEGIN
echo "AUDIT_NEW_FIXTURE_PRESERVING_OLD $LMBENCH_EXT4_IMAGE $LMBENCH_EXT4_DIR"
uname -a
cat /proc/cmdline
mkdir -p "$LMBENCH_RUN_TMP"
sh /opt/tests/benchmark/lmbench/init.sh || {{ echo AUDIT_RECOVERY_FAILED_new_fixture; exit 1; }}
: > /run/lmbench-audit-fixture-ready
/bin/busybox ip -4 addr show
/bin/busybox ip -4 route show
getent ahostsv4 localhost
sha256sum "$RUNNER"
cat /proc/meminfo
df -h / "$LMBENCH_EXT4_DIR" /tmp
df -i / "$LMBENCH_EXT4_DIR"
echo AUDIT_RECOVERY_END
'''
    setup=fresh_setup+setup[setup.index('phase() {'):]
    lines=[setup]
    for mode,names in plan:
        if mode=='individual':
            for name in names:lines.append(f'phase individual:{name} {name} --only {name}\n')
        else:
            path=f'/tmp/audit-{mode}-remaining.txt'
            lines.append(f"cat > {path} <<'AUDIT_LIST_EOF'\n"+'\n'.join(names)+'\nAUDIT_LIST_EOF\n')
            lines.append(f"phase {mode} '*' --whitelist {path}\n")
    lines.append('echo AUDIT_SEGMENT_END\n')
    return ''.join(lines)

class Guard:
    def __init__(self):
        self.rows={(r['mode'],r['test_case_name']):dict(r,segment=r.get('segment',0)) for r in json.loads((ROOT/'results.json').read_text())}
        self.segment=1
        while (ROOT/f'continuation-boot-{self.segment+1:02d}').exists():self.segment+=1
        self.phase=None;self.case=None;self.native=None;self.reason='';self.proc=None
        self.started=time.monotonic();self.phase_results=[];self.interventions=[]
        self.events=(ROOT/'continuation-events.jsonl').open('a',buffering=1)

    def event(self,kind,**data):
        record={'time':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'segment':self.segment,'event':kind,**data}
        self.events.write(json.dumps(record,ensure_ascii=False)+'\n');print(json.dumps(record,ensure_ascii=False),flush=True)

    def render(self,state='running'):
        rows=list(self.rows.values());atomic(ROOT/'results.json',rows)
        with (ROOT/'results.csv').open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['test_case_name','mode','is_able_to_run','reason_of_block','status','segment'],extrasaction='ignore')
            writer.writeheader();writer.writerows(rows)
        groups={mode:{'observed':sum(k[0]==mode for k in self.rows),'passed':sum(k[0]==mode and r['is_able_to_run'] for k,r in self.rows.items()),'blocked':sum(k[0]==mode and not r['is_able_to_run'] for k,r in self.rows.items())} for mode in ['individual','full-active','full-all']}
        atomic(ROOT/'status.json',{'state':state,'guard_pid':os.getpid(),'qemu_pid':self.proc.pid if self.proc else None,'phase':self.phase,'current_case':self.case,'segment':self.segment,'groups':groups,'reason':self.reason,'elapsed_s':round(time.monotonic()-self.started),'writable_image':INPUTS['writable_session_image'],'evidence':str(self.boot) if hasattr(self,'boot') else str(ROOT)})
        lines=['# LMbench 阻塞检查（同一可写镜像连续复用）','',f"提交 `{MANIFEST['head']}`，samples=1，timeout=120s，warmup=0，2 GiB / 2 vCPU。",'',
          'QEMU 磁盘持续复用且没有回滚。第一次 VM 因 ramfs 0k 超过 host guard 上限而被终止；恢复时旧 ext4 fixture 重挂也阻塞，故保留旧文件并在同一系统磁盘中新建等大小 fixture。segment>=1 是重启后的续跑，内存与 tmpfs 状态无法跨重启保留。全量若被中断，后续只跑尚未执行条目，不能当作一次连续全量成功。','',
          '| test_case_name | 逐项 | 43 项全量 | 48 项全量 | 阻塞表现 |','|---|---|---|---|---|']
        for name in MANIFEST['all']:
            cells=[];reasons=[]
            for mode in ['individual','full-active','full-all']:
                row=self.rows.get((mode,name))
                if mode=='full-active' and name not in MANIFEST['active']:cells.append('不在清单');continue
                if row is None:cells.append('待运行');continue
                cells.append(('通过' if row['is_able_to_run'] else '受阻')+(f"（段 {row['segment']}）" if row['segment'] else ''))
                if row['reason_of_block']:reasons.append(mode+': '+row['reason_of_block'].replace('|','/').replace('\n',' ')[:450])
            lines.append('| `'+name+'` | '+' | '.join(cells)+' | '+'; '.join(reasons)+' |')
        (ROOT/'report.md').write_text('\n'.join(lines)+'\n')

    def block_current(self,reason):
        if self.case and self.phase:
            mode='individual' if self.phase.startswith('individual:') else self.phase
            self.rows.setdefault((mode,self.case),{'test_case_name':self.case,'mode':mode,'is_able_to_run':False,'reason_of_block':reason,'status':'interrupted','segment':self.segment,'evidence':str(self.boot.relative_to(ROOT))})

    def run_boot(self,plan):
        self.boot=ROOT/f'continuation-boot-{self.segment+1:02d}';self.boot.mkdir()
        runtime=RAW/f'boot-{self.segment+1:02d}';runtime.mkdir(mode=0o700)
        script=guest_script(plan,self.segment);(self.boot/'guest-resume.sh').write_text(script)
        subprocess.run(['sh','-n',str(self.boot/'guest-resume.sh')],check=True)
        cmd=json.loads((ROOT/'qemu-argv.json').read_text())
        cmd[cmd.index('-append')+1]='console=/dev/hvc0 rw init=/bin/busybox init AUTO_TEST=none loglevel=4'
        cmd[cmd.index('-monitor')+1]=f'unix:{runtime}/monitor.sock,server=on,wait=off'
        cmd[cmd.index('-chardev')+1]=f'socket,id=audit,path={runtime}/console.sock,server=on,wait=on,logfile={self.boot}/serial-qemu.txt'
        (self.boot/'qemu-argv.json').write_text(json.dumps(cmd,indent=2))
        self.phase=None;self.case=None;self.native=None;self.reason='';self.event('boot_start',plan=plan)
        sock=None;pending='';started=time.monotonic();last_data=started;progress=started;case_at=None;panic_at=None;probe_at=None;killed_at=None;ack=False;uploaded=False;ready_sent=False;segment_done=False;recovered=False
        decoder=codecs.getincrementaldecoder('utf-8')(errors='replace')
        upload=("cat > /tmp/audit-resume.sh <<'AUDIT_SCRIPT_EOF'\n"+script+"\nAUDIT_SCRIPT_EOF\nsh /tmp/audit-resume.sh </dev/null &\n").encode();upload_index=0
        last_status=0;cleanup_sent=None;self.cleanup_rc=None;cleanup_synced=False;ready_attempt_at=0
        with (self.boot/'qemu.log').open('wb') as qlog,(self.boot/'serial.bin').open('wb',buffering=0) as binary,(self.boot/'serial-readable.txt').open('w',buffering=1) as readable:
          try:
            self.proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=qlog,stderr=qlog,start_new_session=True)
            (self.boot/'qemu.pid').write_text(str(self.proc.pid))
            console=runtime/'console.sock'
            while not console.exists():
                if self.proc.poll() is not None:raise RuntimeError('QEMU exited during startup')
                if time.monotonic()-started>20:raise TimeoutError('console startup')
                time.sleep(.1)
            sock=socket.socket(socket.AF_UNIX);sock.connect(str(console));sock.setblocking(False);sock.sendall(b'\n')
            while True:
                now=time.monotonic()
                if (ROOT/'STOP').exists():self.reason='stopped_by_user';break
                if select.select([sock],[],[],.15)[0]:
                    chunk=sock.recv(65536)
                    if not chunk:self.reason='serial_closed';break
                    binary.write(chunk);last_data=now;text=decoder.decode(chunk);readable.write(text);pending+=text
                    if not ready_sent and ('# ' in pending[-400:] or 'Please press Enter' in pending[-400:]):
                        sock.sendall(b'\nstty -echo; echo AUDIT_CONTROL_READY\n');ready_sent=True;ready_attempt_at=now
                    while '\n' in pending:
                        line,pending=pending.split('\n',1);line=ANSI.sub('',line).replace('\r','').strip()
                        if line=='AUDIT_CONTROL_READY':ack=True
                        if line=='AUDIT_RECOVERY_END':recovered=True;progress=now;self.event('fixture_recovered')
                        if line.startswith('AUDIT_RECOVERY_FAILED'):self.reason=line
                        match=re.match(r'AUDIT_PHASE_BEGIN (.+)',line)
                        if match:self.phase=match[1];self.case=None;self.native=None;progress=now;self.event('phase_start',phase=self.phase)
                        match=re.match(r'AUDIT_RUNNER_PID (.+) (\d+)$',line)
                        if match:self.native=int(match[2]);self.event('runner_pid',phase=match[1],pid=self.native)
                        match=re.search(r'\[lmbench-runner\] dispatching (\w+)',line)
                        if match:self.case=match[1];case_at=now;progress=now;probe_at=None;killed_at=None;self.event('case_start',phase=self.phase,case=self.case)
                        if 'LMBENCH_JSON ' in line and self.phase:
                            try:
                                metric=json.loads(line.split('LMBENCH_JSON ',1)[1]);mode='individual' if self.phase.startswith('individual:') else self.phase;ok=metric['status']=='ok'
                                reason=None if ok else '; '.join(str(x) for x in [metric.get('error'),metric.get('raw_tail')] if x)
                                if killed_at is not None:ok=False;reason='guard killed scoped workload descendants after native timeout did not return; '+(reason or 'numeric output is not accepted after intervention')
                                self.rows[mode,metric['name']]={'test_case_name':metric['name'],'mode':mode,'is_able_to_run':ok,'reason_of_block':reason,'status':'ok' if ok else 'failed','metric':metric,'segment':self.segment,'evidence':str(self.boot.relative_to(ROOT))}
                                self.event('metric',phase=self.phase,case=metric['name'],status='ok' if ok else 'failed',reason=reason);self.case=None;case_at=None;progress=now;probe_at=None;killed_at=None;self.render()
                            except (ValueError,KeyError):self.event('malformed_metric',line=line[-300:])
                        match=re.match(r'AUDIT_PHASE_END (.+) rc=(\d+)',line)
                        if match:self.phase_results.append({'phase':match[1],'rc':int(match[2]),'segment':self.segment});self.event('phase_end',**self.phase_results[-1]);self.phase=None;self.native=None;progress=now
                        if line=='AUDIT_SEGMENT_END':segment_done=True
                        match=re.match(r'AUDIT_FINAL_CLEANUP_RETURN rc=(\d+)$',line)
                        if match:self.cleanup_rc=int(match[1]);progress=now;self.event('final_cleanup_return',rc=self.cleanup_rc)
                        if line=='AUDIT_FINAL_SYNC_END':cleanup_synced=True;segment_done=True;self.event('final_sync_end')
                        if 'Kernel Panic Occurred' in line and panic_at is None:panic_at=now;self.event('panic',phase=self.phase,case=self.case)
                if ack and upload_index<len(upload):
                    part=upload[upload_index:upload_index+192];sent=sock.send(part);upload_index+=sent
                    if upload_index==len(upload):uploaded=True;self.event('script_uploaded',bytes=len(upload))
                if ready_sent and not ack and now-ready_attempt_at>3:
                    sock.sendall(b'\nstty -echo; echo AUDIT_CONTROL_READY\n');ready_attempt_at=now
                control=ROOT/'control-command.txt'
                if control.exists():
                    sock.sendall(control.read_bytes()+b'\n');control.rename(ROOT/f'control-command-sent-{time.time_ns()}.txt')
                if not ready_sent and now-started>5 and int(now-started)%5==0:sock.send(b'\n')
                if case_at and now-case_at>135 and probe_at is None:
                    command=f'echo AUDIT_GUARD_PROBE_BEGIN; cat /proc/meminfo; /bin/busybox ps -o pid,ppid,pgid,stat,args; cat /tmp/lmbench_run/{self.case}.1.out; echo AUDIT_GUARD_PROBE_END\n'
                    sock.sendall(command.encode());probe_at=now;self.event('probe',case=self.case,native_pid=self.native)
                if case_at and now-case_at>155 and killed_at is None and self.native:
                    command='audit_kill_tree() { local node="$1" kid; for kid in $(cat /proc/"$node"/task/"$node"/children 2>/dev/null); do audit_kill_tree "$kid"; done; kill -KILL "$node" 2>/dev/null; }; '
                    command+=f'echo AUDIT_SCOPED_KILL_BEGIN; for p in $(cat /proc/{self.native}/task/{self.native}/children 2>/dev/null); do audit_kill_tree "$p"; done; echo AUDIT_SCOPED_KILL_END\n'
                    sock.sendall(command.encode());killed_at=now;self.interventions.append({'case':self.case,'phase':self.phase,'segment':self.segment,'native_pid':self.native});self.event('scoped_workload_kill',case=self.case,native_pid=self.native)
                if panic_at and now-panic_at>5:self.reason='kernel_panic';break
                if case_at and now-case_at>195:self.reason='case_unresponsive_after_scoped_kill_195s';break
                if segment_done:
                    if not make_plan(self.rows) and cleanup_sent is None:
                        final_command=f'export LMBENCH_RUN_TMP=/tmp/lmbench_run; export LMBENCH_EXT4_DIR=/ext4-recovery-{self.segment}; echo AUDIT_FINAL_CLEANUP_BEGIN; sh /opt/tests/benchmark/lmbench/clean_up.sh; audit_final_rc=$?; echo "AUDIT_FINAL_CLEANUP_RETURN rc=$audit_final_rc"; sync; echo AUDIT_FINAL_SYNC_END\n'
                        sock.sendall(final_command.encode())
                        cleanup_sent=now;segment_done=False;self.phase='final-cleanup';self.case=None;case_at=None;progress=now;self.event('final_cleanup_begin')
                    else:self.reason='segment_completed';break
                if self.reason.startswith('AUDIT_RECOVERY_FAILED'):break
                if self.proc.poll() is not None:self.reason='qemu_exited';break
                if not recovered and now-started>480:self.reason='recovery_timeout_480s';break
                if recovered and self.case is None and now-progress>240:self.reason='phase_progress_timeout_240s';break
                if now-last_data>300:self.reason='serial_idle_timeout_300s';break
                if now-last_status>1:self.render();last_status=now
          except BaseException as exc:
            self.reason='harness_error: '+repr(exc);(self.boot/'exception.txt').write_text(traceback.format_exc())
          finally:
            self.block_current(self.reason)
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
            if sock:sock.close()
            self.event('boot_end',reason=self.reason);self.render()
            atomic(self.boot/'end-state.json',{'reason':self.reason,'phase':self.phase,'case':self.case,'segment':self.segment})
        return segment_done

    def main(self):
        before=set(self.rows)
        while make_plan(self.rows) and self.segment<=12:
            before=set(self.rows);done=self.run_boot(make_plan(self.rows))
            if self.reason=='stopped_by_user':break
            if set(self.rows)==before and not done:break
            self.segment+=1
        finished=not make_plan(self.rows)
        self.reason='complete' if finished else self.reason;self.render('complete' if finished else 'stopped')
        summary={'all_cases_observed':finished,'groups':json.loads((ROOT/'status.json').read_text())['groups'],'base_unchanged':digest(INPUTS['base'])==INPUTS['base_sha256'],
                 'kernel_unchanged':digest(RAW/'kernel.elf')==INPUTS['kernel_sha256'],'writable_image_retained':INPUTS['writable_session_image'],
                 'preexisting_changes_unchanged':{f:digest(ROOT.parents[1]/f)==sha for f,sha in MANIFEST['preexisting_hashes'].items()},
                 'continuation_phases':self.phase_results,'guard_interventions':self.interventions,'restart_segments':self.segment,
                 'remaining':make_plan(self.rows),'final_cleanup_rc':getattr(self,'cleanup_rc',None),'original_guard_error':'Python 3.10 hashlib.file_digest unavailable; separately recovered'}
        atomic(ROOT/'summary.json',summary);self.event('audit_end',finished=finished,remaining=make_plan(self.rows))

if __name__=='__main__':Guard().main()
