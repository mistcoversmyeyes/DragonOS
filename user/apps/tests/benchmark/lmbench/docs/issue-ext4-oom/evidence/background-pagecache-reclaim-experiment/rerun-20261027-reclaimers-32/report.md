# 2026-10-27 自然回收复测（`MAX_RECLAIMER_RUNNERS=32`）

## 目的

旧的[后台自然回收曲线](../report.md)在 `MAX_RECLAIMER_RUNNERS=8` 下呈稳定 1.6 个 inode/秒，140.5 分钟后仍差 9,034 个 inode 未回收。本次在参数扫描分支的最终配置点（32 路 reclaimer、32 路异步写回 permit）上，用完全相同的观测口径重放一次负载，确认曲线形状与回收速率。

## 结论

- 起点 4,102 个未回收 inode（约 47.7 MiB Dirty）在 **13.75 分钟** 内清零，16 分钟时已满足稳定窗口判定。
- 线性段拟合 **5.50 inode/s（R² = 0.99872）**，起始 12 分钟的分段速率在 **4.0–6.1 inode/s**，全程均值 4.27 inode/s。
- 折算脏页释放速率约 **64–77 KiB/s**（每个文件 3 个页、约 11.9 KiB），对比旧配置的 19.2 KiB/s。
- 全程无 `global_alloc_error`、无 `Kernel Panic Occurred`；基础镜像与内核哈希未变，`sync` 命令计数 0，runner 只调用 1 次。

## 环境与口径

| 项目 | 值 |
| --- | --- |
| 源码 | `experiment/lmbench-pagecache-20261022`（`2db8a6f4`），独立 detached 工作树 |
| 内核参数 | `MAX_RECLAIMER_RUNNERS=32`、`MAX_ASYNC_WRITEBACK_BATCHES=32`、`DOMAIN_WRITEBACK_WINDOW=8`、`PAGECACHE_IO_WORKERS=4` |
| 平台 | DragonOS x86_64，QEMU/KVM，2 vCPU，2 GiB RAM |
| 磁盘 | `snapshot=on`，guest 写入不落基础镜像 |
| 用例 | `ext4_create_delete_files_10k_ops`（10 KiB 小文件创建/删除） |
| Runner | `sh run.sh --only ext4_create_delete_files_10k_ops --samples 1 --timeout 120 --warmup 0` |
| 采样 | runner 返回后每 15 秒一次 `/proc/meminfo` + `df -i /ext4` |
| 干预 | 无；不执行 `sync`、`drop_caches`、卸载或额外清理 |

负载通过原生 runner 执行，初始化、校准、结果提取与清理由 runner 负责。

## 实测要点

| 时间（runner 返回后） | 未回收 inode | Dirty (KiB) | MemFree (KiB) | Slab (KiB) |
| ---: | ---: | ---: | ---: | ---: |
| 0 min | 4,102 | 48,888 | 1,888,584 | 93,524 |
| 2 min | 3,373 | 40,464 | 1,905,708 | 85,596 |
| 4 min | 2,661 | 31,920 | 1,922,152 | 77,696 |
| 6 min | 2,021 | 24,240 | 1,937,608 | 69,920 |
| 8 min | 1,369 | 16,416 | 1,954,220 | 61,132 |
| 10 min | 761 | 9,120 | 1,970,952 | 51,696 |
| 12 min | 281 | 3,360 | 1,985,244 | 43,160 |
| 13.75 min | 1 | 0 | 1,994,368 | 37,396 |
| 16 min（稳定确认） | 1 | 0 | 1,994,368 | 37,396 |

基线 IFree 为 124,262。`Dirty / 未回收 inode` 在整段观测中保持约 11.9 KiB，说明每个小文件仍然是 3 个 4 KiB 页。

## 关于图形

![自然回收曲线](inode-curve.png)

上半部分为未回收 inode 数，曲线均匀下降并在 13.5 分钟附近收尾；下半部分为同一时段的 Dirty 变化，两者同步收敛。

![新旧对照](reclaim-curve-compare.png)

对照图中灰色为 2026-10-03 的 `MAX_RECLAIMER_RUNNERS=8` 运行，蓝色为本次 32 路运行。两次运行的**起始压力不同**（22,977 vs 4,102 个 inode；270 vs 47.7 MiB Dirty），所以耗时不能直接横向比较，可比的是斜率：1.6 inode/s 与 5.5–6.4 inode/s。

## 边界

- 本结果只覆盖一次单轮运行，因此不能代替重复性统计；起始压力也不是人为对齐到旧实验的量级。
- 32 路配置提高了自然回收吞吐，但不能据此认定 Linux 式的 dirty throttling / 专用异步 flusher 已经具备。
- inode 与 Dirty 回到基线时，Slab 仍为 37,396 KiB，明显高于 16,628 KiB 的空闲基线；内核对象归还滞后是另一个现象，本报告不下结论。
- 本次未观测到 panic，但这只说明该配置下该负载未触发分配失败终止路径。

## 产物

| 文件 | 内容 |
| --- | --- |
| `inode-curve.csv` | 65 个实测采样点及相邻速率 |
| `inode-curve.png` / `.svg` | 未回收 inode 与 Dirty 双联图 |
| `reclaim-curve-compare.png` / `.svg` | 与 2026-10-03 运行的新旧斜率对照 |
| `old-inode-curve.csv` | 对照运行所用原始曲线（逐字节归档） |
| `analysis.json` | 起止值、拟合斜率、R²、分段速率 |
| `manifest.json` | 源码提交、内核与镜像哈希、内核参数、采样参数 |
| `summary.json` | runner 返回码、指标、稳定判定与终止原因 |
| `validation.json` | 镜像/内核未变、panic 计数、`sync` 与 runner 调用次数 |
| `preflight.txt` | guest 内核版本、挂载与 runner 哈希预检 |
| `serial-readable.txt` | 去掉 ANSI 的完整串口 |
| `controller.py` / `plot.py` | 采集与绘图脚本 |
