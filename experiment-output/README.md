# OOM recovery regression evidence

This directory records the `ext4_create_delete_files_10k_ops` regression attempt on
`experiment/oom-recovery-robustness` at source HEAD
`b3545a4e59d8a1fd716f6aa9865c3257c3c92411`, rebased onto master
`45754bdcf3d93d337ec1936c14fcdadc40041b3b`.

The authoritative run is `attempt-20261027T102500Z-ext4-spike`. It completed 12
rounds in one snapshot guest with 2 GiB RAM, 2 vCPUs, KVM, and the native LMbench
runner. No `global_alloc_error`, kernel panic, or ENOSPC occurred. Ten rounds
passed; rounds 6 and 9 produced `lat_fs: invalid measurement output`.

`attempt-20261027T101246Z-ext4-spike` is a one-round pre-run whose QEMU process was
terminated by the host exec-session lifetime. Only its serial output and
environment record are retained as provenance; it is not part of the 12-round
result.

Large QEMU trace output and raw build logs were intentionally excluded from the
commit. The committed hashes identify the kernel, base disk image, runner, LMbench
binary, and evidence files used for the result.
