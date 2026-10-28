# integration/lmbench 测例阻塞检查（2026-10-29）

测试源提交：`c6e32d908c59b8af2c59f95ac71f363994c1653a`（`integration/lmbench`）。

同一份可写 QEMU 镜像连续复用；guest 使用 x86_64 KVM、2 GiB RAM、2 vCPU。每项 samples=1、timeout=120s、warmup=0，使用原生 runner 的 `--only` / `--whitelist` 入口。

| 运行方式 | 已观察 | 通过 | 受阻 |
|---|---:|---:|---:|
| 逐项（中途恢复） | 48 | 45 | 3 |
| 当前 whitelist（43 项） | 43 | 41 | 2 |
| 包含原注释条目（48 项） | 48 | 47 | 1 |

两个全量阶段均在恢复后的同一个 VM 中到达原生 runner 的结束标记；两轮之间没有重启、重建 fixture 或 host 强制终止工作负载。两轮返回码均为 1，分别对应表中的 2 项和 1 项失败。

## 结果边界

- **最终 guest 清理未完成**：139 条用例状态已收齐，两轮 native 全量均返回；随后清理阶段没有收到 cleanup 返回码和 sync 完成标记，host guard 以 phase_progress_timeout_240s 终止 QEMU。最初清理命令被控制台重新激活消耗后曾重发，因此不能把 host 阶段计时直接等同为 cleanup 函数自身耗时。最终镜像保留，不能宣称干净退出或文件系统状态一致。
- 该表记录本次调用是否产出有效结果；一次通过不能排除偶发失败。正式 whitelist、wrapper、metadata、buffer 和测量参数保持原样。
- 为保留前序影响，fixture 在同一 guest 的调用之间复用，使用私有 init/cleanup 适配器将真实初始化和清理移到会话边界；原版 run.sh 字节未改。
- 逐项在 ramfs 0k 无返回时被旧 host guard 终止，后续从保留的同一 qcow2 镜像恢复；内存和 tmpfs 状态不能跨重启保留。旧 ext4 fixture 重挂阻塞后保留原文件，在同一系统磁盘中新建等大小恢复 fixture。逐项结果有明确恢复边界，不能称作单一 guest 连续跑完 48 项。
- 初始守护进程的 Python 3.10 哈希统计错误已修正；旧错误、停止状态和恢复日志均保留。所有用例状态收集齐后才生成此最终报告。
- 两轮全量的实际 ENOUGH 值及来源单独记录；校准条件并不恒定，不能把逐项/全量的差异全部归因于前序负载。
- 宿主同时保留另一台既有实验 VM；本次识别阻塞，不用于独占资源的性能对比。virtio 命名用例仍是 guest 自身地址的协议路径。

## 48 项对照

