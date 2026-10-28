import csv, argparse, hashlib, json, os, pathlib, re, select, signal, socket, subprocess, tempfile, time, traceback, shutil, datetime

p=argparse.ArgumentParser();p.add_argument('kind',choices=['ext4','ramfs']);p.add_argument('worktree');p.add_argument('--rounds',type=int,default=20);args=p.parse_args()
w=pathlib.Path(args.worktree).resolve();base_out=w/'experiment-output';base_out.mkdir(exist_ok=True)
attempt=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
out=base_out/('attempt-natural-idle-'+attempt);out.mkdir()
shutil.copyfile(base_out/'manifest.json',out/'manifest.json')
shutil.copyfile(__file__,out/'controller.py')
print('OUTPUT',str(out),flush=True)
case=args.kind+'_create_delete_files_10k_ops'
sockdir=pathlib.Path(tempfile.mkdtemp(prefix='lmb-'+args.kind+'-'));os.chmod(sockdir,0o700)
sockpath=sockdir/'console.sock'
env=os.environ.copy();env.update(ROOT_PATH=str(w),VMSTATE_DIR=str(w/'bin/vmstate'),ARCH='x86_64',AUTO_TEST='none',DRAGONOS_QEMU_SNAPSHOT='1',DRAGONOS_QEMU_TRACE='none',DRAGONOS_QEMU_ACCEL='kvm',DRAGONOS_QEMU_SMP='2,cores=2,threads=1,sockets=1',DRAGONOS_QEMU_SERIAL_SOCKET=str(sockpath),DRAGONOS_QEMU_ARGV_FILE=str(out/'qemu-argv.json'),DRAGONOS_VIRTIOFS_ENABLE='0')
startup=(out/'startup.log').open('wb');transcript=(out/'console.raw').open('wb');events=(out/'events.jsonl').open('w');samples=(out/'samples.jsonl').open('w');hostlog=(out/'host.jsonl').open('w')
started=time.monotonic();vm=None;s=None;buf=b'';bytes_read=0;last_host=0;summary={'case':case,'planned_rounds':args.rounds,'completed_rounds':0,'ok_rounds':0,'status':'starting','artifact_rebuilt':False,'rounds':[]};round_no=0
ansi=re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
def event(kind,**fields):
    data={'elapsed_sec':round(time.monotonic()-started,3),'kind':kind,**fields};events.write(json.dumps(data)+'\n');events.flush()
    if kind in ('boot_ready','round_start','round_done','progress','near_baseline','failure','complete','qemu_terminated'): print(args.kind,json.dumps(data),flush=True)
