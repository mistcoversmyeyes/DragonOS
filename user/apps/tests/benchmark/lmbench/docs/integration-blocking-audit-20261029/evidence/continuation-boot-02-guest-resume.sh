#!/bin/sh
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
printf '%s\n' /ext4/zero_file /ext4/test_file /tmp/zero_file /tmp/test_file > "$LMBENCH_RUN_TMP/created_files"
: > "$LMBENCH_RUN_TMP/mounted_ext4"
: > "$LMBENCH_RUN_TMP/created_ext4_dir"
printf '%s\n' /opt/tests/benchmark/lmbench/ext4.img > "$LMBENCH_RUN_TMP/created_ext4_image"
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
 df -h / /ext4 /tmp
 df -i / /ext4
 echo "AUDIT_PHASE_END $audit_phase rc=$audit_rc"
}
phase individual:ramfs_create_delete_files_10k_ops ramfs_create_delete_files_10k_ops --only ramfs_create_delete_files_10k_ops
phase individual:ext4_copy_files_bw ext4_copy_files_bw --only ext4_copy_files_bw
phase individual:ramfs_copy_files_bw ramfs_copy_files_bw --only ramfs_copy_files_bw
phase individual:tcp_loopback_lat tcp_loopback_lat --only tcp_loopback_lat
phase individual:tcp_loopback_bw_128 tcp_loopback_bw_128 --only tcp_loopback_bw_128
phase individual:tcp_loopback_bw_4k tcp_loopback_bw_4k --only tcp_loopback_bw_4k
phase individual:tcp_loopback_bw_64k tcp_loopback_bw_64k --only tcp_loopback_bw_64k
phase individual:tcp_loopback_connect_lat tcp_loopback_connect_lat --only tcp_loopback_connect_lat
phase individual:tcp_loopback_select_lat tcp_loopback_select_lat --only tcp_loopback_select_lat
phase individual:tcp_loopback_http_bw tcp_loopback_http_bw --only tcp_loopback_http_bw
phase individual:tcp_virtio_lat tcp_virtio_lat --only tcp_virtio_lat
phase individual:tcp_virtio_bw_128 tcp_virtio_bw_128 --only tcp_virtio_bw_128
phase individual:tcp_virtio_bw_64k tcp_virtio_bw_64k --only tcp_virtio_bw_64k
phase individual:tcp_virtio_connect_lat tcp_virtio_connect_lat --only tcp_virtio_connect_lat
phase individual:udp_loopback_lat udp_loopback_lat --only udp_loopback_lat
phase individual:udp_virtio_lat udp_virtio_lat --only udp_virtio_lat
cat > /tmp/audit-full-active-remaining.txt <<'AUDIT_LIST_EOF'
mem_copy_bw
mem_read_bw
mem_write_bw
mem_mmap_bw
mem_mmap_lat
mem_pagefault_lat
process_fork_lat
process_ctx_lat
process_getppid_lat
process_shell_lat
pipe_lat
pipe_bw
unix_lat
unix_bw
unix_connect_lat
semaphore_lat
signal_catch_lat
signal_install_lat
signal_prot_lat
vfs_open_lat
vfs_read_lat
vfs_write_lat
vfs_fstat_lat
vfs_stat_lat
vfs_select_lat
vfs_read_pagecache_bw
ramfs_create_delete_files_0k_ops
ramfs_create_delete_files_10k_ops
ext4_copy_files_bw
ramfs_copy_files_bw
tcp_loopback_lat
tcp_loopback_bw_128
tcp_loopback_bw_4k
tcp_loopback_bw_64k
tcp_loopback_connect_lat
tcp_loopback_select_lat
tcp_loopback_http_bw
tcp_virtio_lat
tcp_virtio_bw_128
tcp_virtio_bw_64k
tcp_virtio_connect_lat
udp_loopback_lat
udp_virtio_lat
AUDIT_LIST_EOF
phase full-active '*' --whitelist /tmp/audit-full-active-remaining.txt
cat > /tmp/audit-full-all-remaining.txt <<'AUDIT_LIST_EOF'
mem_copy_bw
mem_read_bw
mem_write_bw
mem_mmap_bw
mem_mmap_lat
mem_pagefault_lat
process_fork_lat
process_exec_lat
process_ctx_lat
process_getppid_lat
process_shell_lat
pipe_lat
pipe_bw
fifo_lat
unix_lat
unix_bw
unix_connect_lat
semaphore_lat
signal_catch_lat
signal_install_lat
signal_prot_lat
vfs_open_lat
vfs_read_lat
vfs_write_lat
vfs_fstat_lat
vfs_stat_lat
vfs_fcntl_lat
vfs_select_lat
vfs_read_pagecache_bw
ext4_create_delete_files_0k_ops
ext4_create_delete_files_10k_ops
ramfs_create_delete_files_0k_ops
ramfs_create_delete_files_10k_ops
ext4_copy_files_bw
ramfs_copy_files_bw
tcp_loopback_lat
tcp_loopback_bw_128
tcp_loopback_bw_4k
tcp_loopback_bw_64k
tcp_loopback_connect_lat
tcp_loopback_select_lat
tcp_loopback_http_bw
tcp_virtio_lat
tcp_virtio_bw_128
tcp_virtio_bw_64k
tcp_virtio_connect_lat
udp_loopback_lat
udp_virtio_lat
AUDIT_LIST_EOF
phase full-all '*' --whitelist /tmp/audit-full-all-remaining.txt
echo AUDIT_SEGMENT_END