| test_case_name | 逐项 | 43 项全量 | 48 项全量 | 阻塞原因 |
|---|---|---|---|---|
| `mem_copy_bw` | 通过 | 通过 | 通过 |  |
| `mem_read_bw` | 通过 | 通过 | 通过 |  |
| `mem_write_bw` | 通过 | 通过 | 通过 |  |
| `mem_mmap_bw` | 通过 | 受阻 | 通过 | 当前 whitelist（43 项）: incomplete samples (0/1); === Running mem_mmap_bw test === <size> out of range! |
| `mem_mmap_lat` | 通过 | 受阻 | 通过 | 当前 whitelist（43 项）: incomplete samples (0/1); === Running mem_mmap_lat test === Input file too small lmbench: invalid measurement output |
| `mem_pagefault_lat` | 通过 | 通过 | 通过 |  |
| `process_fork_lat` | 通过 | 通过 | 通过 |  |
| `process_exec_lat` | 通过 | 未启用 | 通过 |  |
| `process_ctx_lat` | 通过 | 通过 | 通过 |  |
| `process_getppid_lat` | 通过 | 通过 | 通过 |  |
| `process_shell_lat` | 通过 | 通过 | 通过 |  |
| `pipe_lat` | 通过 | 通过 | 通过 |  |
| `pipe_bw` | 通过 | 通过 | 通过 |  |
| `fifo_lat` | 通过 | 未启用 | 通过 |  |
| `unix_lat` | 通过 | 通过 | 通过 |  |
| `unix_bw` | 通过 | 通过 | 通过 |  |
| `unix_connect_lat` | 通过 | 通过 | 通过 |  |
| `semaphore_lat` | 通过 | 通过 | 通过 |  |
| `signal_catch_lat` | 通过 | 通过 | 通过 |  |
| `signal_install_lat` | 通过 | 通过 | 通过 |  |
| `signal_prot_lat` | 通过 | 通过 | 通过 |  |
| `vfs_open_lat` | 通过 | 通过 | 通过 |  |
| `vfs_read_lat` | 通过 | 通过 | 通过 |  |
| `vfs_write_lat` | 通过 | 通过 | 通过 |  |
| `vfs_fstat_lat` | 通过 | 通过 | 通过 |  |
| `vfs_stat_lat` | 通过 | 通过 | 通过 |  |
| `vfs_fcntl_lat` | 通过 | 未启用 | 通过 |  |
| `vfs_select_lat` | 通过 | 通过 | 通过 |  |
| `vfs_read_pagecache_bw` | 通过 | 通过 | 通过 |  |
| `ext4_create_delete_files_0k_ops` | 受阻 | 未启用 | 受阻 | 逐项（中途恢复）: incomplete samples (0/1): timeout; === Running ext4_create_delete_files_0k_ops test === 0k 1308 91 453 1k 872 639; 包含原注释条目（48 项）: incomplete samples (0/1): timeout; === Running ext4_create_delete_files_0k_ops test === 0k 273 575 357 1k 32 148 2595 4k |
| `ext4_create_delete_files_10k_ops` | 通过 | 未启用 | 通过 |  |
| `ramfs_create_delete_files_0k_ops` | 受阻 | 通过 | 通过 | 逐项（中途恢复）: case_guard_timeout_180s |
| `ramfs_create_delete_files_10k_ops` | 通过 | 通过 | 通过 |  |
| `ext4_copy_files_bw` | 受阻 | 通过 | 通过 | 逐项（中途恢复）: incomplete samples (0/1): timeout; === Running ext4_copy_files_bw test === |
| `ramfs_copy_files_bw` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_lat` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_bw_128` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_bw_4k` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_bw_64k` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_connect_lat` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_select_lat` | 通过 | 通过 | 通过 |  |
| `tcp_loopback_http_bw` | 通过 | 通过 | 通过 |  |
| `tcp_virtio_lat` | 通过 | 通过 | 通过 |  |
| `tcp_virtio_bw_128` | 通过 | 通过 | 通过 |  |
| `tcp_virtio_bw_64k` | 通过 | 通过 | 通过 |  |
| `tcp_virtio_connect_lat` | 通过 | 通过 | 通过 |  |
| `udp_loopback_lat` | 通过 | 通过 | 通过 |  |
| `udp_virtio_lat` | 通过 | 通过 | 通过 |  |

## 共享输入文件状态

43 项全量出现 mmap 输入过小错误时，只读观测为 ext4 `test_file=0`、`zero_file=67108864` 字节；两个 mmap wrapper 均读取该 test_file。该轮 ext4_copy 后续返回了有效拷贝结果，下一轮的输入大小和 mmap 表现见同一份串口及文件大小观测。这是本次现场中的状态关联，不等于已证明导致 ext4_copy 首次超时的内核根因。

## 校准

