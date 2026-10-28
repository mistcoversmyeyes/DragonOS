"""Draw the 2026-10-27 natural-reclaim rerun and its comparison with the 2026-10-03 run.

Usage: python3 plot.py   (run inside this directory)
"""
import csv
import pathlib

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = pathlib.Path(__file__).resolve().parent
NEW_LABEL = "branch 20261022: MAX_RECLAIMER_RUNNERS=32"
OLD_LABEL = "old build: MAX_RECLAIMER_RUNNERS=8"


def load(path):
    rows = list(csv.DictReader((HERE / path).open()))
    return {
        "minutes": [float(r["elapsed_sec"]) / 60 for r in rows],
        "gap": [int(r["inode_gap"]) for r in rows],
        "dirty": [int(r["Dirty_KiB"]) for r in rows],
    }


new = load("inode-curve.csv")
old = load("old-inode-curve.csv")

fig, axes = plt.subplots(
    2, 1, figsize=(12, 8),
    gridspec_kw={"height_ratios": [2, 1.2]}, layout="constrained",
)
ax = axes[0]
ax.plot(new["minutes"], new["gap"], color="#2369bd", linewidth=2.0,
        label=f"unreclaimed inodes (start {new['gap'][0]:,})")
ax.set_ylabel("Unreclaimed inodes")
ax.set_title("ext4_create_delete_files_10k_ops: natural reclaim, no sync / no drop_caches\n"
             f"{NEW_LABEL}, commit 2db8a6f4")
ax.grid(alpha=0.3)
ax.legend(loc="upper right")

ax = axes[1]
ax.plot(new["minutes"], [d / 1024 for d in new["dirty"]], color="#ddaa33", linewidth=2.0,
        label="Dirty (MiB)")
ax.set_xlabel("Minutes after runner returned")
ax.set_ylabel("Dirty (MiB)")
ax.grid(alpha=0.3)
ax.legend(loc="upper right")
fig.savefig(HERE / "inode-curve.png", dpi=150)
fig.savefig(HERE / "inode-curve.svg")
plt.close(fig)

fig, axes = plt.subplots(
    2, 1, figsize=(12, 8), sharex=True,
    gridspec_kw={"height_ratios": [2, 1.2]}, layout="constrained",
)
ax = axes[0]
ax.plot(old["minutes"], old["gap"], color="#888888", linewidth=1.6,
        label=f"{OLD_LABEL}: start {old['gap'][0]:,}, end {old['gap'][-1]:,} @ {old['minutes'][-1]:.0f} min")
ax.plot(new["minutes"], new["gap"], color="#2369bd", linewidth=1.8,
        label=f"{NEW_LABEL}: start {new['gap'][0]:,}, end {new['gap'][-1]:,} @ {new['minutes'][-1]:.0f} min")
ax.set_ylabel("Unreclaimed inodes")
ax.set_title("Natural reclaim comparison: 8 vs 32 reclaimer runners")
ax.grid(alpha=0.3)
ax.legend(loc="upper right", fontsize=9)

ax = axes[1]
ax.plot(old["minutes"], [d / 1024 for d in old["dirty"]], color="#888888", label=f"{OLD_LABEL} Dirty")
ax.plot(new["minutes"], [d / 1024 for d in new["dirty"]], color="#ddaa33", label=f"{NEW_LABEL} Dirty")
ax.set_xlabel("Minutes after runner returned")
ax.set_ylabel("Dirty (MiB)")
ax.grid(alpha=0.3)
ax.legend()
fig.savefig(HERE / "reclaim-curve-compare.png", dpi=150)
fig.savefig(HERE / "reclaim-curve-compare.svg")
plt.close(fig)
print("wrote inode-curve.{png,svg} and reclaim-curve-compare.{png,svg}")
