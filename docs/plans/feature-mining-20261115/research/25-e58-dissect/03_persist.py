#!/usr/bin/env python3
"""E-58 判读单元轨迹持久化（教训 #35：判读单元行落研究库，聚合面只作便利）。

职责拆分（F2 根因修）：gz 原件与 sha256 **清单**由读数件 ``02_dissect.py
--read`` 直写最终位置（.scratch 轨迹目录+reports 清单——轨迹指针不再经
「先写 reports 再搬 .scratch」的二段搬运）；本件只做两件事：

1. **清单核验**（fail-loud）：逐 gz 复算 sha256 与清单不符即停（防读后
   篡改/搬运事故静默通过）；
2. **研究库装载**：``e58_judge_rows`` 表（判读可回放面）+ repo 内逐
   （假设×臂×季）聚合 CSV（读数便利面）。

gz 原件留 worktree .scratch（不入 git；确定性管线+语料冻结下逐字节可再生）。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

REPORTS = HERE.parents[1] / "reports"

_DDL = """
CREATE TABLE IF NOT EXISTS e58_judge_rows (
    hyp TEXT NOT NULL,
    arm TEXT NOT NULL,
    sid TEXT NOT NULL,
    kickoff TEXT NOT NULL,
    league TEXT NOT NULL,
    season TEXT NOT NULL,
    outcome INTEGER NOT NULL,
    q_home REAL NOT NULL,
    q_draw REAL NOT NULL,
    q_away REAL NOT NULL,
    p_home REAL NOT NULL,
    p_draw REAL NOT NULL,
    p_away REAL NOT NULL,
    ll_base REAL NOT NULL,
    ll_model REAL NOT NULL,
    d REAL NOT NULL,
    loaded_at TEXT NOT NULL,
    PRIMARY KEY (hyp, arm, sid)
)
"""

_HYP_OF = {
    "a_w1": "A_W1", "a_w2": "A_W2", "a_w3": "A_W3",
    "b1": "B1", "b2": "B2", "b3": "B3", "b4": "B4", "b5": "B5",
    "b2_min7": "B2_min7", "b2_min14": "B2_min14", "b2_cup_arm": "B2_cup_arm",
}


def verify_manifest(traj_dir: Path) -> dict[str, str]:
    """gz 逐件复算 sha256 对清单（02_dissect 直写）；不符=fail-loud。"""
    manifest_path = REPORTS / "25-trajectories-manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"清单缺席（先 02_dissect.py --read）：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected: dict[str, str] = manifest.get("files", {})
    files = sorted(traj_dir.glob("*.csv.gz"))
    if not files:
        raise SystemExit(f"轨迹目录空：{traj_dir}")
    on_disk = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    if on_disk != expected:
        missing = sorted(set(expected) - set(on_disk))
        extra = sorted(set(on_disk) - set(expected))
        drifted = sorted(
            k for k in set(expected) & set(on_disk) if expected[k] != on_disk[k]
        )
        raise SystemExit(
            f"轨迹清单核验失败（missing={missing} extra={extra} drifted={drifted}）"
            "——fail-loud"
        )
    return on_disk


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument(
        "--trajectory-dir",
        default=str(
            HERE.parents[4] / ".scratch" / "25-e58-dissect" / "trajectories"
        ),
        help="gz 原件目录（worktree .scratch——不入 git，重跑逐字节可再生）",
    )
    args = parser.parse_args()

    tdir = Path(args.trajectory_dir)
    on_disk = verify_manifest(tdir)
    files = sorted(tdir.glob("*.csv.gz"))
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = sqlite3.connect(args.research_db)
    try:
        conn.execute(_DDL)
        conn.execute("DELETE FROM e58_judge_rows")
        total = 0
        for path in files:
            stem = path.name.removesuffix(".csv.gz")
            hyp_key, arm = stem.rsplit("_", 1)
            hyp = _HYP_OF[hyp_key]
            rows = []
            with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    rows.append(
                        (
                            hyp, arm, r["sid"], r["kickoff"], r["league"],
                            r["season"], int(r["outcome"]),
                            float(r["q_h"]), float(r["q_d"]), float(r["q_a"]),
                            float(r["p_h"]), float(r["p_d"]), float(r["p_a"]),
                            float(r["ll_base"]), float(r["ll_model"]),
                            float(r["d"]), now,
                        )
                    )
            conn.executemany(
                "INSERT INTO e58_judge_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            total += len(rows)
        conn.commit()
        n_db = conn.execute("SELECT COUNT(*) FROM e58_judge_rows").fetchone()[0]
        print(f"研究库 e58_judge_rows 装载 {n_db} 行（读 {total} 行）")
        if n_db != total:
            raise SystemExit("装载行数不符——fail-loud")
    finally:
        conn.close()

    # —— repo 提交面：（假设×臂×季）聚合 CSV（清单已由读数件直写，不重写） ——
    agg: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for path in files:
        stem = path.name.removesuffix(".csv.gz")
        hyp_key, arm = stem.rsplit("_", 1)
        with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                agg[(_HYP_OF[hyp_key], arm, r["season"])].append(float(r["d"]))
    agg_path = REPORTS / "25-trajectory-aggregates.csv"
    with agg_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["hyp", "arm", "season", "n", "mean_d", "sum_d"])
        for (hyp, arm, season), ds in sorted(agg.items()):
            writer.writerow(
                [hyp, arm, season, len(ds), f"{sum(ds)/len(ds):.8f}", f"{sum(ds):.6f}"]
            )
    print(f"清单核验过（{len(on_disk)} 件）；聚合落盘：{agg_path}")


if __name__ == "__main__":
    main()