| 调用 | ENOUGH 与来源 |
|---|---|
| `individual:mem_copy_bw` | 1000000 (calibrated by enough tool) |
| `individual:mem_read_bw` | 1000000 (calibrated by enough tool) |
| `individual:mem_write_bw` | 1000000 (calibrated by enough tool) |
| `individual:mem_mmap_bw` | 1000000 (calibrated by enough tool) |
| `individual:mem_mmap_lat` | 1000000 (calibrated by enough tool) |
| `individual:mem_pagefault_lat` | 1000000 (calibrated by enough tool) |
| `individual:process_fork_lat` | 50000 (fallback: enough tool failed) |
| `individual:process_exec_lat` | 50000 (fallback: enough tool failed) |
| `individual:process_ctx_lat` | 50000 (fallback: enough tool failed) |
| `individual:process_getppid_lat` | 1000000 (calibrated by enough tool) |
| `individual:process_shell_lat` | 50000 (fallback: enough tool failed) |
| `individual:pipe_lat` | 1000000 (calibrated by enough tool) |
| `individual:pipe_bw` | 50000 (fallback: enough tool failed) |
| `individual:fifo_lat` | 50000 (fallback: enough tool failed) |
| `individual:unix_lat` | 1000000 (calibrated by enough tool) |
| `individual:unix_bw` | 1000000 (calibrated by enough tool) |
| `individual:unix_connect_lat` | 1000000 (calibrated by enough tool) |
| `individual:semaphore_lat` | 1000000 (calibrated by enough tool) |
| `individual:signal_catch_lat` | 1000000 (calibrated by enough tool) |
| `individual:signal_install_lat` | 1000000 (calibrated by enough tool) |
| `individual:signal_prot_lat` | 50000 (fallback: enough tool failed) |
| `individual:vfs_open_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_read_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_write_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_fstat_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_stat_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_fcntl_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_select_lat` | 1000000 (calibrated by enough tool) |
| `individual:vfs_read_pagecache_bw` | 1000000 (calibrated by enough tool) |
| `individual:ext4_create_delete_files_0k_ops` | 1000000 (calibrated by enough tool) |
| `individual:ext4_create_delete_files_10k_ops` | 1000000 (calibrated by enough tool) |
| `individual:ramfs_create_delete_files_0k_ops` | 1000000 (calibrated by enough tool) |
| `individual:ramfs_create_delete_files_10k_ops` | 1000000 (calibrated by enough tool) |
| `individual:ext4_copy_files_bw` | 1000000 (calibrated by enough tool) |
| `individual:ramfs_copy_files_bw` | 1000000 (calibrated by enough tool) |
| `individual:tcp_loopback_lat` | 50000 (fallback: enough tool failed) |
| `individual:tcp_loopback_bw_128` | 1000000 (calibrated by enough tool) |
| `individual:tcp_loopback_bw_4k` | 50000 (fallback: enough tool failed) |
| `individual:tcp_loopback_bw_64k` | 1000000 (calibrated by enough tool) |
| `individual:tcp_loopback_connect_lat` | 50000 (fallback: enough tool failed) |
| `individual:tcp_loopback_select_lat` | 1000000 (calibrated by enough tool) |
| `individual:tcp_loopback_http_bw` | 1000000 (calibrated by enough tool) |
| `individual:tcp_virtio_lat` | 1000000 (calibrated by enough tool) |
| `individual:tcp_virtio_bw_128` | 1000000 (calibrated by enough tool) |
| `individual:tcp_virtio_bw_64k` | 1000000 (calibrated by enough tool) |
| `individual:tcp_virtio_connect_lat` | 1000000 (calibrated by enough tool) |
| `individual:udp_loopback_lat` | 1000000 (calibrated by enough tool) |
| `individual:udp_virtio_lat` | 1000000 (calibrated by enough tool) |
| `full-active` | 50000 (calibrated by enough tool) |
| `full-all` | 50000 (fallback: enough tool failed) |

## 数据与证据

- [逐项三字段 JSON](tables/individual.json)、[43 项全量 JSON](tables/full-active.json)、[48 项全量 JSON](tables/full-all.json)：字段严格为 test_case_name、is_able_to_run、reason_of_block，成功原因为 null。
- [完整结果 CSV](evidence/results.csv)、[覆盖校验](evidence/verified-coverage.json)、[汇总和完整性检查](evidence/summary.json)。
- [初始会话完整串口](evidence/boot-01-serial.txt)；后续每次启动的串口、实际 argv、守护事件和脚本保存在 evidence/。
- [文件大小观测](evidence/fixture-size-observations.json)、[校准值](evidence/calibrations.json)、[初始中断记录](evidence/summary-initial-stop.json)。

完整运行产物保留在仓库根目录下 `experiment-output/attempt-20261028T154659Z-shared-session`；可写 qcow2 与重启前副本位置记录在 inputs.json / summary-initial-stop.json，未纳入 Git。