def save_summary(): (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
def tick_host():
    global last_host
    if time.monotonic()-last_host<5:return
    last_host=time.monotonic();d={}
    for line in pathlib.Path('/proc/meminfo').read_text().splitlines():
        name,val=line.split(':',1)
        if name in ('MemAvailable','MemFree','SwapFree'):d[name+'_kB']=int(val.split()[0])
    for line in pathlib.Path('/proc/vmstat').read_text().splitlines():
        name,val=line.split()
        if name in ('pswpin','pswpout','oom_kill'):d[name]=int(val)
    d['elapsed_sec']=time.monotonic()-started;hostlog.write(json.dumps(d)+'\n');hostlog.flush()
    if d.get('MemAvailable_kB',1000000)<256*1024:raise RuntimeError('host_available_below_256MiB')
def recv(timeout=1,allow_panic=False):
    global buf,bytes_read
    tick_host()
    if vm.poll() is not None:raise RuntimeError('qemu_launcher_exited_'+str(vm.returncode))
    if not select.select([s],[],[],timeout)[0]:return b''
    data=s.recv(65536)
    if not data:raise RuntimeError('serial_closed')
    transcript.write(data);transcript.flush();event('serial_chunk',offset=bytes_read,length=len(data));bytes_read+=len(data);buf+=data
    if bytes_read>24*1024*1024:raise RuntimeError('serial_limit_24MiB')
    if len(buf)>2*1024*1024:buf=buf[-2*1024*1024:]
    if not allow_panic and (b'Kernel Panic Occurred' in buf or b'Panic Counter:' in buf):raise RuntimeError('kernel_panic')
    return data
def send(cmd):
    event('command',command=cmd);s.sendall((cmd+'\n').encode())
def command(cmd,tag,timeout=40):
    global buf
    buf=b'';send(cmd+"; printf '\\n__HOST_DONE_"+tag+"__\\n'")
    end=time.monotonic()+timeout;pattern=re.compile(rb'(?:^|\n)__HOST_DONE_'+tag.encode()+rb'__\r?(?:\n|$)')
    while time.monotonic()<end:
        recv()
        if pattern.search(ansi.sub(b'',buf).replace(b'\0',b'')):
            result=ansi.sub(b'',buf).replace(b'\r',b'').replace(b'\0',b'').decode(errors='replace');buf=b'';return result
    raise RuntimeError('command_timeout_'+tag)
def snapshot(label):
    event('snapshot_start',label=label)
    text=command("printf '\\n__OBS_"+label+"__\\n'; cat /proc/meminfo; df -k / /ext4 /tmp; df -i / /ext4 /tmp",'obs_'+label)
    (out/(label+'.txt')).write_text(text);event('snapshot',label=label);return text
def drain(seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:recv(min(1,end-time.monotonic()),allow_panic=True)
def sha256(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b''):h.update(chunk)
    return h.hexdigest()
manifest=json.loads((out/'manifest.json').read_text())
manifest.update(experiment='single-native-run-natural-idle',artifact_rebuilt=False,controller=str(out/'controller.py'),runner_command='sh run.sh --only ext4_create_delete_files_10k_ops --samples 1 --timeout 120 --warmup 0',sample_interval_sec=15,natural_idle_limit_sec=21600,near_baseline_inode_tolerance=2,stable_window_sec=120,stable_cached_tolerance_KiB=64,stable_dirty_tolerance_KiB=24,interventions='none; no sync, drop_caches, umount, or extra cleanup')
for key,path in [('kernel_sha256',w/'bin/kernel/kernel.elf'),('base_disk_sha256',w/'bin/disk-image-x86_64.img')]:
    actual=sha256(path)
    if actual!=manifest[key]:raise RuntimeError('preflight_hash_mismatch_'+key)
manifest['hashes_verified_before']=True
(out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
try:
    vm=subprocess.Popen(['bash','run-qemu.sh','--bios=legacy','--display=nographic'],cwd=w/'tools',env=env,stdout=startup,stderr=subprocess.STDOUT,start_new_session=True)
    event('launch',launcher_pid=vm.pid,socket=str(sockpath));(out/'controller.pid').write_text(str(os.getpid()))
    deadline=time.monotonic()+120
    while not sockpath.exists():
        if vm.poll() is not None:raise RuntimeError('launcher_failed_'+str(vm.returncode))
        if time.monotonic()>deadline:raise RuntimeError('serial_socket_timeout')
        time.sleep(.1)
    subprocess.run(['sudo','-n','chown',str(os.getuid())+':'+str(os.getgid()),str(sockpath)],check=True)
    s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.connect(str(sockpath));s.setblocking(True)
    next_enter=0
    while time.monotonic()<deadline:
        recv(.5)
        normalized=ansi.sub(b'',buf)
        if re.search(rb'root@dragonos:[^\r\n]*#',normalized):break
        if time.monotonic()>next_enter:
            s.sendall(b'\n');next_enter=time.monotonic()+2
    else:raise RuntimeError('boot_prompt_timeout')
    command('stty -echo','echo')
    info=command('uname -a; cat /proc/cmdline; cat /proc/mounts; ls -ld /ext4 /tmp; ls -l /opt/tests/benchmark/lmbench/run.sh; /bin/busybox sha256sum /opt/tests/benchmark/lmbench/run.sh /opt/tests/benchmark/lmbench/init.sh /opt/tests/benchmark/lmbench/test_cases/'+case+'.sh','preflight')
    (out/'preflight.txt').write_text(info)
    expected=hashlib.sha256((w/'user/apps/tests/benchmark/lmbench/runner/run.sh').read_bytes()).hexdigest()
    if expected not in info:raise RuntimeError('guest_runner_hash_mismatch')
    command('mkdir -p /ext4; cd /opt/tests/benchmark/lmbench','cd')
    baseline_text=snapshot('baseline');event('boot_ready');(out/'ready.json').write_text(json.dumps({'ready':True,'case':case}))
    summary['status']='running';save_summary()
    round_no=1
    event('round_start',round=1)
    t=time.monotonic();buf=b''
    send('sh run.sh --only '+case+" --samples 1 --timeout 120 --warmup 0; run_rc=$?; printf '\\n__RUN_DONE_1_RC_%s__\\n' \"$run_rc\"")
    pattern=re.compile(rb'(?:^|\n)__RUN_DONE_1_RC_(\d+)__\r?(?:\n|$)')
    while time.monotonic()-t<600:
        recv();m=pattern.search(ansi.sub(b'',buf).replace(b'\0',b''))
        if m:break
    else:raise RuntimeError('runner_host_deadline_600s')
    runner_returned=time.monotonic()
    text=ansi.sub(b'',buf).replace(b'\r',b'').replace(b'\0',b'').decode(errors='replace')
    (out/'round-1.log').write_text(text)
    metrics=[]
    for line in text.splitlines():
        if line.startswith('LMBENCH_JSON '):
            try:metrics.append(json.loads(line[len('LMBENCH_JSON '):]))
            except json.JSONDecodeError:pass
    rc=int(m.group(1));ok=rc==0 and len(metrics)==1 and metrics[0].get('status')=='ok'
    rec={'round':1,'rc':rc,'ok':ok,'duration_sec':runner_returned-t,'metrics':metrics}
    summary['rounds'].append(rec);summary['completed_rounds']=1;summary['ok_rounds']=int(ok)
    samples.write(json.dumps(rec)+'\n');samples.flush();event('round_done',**rec);save_summary()
    if not ok:raise RuntimeError('native_runner_failed')
    def parse(text,elapsed):
        row={'elapsed_sec':round(elapsed,6)}
        for key in ['MemFree','Cached','Dirty','Slab','Shmem']:
            match=re.search(r'^'+key+r':\s*(\d+)',text,re.M)
            if not match:raise RuntimeError('missing_meminfo_'+key)
            row[key+'_KiB']=int(match.group(1))
        text=text[text.index('Filesystem     Inodes'): ] if 'Filesystem     Inodes' in text else text
        m=re.search(r'^ext4\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+%\s+/$',text,re.M)
        if not m:raise RuntimeError('missing_ext4_inode_observation')
        row['Inodes']=int(m.group(1));row['IUsed']=int(m.group(2));row['IFree']=int(m.group(3))
        return row
    baseline=parse(baseline_text,-rec['duration_sec']);summary['baseline']=baseline
    (out/'baseline.json').write_text(json.dumps(baseline,indent=2)+'\n')
    rows=[];near_since=None
    curve=(out/'inode-curve.csv').open('w',newline='');writer=None
    summary.update(status='natural_idle',sample_count=0,runner_returned_host_elapsed_sec=runner_returned-started)
    def plot():
        try:
            r=subprocess.run(['python3','/tmp/plot-ext4-natural-curve.py',str(out)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=20)
            if r.returncode:(out/'plot-error.txt').write_bytes(r.stdout)
        except Exception as e:(out/'plot-error.txt').write_text(repr(e))
    for n in range(1441):
        target=runner_returned+n*15
        while time.monotonic()<target:recv(min(1,target-time.monotonic()))
        sample_started=time.monotonic();label='natural_'+str(n).zfill(4)
        event('sample_start',index=n,natural_elapsed_sec=sample_started-runner_returned)
        text=command("printf '\\n__OBS_"+label+"__\\n'; cat /proc/meminfo; df -i /ext4",'obs_'+label)
        row=parse(text,sample_started-runner_returned)
        row['sample_duration_sec']=round(time.monotonic()-sample_started,6)
        row['inode_gap']=baseline['IFree']-row['IFree']
        row['dirty_delta_KiB']=row['Dirty_KiB']-baseline['Dirty_KiB']
        row['dirty_minus_gap12_KiB']=row['dirty_delta_KiB']-row['inode_gap']*12
        row['reclaim_inodes_per_sec']=None if not rows else round((row['IFree']-rows[-1]['IFree'])/(row['elapsed_sec']-rows[-1]['elapsed_sec']),6)
        if writer is None:writer=csv.DictWriter(curve,fieldnames=list(row));writer.writeheader()
        writer.writerow(row);curve.flush();rows.append(row)
        samples.write(json.dumps({'kind':'natural_sample',**row})+'\n');samples.flush()
        summary.update(sample_count=len(rows),latest_sample=row,natural_elapsed_sec=row['elapsed_sec'])
        if abs(row['inode_gap'])<=2 and row['Dirty_KiB']<=baseline['Dirty_KiB']+24:
            if near_since is None:near_since=row['elapsed_sec'];event('near_baseline',**row)
        else:near_since=None
        summary['near_baseline_since_sec']=near_since
        recent=[r for r in rows if r['elapsed_sec']>=row['elapsed_sec']-120.1]
        stable=(near_since is not None and row['elapsed_sec']-near_since>=120 and len(recent)>=9 and max(r['IFree'] for r in recent)-min(r['IFree'] for r in recent)<=2 and max(r['Cached_KiB'] for r in recent)-min(r['Cached_KiB'] for r in recent)<=64 and max(r['Dirty_KiB'] for r in recent)-min(r['Dirty_KiB'] for r in recent)<=24)
        if n%4==0 or stable:
            if len(rows)>1:
                anchor=rows[max(0,len(rows)-21)];dt=row['elapsed_sec']-anchor['elapsed_sec'];rate=(row['IFree']-anchor['IFree'])/dt
                summary['recent_reclaim_inodes_per_sec']=rate
                summary['estimated_remaining_sec']=max(0,row['inode_gap']-1)/rate if rate>0 else None
            save_summary();event('progress',samples=len(rows),**row);plot()
        else:save_summary()
        if stable:
            summary['status']='recovered_and_stable';summary['stable_observation_sec']=row['elapsed_sec']-near_since
            break
    else:summary['status']='bounded_incomplete_6h'
    curve.close();plot();event('complete',status=summary['status'],sample_count=len(rows))
except BaseException as e:
    summary.update(status='kernel_panic' if str(e)=='kernel_panic' else 'incomplete',error=str(e),current_round=round_no)
    event('failure',reason=str(e),round=round_no)
    (out/'controller-error.txt').write_text(traceback.format_exc())
    if str(e)=='kernel_panic' and s:
        try:drain(5)
        except Exception:pass
finally:
    summary['elapsed_sec']=time.monotonic()-started;save_summary()
    if 'curve' in globals() and not curve.closed:curve.close()
    if 'plot' in globals():plot()
    if s:s.close()
    qpid=None
    if vm:
        pidfile=w/'bin/vmstate/pid'
        if pidfile.exists():
            try:
                qpid=int(pidfile.read_text().strip());raw=subprocess.check_output(['sudo','-n','cat','/proc/'+str(qpid)+'/cmdline'])
                cwd=subprocess.check_output(['sudo','-n','readlink','/proc/'+str(qpid)+'/cwd'],text=True).strip()
                if b'qemu-system-x86_64' in raw and cwd==str(w/'tools'):
                    subprocess.run(['sudo','-n','kill','-TERM',str(qpid)],check=False)
                    event('qemu_terminated',pid=qpid)
            except (FileNotFoundError,ProcessLookupError,subprocess.CalledProcessError):pass
        try:vm.wait(timeout=15)
        except subprocess.TimeoutExpired:event('cleanup_incomplete',launcher_pid=vm.pid)
    if (w/'serial_opt.txt').exists():shutil.copyfile(w/'serial_opt.txt',out/'serial.log')
    for f in (transcript,events,samples,hostlog,startup):f.close()
    serial=out/'serial.log'
    if serial.exists():(out/'serial-readable.txt').write_text(ansi.sub(b'',serial.read_bytes()).replace(b'\r',b'').replace(b'\0',b'').decode(errors='replace'))
    validation={'qemu_pid':qpid,'qemu_exited':qpid is not None and not pathlib.Path('/proc/'+str(qpid)).exists(),'launcher_exit_code':None if vm is None else vm.poll(),'base_disk_sha256_after':sha256(w/'bin/disk-image-x86_64.img'),'kernel_sha256_after':sha256(w/'bin/kernel/kernel.elf')}
    validation['base_disk_unchanged']=validation['base_disk_sha256_after']==manifest['base_disk_sha256']
    validation['kernel_unchanged']=validation['kernel_sha256_after']==manifest['kernel_sha256']
    all_events=[json.loads(line) for line in (out/'events.jsonl').read_text().splitlines()]
    validation['sync_command_count']=sum(e.get('command','').startswith('sync;') for e in all_events)
    validation['native_runner_command_count']=sum(e.get('command','').startswith('sh run.sh --only '+case) for e in all_events)
    validation['panic_in_serial']=False if not serial.exists() else bool(re.search(rb'Kernel Panic Occurred|Panic Counter:',serial.read_bytes()))
    validation['sample_count']=summary.get('sample_count',0)
    (out/'validation.json').write_text(json.dumps(validation,indent=2)+'\n')
    shutil.copyfile('/tmp/plot-ext4-natural-curve.py',out/'plot.py')
    (out/'artifact-sha256.json').write_text(json.dumps({f.name:sha256(f) for f in sorted(out.iterdir()) if f.is_file() and f.name!='artifact-sha256.json'},indent=2)+'\n')
    print(args.kind,'FINAL',json.dumps(summary),flush=True)
