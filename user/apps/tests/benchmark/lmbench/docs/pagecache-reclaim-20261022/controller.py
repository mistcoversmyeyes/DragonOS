#!/usr/bin/env python3
"""PageCache post-unlink drain experiment controller.

Boots the worktree's kernel/disk image with snapshot=on, drives the native
LMbench runner over the virtio-console, samples page-cache and memory state
while the workload runs and after it returns, and stores every artifact under
docs/pagecache-reclaim-20261022/runs/attempt-<UTC>.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import pathlib
import re
import select
import socket
import subprocess
import tempfile
import time
import traceback

CASE = "ext4_create_delete_files_10k_ops"
DOC_DIR = pathlib.Path("user/apps/tests/benchmark/lmbench/docs/pagecache-reclaim-20261022")
RUNNER = pathlib.Path("user/apps/tests/benchmark/lmbench/runner/run.sh")
SAMPLER = r'''sh -c 'i=0; while :; do i=$((i+1)); read up rest </proc/uptime; now=${up%.*}; mf=; ca=; di=; wb=; sl=; while read k v rest; do case "$k" in MemFree:) mf=$v;; Cached:) ca=$v;; Dirty:) di=$v;; Writeback:) wb=$v;; Slab:) sl=$v;; esac; done </proc/meminfo; nd=; nw=; nf=; while read k v rest; do case "$k" in nr_dirty) nd=$v;; nr_writeback) nw=$v;; nr_file_pages) nf=$v;; esac; done </proc/vmstat; printf "__PC_TICK__ t=%s mem_free=%s cached=%s dirty=%s writeback=%s slab=%s nr_dirty=%s nr_writeback=%s nr_file_pages=%s\n" "$now" "$mf" "$ca" "$di" "$wb" "$sl" "$nd" "$nw" "$nf"; if [ $((i % 5)) -eq 0 ]; then df -i /ext4 | tail -n 1 | while read fs blocks used avail cap mnt; do printf "__PC_IFREE__ t=%s ifree=%s iused=%s\n" "$now" "$avail" "$used"; done; fi; sleep INTERVAL; done' 2>/tmp/pc-sample.err & echo $! >/tmp/pc-sample.pid'''

p = argparse.ArgumentParser()
p.add_argument("worktree")
p.add_argument("--rounds", type=int, default=1)
p.add_argument("--drain-seconds", type=int, default=300)
p.add_argument("--sample-interval", type=int, default=1)
p.add_argument("--accel", choices=["auto", "kvm", "tcg"], default="auto")
p.add_argument("--timeout", type=int, default=120)
p.add_argument("--diagnose", action="store_true")
args = p.parse_args()

w = pathlib.Path(args.worktree).resolve()
out_root = w / DOC_DIR / "runs"
out_root.mkdir(parents=True, exist_ok=True)
stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
out = out_root / ("attempt-" + stamp)
out.mkdir()

accel = args.accel
if accel == "auto":
    accel = "kvm" if pathlib.Path("/dev/kvm").exists() else "tcg"

sockdir = pathlib.Path(tempfile.mkdtemp(prefix="pc-exp-"))
os.chmod(sockdir, 0o700)
sockpath = sockdir / "console.sock"
env = os.environ.copy()
env.update(
    ROOT_PATH=str(w),
    VMSTATE_DIR=str(w / "bin/vmstate"),
    ARCH="x86_64",
    AUTO_TEST="none",
    DRAGONOS_QEMU_SNAPSHOT="1",
    DRAGONOS_QEMU_TRACE="none",
    DRAGONOS_QEMU_ACCEL=accel,
    DRAGONOS_QEMU_SMP="2,cores=2,threads=1,sockets=1",
    DRAGONOS_QEMU_SERIAL_SOCKET=str(sockpath),
    DRAGONOS_QEMU_ARGV_FILE=str(out / "qemu-argv.json"),
    DRAGONOS_VIRTIOFS_ENABLE="0",
)

startup = (out / "startup.log").open("wb")
transcript = (out / "console.raw").open("wb")
events = (out / "events.jsonl").open("w")
hostlog = (out / "host.jsonl").open("w")
rows = []
phases = []
started = time.monotonic()
vm = None
s = None
buf = b""
textbuf = b""
bytes_read = 0
last_host = 0.0
round_no = 0
summary = {
    "case": CASE,
    "planned_rounds": args.rounds,
    "completed_rounds": 0,
    "ok_rounds": 0,
    "status": "starting",
    "accel": accel,
    "sample_interval_sec": args.sample_interval,
    "drain_seconds": args.drain_seconds,
    "rounds": [],
}
ansi = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def event(kind, **fields):
    data = {"wall_time": utcnow(), "elapsed_sec": round(time.monotonic() - started, 3), "kind": kind, **fields}
    events.write(json.dumps(data) + "\n")
    events.flush()
    if kind in ("boot_ready", "run_start", "run_end", "drain_end", "failure", "complete", "qemu_terminated"):
        print("pagecache", json.dumps(data), flush=True)


def save_summary():
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


def tick_host():
    global last_host
    if time.monotonic() - last_host < 5:
        return
    last_host = time.monotonic()
    d = {}
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        name, val = line.split(":", 1)
        if name in ("MemAvailable", "MemFree", "SwapFree"):
            d[name + "_kB"] = int(val.split()[0])
    d["elapsed_sec"] = time.monotonic() - started
    hostlog.write(json.dumps(d) + "\n")
    hostlog.flush()
    if d.get("MemAvailable_kB", 10**9) < 256 * 1024:
        raise RuntimeError("host_available_below_256MiB")


def ingest(data):
    global textbuf
    textbuf += data
    lines = textbuf.split(b"\n")
    textbuf = lines.pop()
    if len(textbuf) > 64 * 1024:
        textbuf = textbuf[-64 * 1024:]
    for raw in lines:
        line = ansi.sub(b"", raw).replace(b"\r", b"").replace(b"\0", b"").decode(errors="replace").strip()
        if line.startswith("__PC_TICK__"):
            fields = {}
            for token in line.split()[1:]:
                if "=" in token:
                    k, v = token.split("=", 1)
                    fields[k] = v
            rows.append({
                "wall_time": utcnow(),
                "host_elapsed_sec": round(time.monotonic() - started, 3),
                "guest_uptime_sec": fields.get("t", ""),
                "mem_free_kB": fields.get("mem_free", ""),
                "cached_kB": fields.get("cached", ""),
                "dirty_kB": fields.get("dirty", ""),
                "writeback_kB": fields.get("writeback", ""),
                "slab_kB": fields.get("slab", ""),
                "nr_dirty_pages": fields.get("nr_dirty", ""),
                "nr_writeback_pages": fields.get("nr_writeback", ""),
                "nr_file_pages": fields.get("nr_file_pages", ""),
                "ifree": "",
                "iused": "",
            })
        elif line.startswith("__PC_IFREE__"):
            fields = {}
            for token in line.split()[1:]:
                if "=" in token:
                    k, v = token.split("=", 1)
                    fields[k] = v
            if rows:
                rows[-1]["ifree"] = fields.get("ifree", "")
                rows[-1]["iused"] = fields.get("iused", "")


def recv(timeout=1.0, allow_panic=False):
    global buf, bytes_read
    tick_host()
    if vm.poll() is not None:
        raise RuntimeError("qemu_launcher_exited_" + str(vm.returncode))
    if not select.select([s], [], [], timeout)[0]:
        return b""
    data = s.recv(65536)
    if not data:
        raise RuntimeError("serial_closed")
    transcript.write(data)
    transcript.flush()
    bytes_read += len(data)
    buf += data
    ingest(data)
    if bytes_read > 64 * 1024 * 1024:
        raise RuntimeError("serial_limit_64MiB")
    if len(buf) > 2 * 1024 * 1024:
        buf = buf[-2 * 1024 * 1024:]
    if not allow_panic and (b"Kernel Panic Occurred" in buf or b"Panic Counter:" in buf):
        raise RuntimeError("kernel_panic")
    return data


def send(cmd):
    event("command", command=cmd[:400])
    data = (cmd + "\n").encode()
    time.sleep(0.05)
    for i in range(0, len(data), 48):
        s.sendall(data[i:i + 48])
        time.sleep(0.01)


def command(cmd, tag, timeout=60):
    global buf
    buf = b""
    send(cmd + "; printf '\\n__HOST_DONE_" + tag + "__\\n'")
    end = time.monotonic() + timeout
    pattern = re.compile(rb"(?:^|\n)__HOST_DONE_" + tag.encode() + rb"__\r?(?:\n|$)")
    while time.monotonic() < end:
        recv()
        if pattern.search(ansi.sub(b"", buf).replace(b"\0", b"")):
            result = ansi.sub(b"", buf).replace(b"\r", b"").replace(b"\0", b"").decode(errors="replace")
            buf = b""
            return result
    raise RuntimeError("command_timeout_" + tag)


def snapshot(label):
    event("snapshot_start", label=label)
    text = command("PATH=/tmp/bbin:$PATH; printf '\\n__OBS_" + label + "__\\n'; cat /proc/meminfo; df -k / /ext4 /tmp; df -i / /ext4 /tmp", "obs_" + label)
    (out / (label + ".txt")).write_text(text)
    event("snapshot", label=label)


def drain(seconds, allow_panic=False):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        recv(min(1.0, end - time.monotonic()), allow_panic=allow_panic)


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


try:
    manifest = {
        "experiment": "pagecache-reclaim-20261022",
        "case": CASE,
        "runner_command": f"sh run.sh --only {CASE} --samples 1 --timeout {args.timeout} --warmup 0",
        "accel": accel,
        "cpus": 2,
        "memory": "2G",
        "snapshot_disk": True,
        "sample_interval_sec": args.sample_interval,
        "drain_seconds": args.drain_seconds,
        "kernel_sha256": sha256(w / "bin/kernel/kernel.elf"),
        "base_disk_sha256": sha256(w / "bin/disk-image-x86_64.img"),
        "runner_sha256": sha256(w / RUNNER),
        "git_head": subprocess.check_output(["git", "-C", str(w), "rev-parse", "HEAD"], text=True).strip(),
    }
    try:
        manifest["git_dirty"] = subprocess.check_output(["git", "-C", str(w), "status", "--porcelain"], text=True).strip()
    except subprocess.CalledProcessError:
        manifest["git_dirty"] = ""
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    vm = subprocess.Popen(
        ["bash", "run-qemu.sh", "--bios=legacy", "--display=nographic"],
        cwd=w / "tools",
        env=env,
        stdout=startup,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    event("launch", launcher_pid=vm.pid, socket=str(sockpath))
    (out / "controller.pid").write_text(str(os.getpid()) + "\n")

    deadline = time.monotonic() + 900
    while not sockpath.exists():
        if vm.poll() is not None:
            raise RuntimeError("launcher_failed_" + str(vm.returncode))
        if time.monotonic() > deadline:
            raise RuntimeError("serial_socket_timeout")
        time.sleep(0.1)
    subprocess.run(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(sockpath)], check=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(sockpath))
    s.setblocking(True)

    next_enter = 0
    while time.monotonic() < deadline:
        recv(0.5)
        normalized = ansi.sub(b"", buf)
        if re.search(rb"root@dragonos:[^\r\n]*#", normalized):
            break
        if time.monotonic() > next_enter:
            s.sendall(b"\n")
            next_enter = time.monotonic() + 2
    else:
        raise RuntimeError("boot_prompt_timeout")

    command("stty -echo", "echo")
    command("/bin/busybox mkdir -p /tmp/bbin; for a in $(/bin/busybox --list); do /bin/busybox ln -sf /bin/busybox /tmp/bbin/$a 2>/dev/null; done", "busybox_setup")
    command("/bin/busybox mkdir -p /usr/local/bin; /bin/busybox printf '%s\\n' '#!/bin/busybox sh' 'if [ \"$1\" = 0 ]; then shift; exec /bin/busybox timeout 86400 \"$@\"; fi' 'exec /bin/busybox timeout \"$@\"' > /usr/local/bin/timeout; /bin/busybox chmod 755 /usr/local/bin/timeout", "timeout_wrapper")
    info = command("PATH=/tmp/bbin:$PATH; uname -a; cat /proc/cmdline", "preflight_a")
    info += command("PATH=/tmp/bbin:$PATH; cat /proc/mounts; ls -ld /ext4 /tmp; ls -l /opt/tests/benchmark/lmbench/run.sh", "preflight_b")
    info += command("/bin/busybox sha256sum /opt/tests/benchmark/lmbench/run.sh /opt/tests/benchmark/lmbench/test_cases/" + CASE + ".sh", "preflight_c")
    (out / "preflight.txt").write_text(info)
    if manifest["runner_sha256"] not in info:
        raise RuntimeError("guest_runner_hash_mismatch")
    command("PATH=/tmp/bbin:$PATH; mkdir -p /ext4; cd /opt/tests/benchmark/lmbench", "cd")
    if args.diagnose:
        diag = []
        checks = [
            "/usr/local/bin/timeout 0 /lib/lmbench/bin/x86_64-linux-gnu/lat_fs -s 1k -P 1 /tmp; echo wrapper_rc=$?",
        ]
        for i, check in enumerate(checks, 1):
            result = command("PATH=/tmp/bbin:$PATH; " + check, "diag" + str(i), timeout=180)
            diag.append("=== diag" + str(i) + ": " + check + " ===\n" + result)
        (out / "diagnose.txt").write_text("\n".join(diag))
        print("\n".join(diag), flush=True)
        raise SystemExit(0)
    snapshot("baseline")
    (out / "ready.json").write_text(json.dumps({"ready": True, "case": CASE}) + "\n")
    event("boot_ready")
    summary["status"] = "running"
    save_summary()

    start_cmd = "PATH=/tmp/bbin:$PATH; (" + SAMPLER.replace("INTERVAL", str(args.sample_interval)) + ")"
    send(start_cmd)
    drain(2)

    for round_no in range(1, args.rounds + 1):
        event("run_start", round=round_no)
        t = time.monotonic()
        buf = b""
        send(
            "PATH=/tmp/bbin:$PATH sh run.sh --only " + CASE + " --samples 1 --timeout " + str(args.timeout) +
            " --warmup 0; run_rc=$?; printf '\\n__RUN_DONE_" + str(round_no) + "_RC_%s__\\n' \"$run_rc\""
        )
        pattern = re.compile(rb"(?:^|\n)__RUN_DONE_" + str(round_no).encode() + rb"_RC_(\d+)__\r?(?:\n|$)")
        while time.monotonic() - t < 900:
            recv()
            m = pattern.search(ansi.sub(b"", buf).replace(b"\0", b""))
            if m:
                break
        else:
            raise RuntimeError("runner_host_deadline_900s")
        text = ansi.sub(b"", buf).replace(b"\r", b"").replace(b"\0", b"").decode(errors="replace")
        (out / ("round-" + str(round_no) + ".log")).write_text(text)
        metrics = []
        for line in text.splitlines():
            if line.startswith("LMBENCH_JSON "):
                try:
                    metrics.append(json.loads(line[len("LMBENCH_JSON "):]))
                except json.JSONDecodeError:
                    pass
        rc = int(m.group(1))
        ok = rc == 0 and len(metrics) == 1 and metrics[0].get("status") == "ok"
        rec = {"round": round_no, "rc": rc, "ok": ok, "duration_sec": time.monotonic() - t, "metrics": metrics}
        summary["rounds"].append(rec)
        summary["completed_rounds"] += 1
        summary["ok_rounds"] += int(ok)
        event("run_end", **rec)
        save_summary()
        snapshot("after_" + str(round_no))
        raw = command("cat /tmp/lmbench_run/" + CASE + ".1.rc; head -c 65536 /tmp/lmbench_run/" + CASE + ".1.out", "raw_" + str(round_no))
        (out / ("round-" + str(round_no) + ".raw.txt")).write_text(raw)

    event("drain_start", seconds=args.drain_seconds)
    drain(args.drain_seconds)
    event("drain_end")
    send("/bin/busybox kill $(/bin/busybox cat /tmp/pc-sample.pid) 2>/dev/null")
    drain(1)
    snapshot("final")
    summary["status"] = "completed"
    event("complete", status=summary["status"], rows=len(rows))
except Exception as e:
    summary.update(status="kernel_panic" if str(e) == "kernel_panic" else "incomplete", error=str(e), current_round=round_no)
    event("failure", reason=str(e), round=round_no)
    (out / "controller-error.txt").write_text(traceback.format_exc())
    if str(e) == "kernel_panic" and s:
        try:
            drain(5, allow_panic=True)
        except Exception:
            pass
finally:
    summary["elapsed_sec"] = time.monotonic() - started
    save_summary()
    if s:
        s.close()
    if vm:
        pidfile = w / "bin/vmstate/pid"
        if pidfile.exists():
            try:
                qpid = int(pidfile.read_text().strip())
                raw = subprocess.check_output(["sudo", "-n", "cat", "/proc/" + str(qpid) + "/cmdline"])
                cwd = subprocess.check_output(["sudo", "-n", "readlink", "/proc/" + str(qpid) + "/cwd"], text=True).strip()
                if b"qemu-system-x86_64" in raw and cwd == str(w / "tools"):
                    subprocess.run(["sudo", "-n", "kill", "-TERM", str(qpid)], check=False)
                    event("qemu_terminated", pid=qpid)
            except (FileNotFoundError, ProcessLookupError, subprocess.CalledProcessError):
                pass
        try:
            vm.wait(timeout=15)
        except subprocess.TimeoutExpired:
            event("cleanup_incomplete", launcher_pid=vm.pid)
    if (w / "serial_opt.txt").exists():
        (out / "serial-readable.txt").write_text(
            ansi.sub(b"", (w / "serial_opt.txt").read_bytes()).replace(b"\r", b"").replace(b"\0", b"").decode(errors="replace")
        )
    fields = [
        "wall_time", "host_elapsed_sec", "guest_uptime_sec", "mem_free_kB", "cached_kB",
        "dirty_kB", "writeback_kB", "slab_kB", "nr_dirty_pages", "nr_writeback_pages",
        "nr_file_pages", "ifree", "iused",
    ]
    with (out / "resource-trends.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    for fh in (transcript, events, hostlog, startup):
        fh.close()
    print("OUTPUT", str(out), flush=True)
    print("pagecache FINAL", json.dumps(summary), flush=True)
