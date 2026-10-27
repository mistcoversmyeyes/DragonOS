# ext4_create_delete_files_10k_ops 12 轮复现

## 目的

在 rebase 到 master `45754bdc` 的 `experiment/oom-recovery-robustness` 分支上，重放此前触发 4 KiB `global_alloc_error` 的负载，确认当前 subsystem 是否仍会在多轮运行后进入 kernel allocator panic。

## 环境

- 源码：`b3545a4e59d8a1fd716f6aa9865c3257c3c92411`
- DragonOS：x86_64，QEMU/KVM，2 vCPU，2 GiB RAM
- 磁盘：2 GiB 基础镜像，`snapshot=on`
- 每轮：重新执行原生 runner，`--samples 1 --timeout 120 --warmup 0`
- 同一 guest 连续 12 轮，遇到失败不停止

## 结果

- 完成 12/12 轮。
- 10 轮 runner 返回 `rc=0`，2 轮返回 `rc=1`。
- 未出现 `global_alloc_error`。
- 未出现 `Kernel Panic Occurred`。
- 未出现 `No space left on device`。
- 两轮失败均为 `lat_fs` 输出 `lmbench: invalid measurement output`，runner 报 `incomplete samples (0/1)`，guest 继续运行到后续轮次。

| 轮次 | rc | ops/sec | 耗时(s) | enough | MemFree(kB) | Cached(kB) | Slab(kB) | IFree |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 38 | 249 | 1000000 | 1754420 | 170144 | 76704 | 124692 |
| 2 | 0 | 1 | 180 | 1000000 | 1782592 | 149880 | 68784 | 124692 |
| 3 | 0 | 5 | 213 | 50000 fallback | 1777484 | 153828 | 69920 | 124692 |
| 4 | 0 | 42 | 260 | 1000000 | 1752276 | 170772 | 78180 | 124692 |
| 5 | 0 | 35 | 241 | 1000000 | 1755296 | 168568 | 77368 | 124692 |
| 6 | 1 | - | 201 | 1000000 | 1782524 | 149612 | 69092 | 124692 |
| 7 | 0 | 43 | 241 | 1000000 | 1755272 | 168676 | 77284 | 124692 |
| 8 | 0 | 39 | 194 | 1000000 | 1779888 | 151400 | 69944 | 124692 |
| 9 | 1 | - | 190 | 1000000 | 1781604 | 150028 | 69600 | 124692 |
| 10 | 0 | 50 | 184 | 50000 fallback | 1774416 | 154564 | 72252 | 124692 |
| 11 | 0 | 36 | 231 | 1000000 | 1754716 | 167200 | 79316 | 124692 |
| 12 | 0 | 49 | 189 | 1000000 | 1773188 | 155332 | 72712 | 124692 |

## 解释边界

旧基线在第三轮首个 panic 前的采样为 `MemFree=60976 kB`、`Cached=853536 kB`、`Slab=1015408 kB`，并在文件创建路径触发 4096 字节分配失败。

本次 12 轮中，各轮结束后的 `MemFree` 保持在约 1.75-1.78 GiB，`Cached` 约 150-171 MiB，`Slab` 约 68-79 MiB，空闲 inode 始终为 124692。当前分支未重放旧版物理内存和 slab 持续累积到耗尽的轨迹。

这只能证明本次 2 GiB / 2 vCPU / KVM / 12 轮执行未触发 allocator panic；不能证明任意 workload、更小内存或更多轮次下都不会触发。两轮 `invalid measurement output` 的原因也尚未定位。

## 产物

- `serial.log`：完整原始串口
- `controller.log`：保持串口连接期间的客户端输出
- `rounds.csv`：逐轮结果与资源数据
- `summary.json`：机器可读汇总
- `artifacts.sha256`：kernel、基础镜像、runner 和 LMbench binary 哈希
- `final-image.sha256`：基础镜像运行前后校验
