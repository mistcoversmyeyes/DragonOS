# PageCache 回收实验（2026-10-22）

## 目的

回答一个问题：小文件在末次 unlink 后，PageCache 的脏页与 inode 为什么回收缓慢；当前观察值是约 1.6 个文件/秒，每个文件 3 个页，约 19.2 KiB/s。

本目录只做观测，不改内核回收策略。先取得同一次运行内的分段曲线，再决定是否需要调整某个闸门。

## 基线

- base：`evidence/ext4-oom-20261003`（`ee5cfebf`）
- 工作分支：`experiment/lmbench-pagecache-20261022`
- 实验方式沿用 `docs/issue-ext4-oom` 的 pressure evidence：同一 guest 内通过原生 runner 执行，串口保存完整现场，`/proc/meminfo` 与 `df` 分段采样。

## 固定条件

| 项目 | 值 |
| --- | --- |
| 平台 | DragonOS x86_64，QEMU，2 vCPU，2 GiB RAM |
| 磁盘 | `DRAGONOS_QEMU_SNAPSHOT=1`，guest 写入不落基础镜像 |
| 用例 | `ext4_create_delete_files_10k_ops`（10 KiB 小文件创建/删除） |
| Runner | `sh run.sh --only ext4_create_delete_files_10k_ops --samples 1 --timeout 120 --warmup 0` |
| 采样 | 每秒一次 meminfo + vmstat；每 5 秒一次 `/ext4` inode |
| 结束后静置 | 默认 300 秒，期间持续采样，不做 `sync`/`drop_caches`/卸载 |

负载直接使用原生 runner，不直接调用 `lat_fs`。初始化、校准、结果提取与清理由 runner 负责。

## 运行

构建产物就绪后：

```sh
user/apps/tests/benchmark/lmbench/docs/pagecache-reclaim-20261022/run-experiment.sh --drain-seconds 300
```

每次运行会落到 `runs/attempt-<UTC>/`。没有 `/dev/kvm` 时自动回退 TCG，加速器会写入 `manifest.json`。

构建（仅在 bin/ 不存在或源码变化时需要）：

```sh
make all -j8
SKIP_GRUB=1 make write_diskimage
```

本实验不要求每次启动时的空闲 inode 数与历史证据完全相同。每次运行都会保存 `baseline.txt`，并以同一次运行内的相对变化作为判定依据；`manifest.json` 同时记录实际使用的内核、基础镜像和 runner 哈希。

## 产出

| 文件 | 内容 |
| --- | --- |
| `manifest.json` | base/HEAD、kernel 与镜像 hash、runner hash、CPU/内存、加速器、采样参数 |
| `console.raw` / `serial-readable.txt` | 完整串口字节流与去 ANSI 可读副本 |
| `events.jsonl` | boot、run_start/run_end、快照、drain、异常的时间线 |
| `resource-trends.csv` | 每秒 `__PC_TICK__`：MemFree、Cached、Dirty、Writeback、Slab、`nr_dirty`、`nr_writeback`、`nr_file_pages`；5 秒附 IFree |
| `baseline.txt` / `after_N.txt` / `final.txt` | 分段 `meminfo`、`df -k`、`df -i` 快照 |
| `round-N.log` / `round-N.raw.txt` | runner 输出与原始测量文件 |
| `summary.json` | 退出码、指标、耗时、终止原因 |

## 判定口径

- `run_end` 到 `drain_end` 之间才用于“末次 unlink 后自然回收”的曲线；运行中的 `__PC_TICK__` 单独表示负载期。
- Dirty 是否呈 5 秒台阶、Writeback 是否与 Dirty 同步下降、IFree 是否滞后，分别对应派发、写回执行和最终 eviction 三个候选瓶颈。
- panic、ENOSPC、超时都作为异常样本保留，不并入正常结果。

## 2026-10-22 首轮结果

运行目录：`runs/attempt-20261022T072801Z`。KVM，2 vCPU / 2 GiB，`snapshot=on`，单轮 `--samples 1 --timeout 120 --warmup 0`。

- Runner：`rc=0`，`ext4_create_delete_files_10k_ops = 1070 ops/s`，样本耗时 66.46 秒。
- 静置窗口：300 秒（host elapsed 71.7 s → 371.7 s）。
- Dirty：101152 KiB → 95420 KiB，下降 5732 KiB，平均 **19.11 KiB/s ≈ 1.59 个文件/s**（按每文件 3 个 4 KiB 页、12 KiB 计）。
- 台阶：300 秒内出现 **55 次恰好 96 KiB 的下降**；相邻台阶间隔中位数 **5.11 秒**。96 KiB = 24 页 ≈ 8 个文件 × 3 页，与 `MAX_RECLAIMER_RUNNERS=8`、后台 5 秒周期吻合。
- Writeback：1 秒采样点上绝大多数为 0，偶尔出现 12/96/120 KiB 的瞬时值；即写回在两次采样之间完成，采样点看到的不是持续占满的写回带宽。
- IFree：116165 → 116637，增加 **472 个（≈1.57 个/s）**，与脏页文件下降速率一致。
- 静置结束时仍有 95420 KiB 脏页积压。按本次观测速率，自然排空约需 83 分钟。

