#!/usr/bin/env python3
# 票 13 / U11 轴1-P1：断点回溯复检归档脚本（corr review 断点回溯未落档补账）。
#
# 只读研究脚本（票 16 / J3 先例：零写任何库/语料树）：
# - bronze sp_history.ndjson.gz 先 cp 到 /tmp 快照再读（快照隔离 ro——周拍
#   采集可能并行 append 原文件，快照冻结读数面；J3 corpus 快照同惯例）。
# - 复算逻辑 import 生产模块（worktree edge-deep-u11-monitoring，
#   h8_drift.load_bronze_jc_payloads + jc_overround.terminal_overrounds/
#   era_face）——与 jc-overround 周读面同一实现，读数零漂移。
# - 2014-10-01 断点早于 bronze 面（2016 起）不可复检：注记入档不跑。
#
# 用法（research 目录下）：
#   uv run --no-sync python u11-breakpoint-retrocheck.py

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

WORKTREE_SRC = "/Users/chevy/Desktop/code/goalx-wt-u11/apps/backend/src"
sys.path.insert(0, WORKTREE_SRC)

from goalx_backend.evaluation import jc_overround  # noqa: E402
from goalx_backend.evaluation.h8_drift import load_bronze_jc_payloads  # noqa: E402

BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"
#: 可复检断点（2014-10-01 早于 bronze 面不可复检——见档注记）
BREAKPOINTS = ("2019-02-11", "2020-11-01")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="u11-retro-") as tmp:
        snap = Path(tmp) / "sp_history.ndjson.gz"
        shutil.copy2(BRONZE, snap)  # 快照隔离（J3 先例）
        stat = snap.stat()
        print(f"<!-- bronze 快照: {BRONZE} (size={stat.st_size}, mtime 系原文件) -->")
        payloads = load_bronze_jc_payloads(str(snap))
    by_play, coverage = jc_overround.terminal_overrounds(payloads.values())
    print(f"n_bronze={coverage['n_bronze']}")
    for break_day in BREAKPOINTS:
        print(f"\n== breakpoint {break_day} ==")
        for play in jc_overround.PLAYS:
            face = jc_overround.era_face(by_play[play], break_day)
            print(
                f"{play}\tn_before={face['n_before']}\tn_after={face['n_after']}"
                f"\tmean_before={face['mean_before']}\tmean_after={face['mean_after']}"
                f"\tdisp={face['disp']}\tse={face['se']}"
                f"\tthreshold={face['threshold']}"
                f"\tcrossed={face['crossed']}\tstatus={face['status']}"
            )


if __name__ == "__main__":
    main()
