#!/usr/bin/env python3
"""E-55 判读单元轨迹持久化（#35：判读单元行落研究库，聚合面只作读数便利）。

全量逐场轨迹（370,916 行）不入 git（库内数据文件先例 ≤324KB/文件）——
持久化双层：①研究库 ``e55_judge_rows`` 表（判读单元可回放面，与
deterministic 重跑互证）；②repo 内提交逐 sha256 清单+逐（假设×臂×季）
聚合 CSV（读数便利面）。gz 原件留 worktree .scratch（重跑逐字节可再生，
实证=废读披露节的 W1/W3 逐位一致）。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

REPORTS = HERE.parents[1] / "reports"

_DDL = """
CREATE TABLE IF NOT EXISTS e55_judge_rows (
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
    "w1": "W1", "w2": "W2", "w3": "W3",
    "w2_cup_arm": "W2_cup_arm", "w3_next_arm": "W3_next_arm",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument("--trajectory-dir", default=str(REPORTS / "22-trajectories"))
    args = parser.parse_args()

    tdir = Path(args.trajectory_dir)
    files = sorted(tdir.glob("*.csv.gz"))
    if not files:
        raise SystemExit(f"轨迹目录空：{tdir}")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = sqlite3.connect(args.research_db)
    try:
        conn.execute(_DDL)
        conn.execute("DELETE FROM e55_judge_rows")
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
                "INSERT INTO e55_judge_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            total += len(rows)
        conn.commit()
        n_db = conn.execute("SELECT COUNT(*) FROM e55_judge_rows").fetchone()[0]
        print(f"研究库 e55_judge_rows 装载 {n_db} 行（读 {total} 行）")
        if n_db != total:
            raise SystemExit("装载行数不符——fail-loud")
    finally:
        conn.close()

    # —— repo 提交面：sha256 清单 + （假设×臂×季）聚合 CSV ——
    manifest = {
        "note": "逐场判读轨迹 gz 原件不入 git（重跑逐字节可再生+研究库已持久化）",
        "persisted_in_research_db": "e55_judge_rows",
        "generated_at": now,
        "files": {},
    }
    agg: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for path in files:
        manifest["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        stem = path.name.removesuffix(".csv.gz")
        hyp_key, arm = stem.rsplit("_", 1)
        with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                agg[(_HYP_OF[hyp_key], arm, r["season"])].append(float(r["d"]))
    (REPORTS / "22-trajectories-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    agg_path = REPORTS / "22-trajectory-aggregates.csv"
    with agg_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["hyp", "arm", "season", "n", "mean_d", "sum_d"])
        for (hyp, arm, season), ds in sorted(agg.items()):
            writer.writerow([hyp, arm, season, len(ds), f"{sum(ds)/len(ds):.8f}",
                             f"{sum(ds):.6f}"])
    print(f"清单+聚合落盘：{REPORTS/'22-trajectories-manifest.json'} / {agg_path}")


if __name__ == "__main__":
    main()