本轮数据支持：末次 unlink 后的自然回收速率由“每 5 秒一轮、每轮最多 8 个 cache runner”的派发节奏限制；单个文件的磁盘写回并不是持续占满的瓶颈。该结论只覆盖本次源码、镜像和运行参数，后续仍需用单变量消融确认派发上限与 permit 上限哪一个先饱和。

## 2026-10-22 派发上限 8 → 16 对照

修改：`kernel/src/mm/page.rs` 中 `MAX_RECLAIMER_RUNNERS` 从 8 改为 16；`AsyncWritebackPermit` 上限保持为 `PAGECACHE_IO_WORKERS * 2 = 8`，其他不变。

运行目录：`runs/attempt-20261022T085646Z`。Runner `rc=0`，1512 ops/s，样本耗时 28.01 秒。

| 指标（300 秒静置） | 8 runner | 16 runner |
| --- | ---: | ---: |
| Dirty 下降 | 5732 KiB | 5584 KiB |
| Dirty 速率 | 19.11 KiB/s（1.59 文件/s） | 18.61 KiB/s（1.55 文件/s） |
| 主台阶 | 96 KiB × 55 | 96 KiB × 57 |
| 台阶间隔中位数 | 5.11 s | 5.17 s |
| IFree 增量 | +472（1.57/s） | +462（1.54/s） |

把每轮派发上限翻倍后，静置阶段的脏页与 inode 回收速率没有上升，主台阶仍是 8 个文件 / 5 秒。因此在当前配置下，`MAX_RECLAIMER_RUNNERS=8` 不是先饱和的约束；瓶颈位于其后 8 个并发上限，候选是全局 `AsyncWritebackPermit`（4 IO workers × 2）或实际写回时长。

为绘制 `MAX_RECLAIMER_RUNNERS × inode_reclaim_speed` 曲线，最小扫点为 **2 / 4 / 8 / 16**：8 以下应检验线性区，8 与 16 已证明平台区。随后用 16 runner + 16 permit 的单项对照区分 permit 与 IO worker 数量。

## 扫点：MAX_RECLAIMER_RUNNERS × inode 回收速度

固定 `AsyncWritebackPermit=8`，只改变 `MAX_RECLAIMER_RUNNERS`。每轮均重新编译内核，使用相同镜像和 300 秒静置窗。

| MAX_RECLAIMER_RUNNERS | 主台阶 | 台阶间隔 | 台阶推算 | IFree 实测 | 运行目录 |
| ---: | ---: | ---: | ---: | ---: | --- |
| 2 | 24 KiB（2 文件） | 5.10 s | 0.392 文件/s | **0.397 /s** | `attempt-20261022T093212Z` |
| 4 | 48 KiB（4 文件） | 5.10 s | 0.784 文件/s | **0.767 /s** | `attempt-20261022T092342Z` |
| 8 | 96 KiB（8 文件） | 5.11 s | 1.566 文件/s | **1.573 /s** | `attempt-20261022T072801Z` |
| 16 | 96 KiB（8 文件） | 5.17 s | 1.547 文件/s | **1.540 /s** | `attempt-20261022T085646Z` |

汇总数据：[`sweep/max-reclaimer-runners.csv`](sweep/max-reclaimer-runners.csv)。图像：[PNG](sweep/max-reclaimer-runners.png) / [SVG](sweep/max-reclaimer-runners.svg)。

2 → 4 → 8 基本按 `N / 5 秒` 线性增长；8 → 16 不再增长。结合代码，8 正好是 `AsyncWritebackPermit = PAGECACHE_IO_WORKERS × 2 = 8` 的并发上限，因此当前先饱和的是写回并发，而不是 `MAX_RECLAIMER_RUNNERS` 本身。

口径说明：

- 以静置阶段的 **IFree/s** 和“恰好 24/48/96 KiB 的主台阶”作为可比指标；N=4 的总 Dirty 下降混入一次 51 MiB 收尾释放，不能直接用总 Dirty 差值算速率。
- Runner 报告的 `lat_fs` ops/s 在各轮为 2558 / 783 / 1512 / 1070，受自动校准与运行状态影响，不是本实验的处理变量指标。

## 2026-10-22 异步写回 permit 8 → 16

