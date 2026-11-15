#!/usr/bin/env python3
"""E-64 陈盘猎手——回放读数（票 31 ③④；唯一一次读数，一读不回头）。

主统计量（prereg-29 E-64 段逐字）：逐注 EV=JC 陈价历史实现净值（扣 13%
抽水=按实际赔率结算，备案 8），九格（滞后桶×幅度档，市场=had）Bootstrap
CI + 单侧 p，m_full=9 BH 双报（raw+adj）；辅助=命中率 vs 抽水线、JC 收敛
率（E-06：后续价只做观测）；判决词两向照 prereg。

输出：reports/31-e64-replay.json（机读全文）+ reports/31-e64-bets.csv
（逐注审计面）+ stdout 判读摘要。
"""

from __future__ import annotations

import argparse
import bisect
import csv
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
import sys

sys.path.insert(0, str(HERE))

import e64_lib as L  # noqa: E402
import e64_pipeline as P  # noqa: E402

REPORTS = HERE.parents[1] / "reports"
# 无法识别注记线（总账 2026-11-12「无法识别」纪律的数字注脚；非门——
# E-64 无预注册 n 地板，本线只做报告注记）
UNIDENTIFIABLE_N = 30


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", default=".scratch/31-e64/extract")
    parser.add_argument("--bets-out", default=".scratch/31-e64/bets.parquet")
    parser.add_argument("--out", default=str(REPORTS / "31-e64-replay.json"))
    parser.add_argument("--csv-out", default=str(REPORTS / "31-e64-bets.csv"))
    args = parser.parse_args()

    faces_by_sid, sharp_by_sid, jc_faces = P.load_faces(Path(args.extract))
    result = P.assemble(faces_by_sid, sharp_by_sid, jc_faces)
    goals_by_sid = P.load_goals(Path(args.extract))
    bets = result.bets
    print(f"bets assembled: {len(bets)} (assembler 与 02 覆盖账同一段代码)")

    # —— 赛果并入 + 逐注 EV（唯一一次读数） ——
    rows: list[dict[str, object]] = []
    season_by_sid: dict[str, str] = {}
    league_by_sid: dict[str, str] = {}
    for faces in faces_by_sid.values():
        for face in faces:
            season_by_sid.setdefault(face.sid, face.season)
            league_by_sid.setdefault(face.sid, face.league_jc)
    for b in bets:
        hg, ag = goals_by_sid[b.sid]
        ev = L.realized_ev(b.odds, b.leg, hg, ag)
        # 收敛观测（E-06：只观测）
        jc = jc_faces[b.jc_match_id]
        j = bisect.bisect_right(jc.times, b.t_bet)
        conv = {
            "followed": j < len(jc.times),
            "leg_odds_next": jc.triples[j][L.LEGS.index(b.leg)] if j < len(jc.times) else None,
            "follow_delay_min": (jc.times[j] - b.t_bet) / L.MS_MIN if j < len(jc.times) else None,
        }
        rows.append(
            {
                "jc_match_id": b.jc_match_id,
                "sid": b.sid,
                "season": season_by_sid[b.sid],
                "league": league_by_sid[b.sid],
                "leg": b.leg,
                "odds": b.odds,
                "q_implied": b.q_implied,
                "p_new": b.p_new,
                "edge_ret_pct": b.edge_ret_pct,
                "delta_pp": b.delta_pp,
                "t_prev_ms": b.t_prev,
                "t_move_ms": b.t_move,
                "t_bet_ms": b.t_bet,
                "lag_ms": b.lag_ms,
                "lag_bin": L.lag_bucket(b.lag_ms),
                "mag_bin": b.mag_bin,
                "home_goals": hg,
                "away_goals": ag,
                "win": int(b.leg == ("h" if hg > ag else ("d" if hg == ag else "a"))),
                "ev": ev,
                "jc_followed": int(conv["followed"]),
                "jc_follow_delay_min": conv["follow_delay_min"],
                "jc_leg_odds_next": conv["leg_odds_next"],
            }
        )

    # —— 九格统计 ——
    rng = np.random.default_rng(L.BOOTSTRAP_SEED)
    cells: dict[tuple[str, str], dict[str, object]] = {}
    for lag in L.LAG_BINS:
        for mag in L.MAG_BINS:
            cell_rows = [r for r in rows if r["lag_bin"] == lag and r["mag_bin"] == mag]
            key = (lag, mag)
            n = len(cell_rows)
            if n == 0:
                cells[key] = {
                    "n": 0,
                    "ev_mean": None,
                    "ci95_lo": None,
                    "ci95_hi": None,
                    "ci90_lo": None,
                    "p_one_sided_boot": 1.0,
                    "t_stat": None,
                    "hit_rate": None,
                    "breakeven_line_mean": None,
                    "note": "空格（供给 0）——BH 占位 p=1.0（E-48 占位形态）",
                }
                continue
            evs = np.array([float(r["ev"]) for r in cell_rows])
            mids = np.array([str(r["jc_match_id"]) for r in cell_rows])
            stats = L.bootstrap_cell(evs, rng=rng)
            clus = L.cluster_bootstrap_cell(evs, mids, rng=rng)
            cells[key] = {
                **stats,
                "hit_rate": float(np.mean([r["win"] for r in cell_rows])),
                "breakeven_line_mean": float(np.mean([r["q_implied"] for r in cell_rows])),
                "cluster_ci95_lo": clus["ci95_lo"],
                "cluster_ci95_hi": clus["ci95_hi"],
                "n_matches": int(np.unique(mids).size),
                "unidentifiable": n < UNIDENTIFIABLE_N,
            }

    verdict = L.verdict_from_cells({k: v for k, v in cells.items()})

    # —— 辅助面：收敛率（全注池，E-06 观测） ——
    followed = [r for r in rows if r["jc_followed"]]
    shortened = [
        r
        for r in followed
        if r["jc_leg_odds_next"] is not None and r["jc_leg_odds_next"] < r["odds"]
    ]
    convergence = {
        "n_bets": len(rows),
        "jc_followed_any": len(followed),
        "follow_rate": len(followed) / len(rows) if rows else None,
        "leg_shortened_toward_sharp": len(shortened),
        "shorten_rate_given_follow": len(shortened) / len(followed) if followed else None,
        "follow_delay_min_median": float(np.median([r["jc_follow_delay_min"] for r in followed]))
        if followed
        else None,
    }

    # —— 汇总行（全注池不分格，描述性） ——
    all_evs = np.array([float(r["ev"]) for r in rows]) if rows else np.array([])
    overall = {
        "n_bets": len(rows),
        "n_matches": int(np.unique([str(r["jc_match_id"]) for r in rows]).size) if rows else 0,
        "ev_mean": float(all_evs.mean()) if all_evs.size else None,
        "hit_rate": float(np.mean([r["win"] for r in rows])) if rows else None,
        "breakeven_line_mean": float(np.mean([r["q_implied"] for r in rows])) if rows else None,
        "seasons": {},
        "leagues": {},
        "legs": {},
    }
    overall["seasons"] = dict(sorted(Counter(str(r["season"]) for r in rows).items()))
    overall["leagues"] = dict(sorted(Counter(str(r["league"]) for r in rows).items()))
    overall["legs"] = dict(sorted(Counter(str(r["leg"]) for r in rows).items()))

    report = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg": "prereg-29 E-64（research/31-stale-hunter-prereg.md）",
        "bootstrap": {"B": L.BOOTSTRAP_B, "seed": L.BOOTSTRAP_SEED, "ci": "percentile 95/90"},
        "cells": {f"{lag}|{mag}": stats for (lag, mag), stats in sorted(cells.items())},
        "overall": overall,
        "convergence": convergence,
        "verdict": verdict,
        "coverage_ref": "reports/31-coverage.json",
    }
    P.json_dump(report, Path(args.out))

    # 逐注审计 CSV
    with Path(args.csv_out).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"\ncells (n / EV / CI95):")
    for (lag, mag), stats in sorted(cells.items()):
        ev = stats.get("ev_mean")
        lo, hi = stats.get("ci95_lo"), stats.get("ci95_hi")
        print(
            f"  {lag:8s}|{mag:6s} n={stats['n']:3d} EV={'—' if ev is None else f'{ev:+.1%}'} "
            f"CI=[{'—' if lo is None else f'{lo:+.1%}'}, {'—' if hi is None else f'{hi:+.1%}'}] "
            f"p={stats['p_one_sided_boot']:.4f} adj={verdict['adj_p'].get(f'{lag}|{mag}', 1.0):.4f}"
        )
    print(f"\noverall: n={overall['n_bets']} EV={overall['ev_mean']} hit={overall['hit_rate']} line={overall['breakeven_line_mean']}")
    print(f"convergence: {convergence}")
    print(f"\nVERDICT: {verdict['verdict']}")
    print(f"winners: {verdict['winners']}")


if __name__ == "__main__":
    main()
