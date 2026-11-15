#!/usr/bin/env python3
"""E-55 覆盖账（判读前置件；prereg 19-motivation §3.1/§4——冻结后、首跑前一次性出）。

逐格 n（假设×段位×联赛）、scope 剔除计数、基线共识可得率、nextlg 幻影
排名 NULL 率、H-W3 留力供给格（无欲侧×下强）——未达供给门槛的格机械
剔除留痕（n 相关、p 无关，§4 供给门槛；禁按 p 筛）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e55_common import EVAL_SEASON_MAX, SUPPLY_N_FLOOR, segment_of  # noqa: E402
from face_assembly import assemble_face  # noqa: E402

from goalx_backend.data import corpus_duckdb  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument(
        "--out", default=str(HERE.parents[1] / "reports" / "22-coverage.json")
    )
    args = parser.parse_args()

    with corpus_duckdb.reader() as duck_con:
        if duck_con is None:
            raise SystemExit("corpus duckdb 桥降级——覆盖账无法装配")
        faces, account, frozen, arms = assemble_face(args.research_db, duck_con)

    report: dict[str, object] = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "eval_window": f"≤{EVAL_SEASON_MAX}（2627 进行季排除；1516/1617 基线缺自然缺席）",
        "assembly": account,
        "hw3_elo_frozen": frozen,
    }

    # —— 假设级 n 与供给门槛（§4：假设级 n≥200；E-32 n 地板） ——
    hyp_n = {k: len(v) for k, v in faces.items()}
    report["hypothesis_n"] = hyp_n
    report["supply_gate"] = {
        "floor": SUPPLY_N_FLOOR,
        "pass": {k: n >= SUPPLY_N_FLOOR for k, n in hyp_n.items()},
    }

    # —— 段位×联赛描述格（§4：描述格 n≥200 才入描述表） ——
    # 段位以哑变量入特征块；描述格从 context 面重取（同口径 segment_of）
    seg_league: Counter[tuple[str, str, str]] = Counter()
    league_n: Counter[tuple[str, str]] = Counter()
    season_n: Counter[tuple[str, str]] = Counter()
    research = sqlite3.connect(f"file:{args.research_db}?mode=ro", uri=True)
    research.row_factory = sqlite3.Row
    seg_of_sid: dict[str, str | None] = {}
    for r in research.execute(
        """
        SELECT sid, round_index, rounds_in_group FROM decade_match_context
        WHERE stage = 'league' AND scope_flag IS NULL AND home_rank_pre IS NOT NULL
        """
    ):
        seg_of_sid[str(r["sid"])] = segment_of(r["round_index"], r["rounds_in_group"])
    research.close()
    for row in faces["W1"]:
        seg = seg_of_sid.get(row.sid)
        if seg is None:
            continue
        seg_league[(seg, row.league, "W1/W2")] += 1
        league_n[(row.league, "W1/W2")] += 1
        season_n[(row.season, "W1/W2")] += 1
    for row in faces["W3"]:
        season_n[(row.season, "W3")] += 1
        league_n[(row.league, "W3")] += 1
        seg = seg_of_sid.get(row.sid)
        if seg is not None:
            seg_league[(seg, row.league, "W3")] += 1
    report["segment_by_league"] = [
        {"segment": s, "league": lg, "hyp": h, "n": n, "meets_200": n >= SUPPLY_N_FLOOR}
        for (s, lg, h), n in sorted(seg_league.items())
    ]
    report["league_n"] = [
        {"league": lg, "hyp": h, "n": n} for (lg, h), n in sorted(league_n.items())
    ]
    report["season_n"] = [
        {"season": s, "hyp": h, "n": n} for (s, h), n in sorted(season_n.items())
    ]

    # —— H-W3 留力供给格（无欲侧×下强；§3.1 占位 *≈0.5–1.5 万* 钉值） ——
    supply_grid: Counter[str] = Counter()
    for row in faces["W3"]:
        hh = row.z.get("hold_home")
        ha = row.z.get("hold_away")
        supply_grid["n_rows"] += 1
        supply_grid["hold_home=1"] += 1 if hh == 1.0 else 0
        supply_grid["hold_away=1"] += 1 if ha == 1.0 else 0
        supply_grid["hold_any=1"] += 1 if (hh == 1.0 or ha == 1.0) else 0
        supply_grid["hold_both=1"] += 1 if (hh == 1.0 and ha == 1.0) else 0
    for row in arms["W3_next_arm"]:
        hh = row.z.get("hold_home")
        ha = row.z.get("hold_away")
        supply_grid["next_arm_n_rows"] += 1
        supply_grid["next_arm_hold_any=1"] += 1 if (hh == 1.0 or ha == 1.0) else 0
    report["hw3_supply_grid"] = dict(supply_grid)

    # —— nextlg 幻影排名 NULL 率（§1.1 F5 注记） ——
    sched_total = account["league_rows_joined"]
    report["nextlg_phantom_rate"] = {
        "league_rows_joined": sched_total,
        "hw3_nextlg_missing": account["hw3_nextlg_missing"],
        "hw3_phantom_rank": account["hw3_phantom_rank"],
        "hw3_pairing_unsafe": account["hw3_pairing_unsafe"],
        "w3_main_rows": account["w3_main_rows"],
    }
    report["baseline_consensus"] = {
        "universe_in_window": account["universe_rows"]
        - account["season_excluded_2627"],
        "with_consensus": account["universe_rows"]
        - account["season_excluded_2627"]
        - account["no_consensus"]
        - account["context_missing"],
        "no_consensus": account["no_consensus"],
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