修改：`MAX_ASYNC_WRITEBACK_BATCHES` 从 `PAGECACHE_IO_WORKERS * 2`（8）改为 `PAGECACHE_IO_WORKERS * 4`（16）；`MAX_RECLAIMER_RUNNERS` 保持 16；`DOMAIN_WRITEBACK_WINDOW` 显式保持为 `PAGECACHE_IO_WORKERS * 2`（8），不随 permit 一起变化。

运行目录：`runs/attempt-20261022T101229Z`。Runner `rc=0`，589 ops/s，样本耗时 90.45 秒。

| 300 秒静置 | permit=8 | permit=16 |
| --- | ---: | ---: |
| 主台阶 | 96 KiB × 57 | **192 KiB × 58** |
| 台阶对应文件数 | 8 文件 / 5 s | **16 文件 / 5 s** |
| 台阶间隔中位数 | 5.17 s | 5.13 s |
| IFree 增量 | +462 | **+943** |
| IFree 速率 | 1.54 /s | **3.143 /s** |

把全局异步写回 permit 从 8 提到 16 后，静置回收速率正好翻倍。由此确认：`MAX_RECLAIMER_RUNNERS` 不是平台来源，**全局 `AsyncWritebackPermit=8` 是**；在 8 次 permit 下，5 秒派发窗口最多只能启动 8 个文件（每个文件 3 页）的写回 runner。

汇总：[`sweep/permit-comparison.csv`](sweep/permit-comparison.csv)。

当前新的平台是否由 4 个 `pagecache-wb-*` worker 决定，需要下一步单独测 permit=32；8→16 的线性翻倍说明此区间内实际 I/O 时长并不是主约束。

## 2026-10-22 双预算 32 / 32

修改：`MAX_RECLAIMER_RUNNERS=32`，`MAX_ASYNC_WRITEBACK_BATCHES=PAGECACHE_IO_WORKERS * 8=32`；`DOMAIN_WRITEBACK_WINDOW` 仍为 8。

运行目录：`runs/attempt-20261022T131227Z`。Runner `rc=0`，1242 ops/s，样本耗时 57.89 秒。本轮控制进程在 drain 阶段被会话终止，QEMU 与 guest 采样继续运行至 300 秒窗口结束；数据随后从完整串口日志恢复，`resource-trends.csv` 与 `summary-recovered.json` 标记了 `recovered_from_serial`。

| 300 秒静置 | 16 permit | 32 permit |
| --- | ---: | ---: |
| 主台阶 | 192 KiB × 58 | **384 KiB × 60** |
| 每 5 秒文件数 | 16 | **32** |
| 台阶间隔中位数 | 5.13 s | 5.00 s |
| IFree 增量 | +943 | **+1921** |
| IFree 速率 | 3.143 /s | **6.403 /s** |

32 permit 仍与 permit 数线性增长，说明 4 个 `pagecache-wb-*` worker 在这个区间还不是限制，当前仍然是“每 5 秒能启动多少个 permit-holding runner”在决定吞吐。下一步测 permit=64；若继续翻倍，继续提高预算，若平台化，则到达 worker/实际 I/O 时长限制。

## 结论模型（2026-10-22）

现有采样点：

```text
(MAX_RECLAIMER_RUNNERS, ASYNC_WRITEBACK_BATCHES)
= (2,8) (4,8) (8,8) (16,8) (16,16) (32,32)
```

对 10 KiB 小文件，在 `ext4_create_delete_files_10k_ops`、单轮、2 vCPU / 2 GiB、静置回收阶段，实测符合：

```text
inode_reclaim_speed ≈ min(MAX_RECLAIMER_RUNNERS, ASYNC_WRITEBACK_BATCHES) / T
Dirty 下降速度 ≈ 12 KiB × inode_reclaim_speed
T ≈ 5.1 s（后台回收派发周期）
```

拟合对照：

| (runner, permit) | 模型 min(runner,permit)/5.1 | 实测 IFree/s |
| --- | ---: | ---: |
| (2,8) | 0.392 | 0.397 |
| (4,8) | 0.784 | 0.767 |
| (8,8) | 1.569 | 1.573 |
| (16,8) | 1.569 | 1.540 |
| (16,16) | 3.137 | 3.143 |
| (32,32) | 6.275 | 6.403 |

解释：

- 每 5.1 秒一轮派发；每轮最多处理 `min(runner, permit)` 个 PageCache runner。
- 本负载中一个 10 KiB 文件约 3 个 PageCache 页，因此一个 runner 对应一个文件、12 KiB Dirty、1 个 inode。
- runner 超过 permit 不会提速；permit 翻倍会把每轮处理量翻倍。
- 到 permit=32 为止，4 个 `pagecache-wb-*` worker 尚未成为限制；32/32 同时改了两个变量，不能单独归因，但与前两点一致。

适用边界：只覆盖该小文件负载与当前镜像/参数；尚未覆盖大文件、持续重 I/O、多文件系统或多轮长时间负载。继续提高 32→64 是否继续线性，尚未测量。
