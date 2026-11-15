#!/usr/bin/env python3
"""票 35 · 步骤 2：fade-the-shade 主读数（单次历史回放，一读不回头）。

判据（prereg-32 逐字）：遮蔽方向的反向腿在 JC 实际赔率下扣 13% 抽水的历史
逐注 EV，逐格（两赔率带×两腿）Bootstrap CI；m_full=4 BH 双报；判决词两向。
实现层约定八条备案于 ``e66_lib.py`` 模块头（fade 腿=对侧球队胜腿、方向先验
=E-62 冻结 shade_dir=+1、抽水=实际赔率结算自动满足、seed/B/字典序、BH 占位）。

产物（worktree ``.scratch/fm35-out/``）：35-e66-fade.json（机器账）+
35-e66-bets.csv（逐注审计面）+ step2.log（原始输出）。

用法（worktree 根，01 复现门全过后）：
uv run --no-sync python docs/plans/feature-mining-20261115/research/35-e66-europa/02_fade.py
"""

from __future__ import annotations

import csv
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e66_lib as G  # noqa: E402
import e62_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM35_OUT", HERE.parents[4] / ".scratch" / "fm35-out"))
FACES_DIR = OUT_DIR / "faces"
PP = 100.0

FADE_LEG_ZH = {"home": "主胜", "away": "客胜"}
OUTCOME_ZH = {0: "主胜", 1: "平", 2: "客胜"}


def main() -> int:
    lines: list[str] = []
    say = lines.append
    t0 = time.time()
    say(f"=== 票 35 步骤 2 · fade-the-shade 主读数 · {time.strftime('%F %T')} ===")
    say(f"冻结参数：B={G.BOOTSTRAP_B} seed={G.BOOTSTRAP_SEED} m_full={G.M_FULL} α={G.ALPHA}")

    gate = json.loads((OUT_DIR / "35-gate.json").read_text(encoding="utf-8"))
    if "gate_a" not in gate or "gate_b" not in gate:
        print("复现门账缺失——先跑 01_gate_face.py 且全过（一读不回头防线）", file=sys.stderr)
        return 2

    with (FACES_DIR / "matches_had_e66.jsonl").open(encoding="utf-8") as fh:
        had_rows = [json.loads(line) for line in fh if line.strip()]
    europa = [r for r in had_rows if r["league"] == G.LEAGUE]
    say(f"面行：had 全量 {len(had_rows)} / {G.LEAGUE} {len(europa)} 场")

    # -------------------------------- 格构造+逐注发射（备案 2/3/4）
    bets: list[dict[str, Any]] = []
    cov = {
        "draw_leg_in_band": 0,  # 平局腿落带计数（预期 0，不入格——备案 2）
        "both_team_legs_same_band": defaultdict(int),  # 同场两队腿同带（两注异格）
        "legs_out_of_band": 0,
    }
    for r in europa:
        band_d = L.odds_band(r["odds"][1])
        if band_d in G.CANDIDATE_BANDS:
            cov["draw_leg_in_band"] += 1
        in_band: list[tuple[int, int]] = []
        for leg_idx, leg_name in ((0, "home"), (2, "away")):
            band = L.odds_band(r["odds"][leg_idx])
            if band is None or band not in G.CANDIDATE_BANDS:
                continue
            in_band.append((leg_idx, band))
        if len({b for _, b in in_band}) < len(in_band):
            cov["both_team_legs_same_band"][str(in_band[0][1])] += 1
        for leg_idx, band in in_band:
            shaded = "home" if leg_idx == 0 else "away"
            fade = G.fade_leg(shaded)
            o_fade = r["odds"][G.LEG_INDEX[fade]]
            if not (o_fade > 1.0):  # 面恒等式已保证；fail-loud 护栏
                msg = f"fade 腿无效价 {o_fade}（sid={r['sid']}）——面装配破损"
                raise RuntimeError(msg)
            outcome = G.outcome_index(r["hg"], r["ag"])
            bets.append(
                {
                    "sid": r["sid"],
                    "jc_match_id": r["jc_match_id"],
                    "season": r["season"],
                    "year": r["year"],
                    "band": band,
                    "shaded_leg": shaded,
                    "fade_leg": fade,
                    "odds_shaded": r["odds"][leg_idx],
                    "odds_fade": o_fade,
                    "tilt_pp": (r["pi_jc"][leg_idx] - r["pi_sharp"][leg_idx]) * PP,
                    "abs_gap_pp": abs(r["pi_jc"][leg_idx] - r["pi_sharp"][leg_idx]) * PP,
                    "vig_pp": r["vig_band"][leg_idx] * PP,
                    "outcome": outcome,
                    "ev": G.realized_ev(o_fade, fade, r["hg"], r["ag"]),
                }
            )

    by_cell: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for b in bets:
        by_cell[G.cell_key(b["band"], b["shaded_leg"])].append(b)
    say(
        f"逐注发射：{len(bets)} 注 / 场 {len({b['sid'] for b in bets})}"
        f"（平局腿落带 {cov['draw_leg_in_band']}；同场两队腿同带 {dict(cov['both_team_legs_same_band'])}）"
    )

    # -------------------------------- 覆盖账（n 面；格实测 tilt 只作注记——备案 3）
    coverage_cells: dict[str, dict[str, Any]] = {}
    for key in sorted(by_cell):
        cell_bets = by_cell[key]
        tilts = np.array([b["tilt_pp"] for b in cell_bets])
        abs_gaps = np.array([b["abs_gap_pp"] for b in cell_bets])
        vigs = np.array([b["vig_pp"] for b in cell_bets])
        o_fades = np.array([b["odds_fade"] for b in cell_bets])
        label = G.cell_label(*key)
        mean_tilt = float(tilts.mean())
        coverage_cells[label] = {
            "n": len(cell_bets),
            "n_matches": len({b["sid"] for b in cell_bets}),
            "mean_tilt_pp": mean_tilt,
            "tilt_sign_matches_e62": (1 if mean_tilt > 0 else (-1 if mean_tilt < 0 else 0)) == G.E62_SHADE_DIR[key[0]],
            "mean_abs_gap_pp": float(abs_gaps.mean()),
            "mean_vig_band_pp": float(vigs.mean()),
            "odds_fade_mean": float(o_fades.mean()),
            "odds_fade_min": float(o_fades.min()),
            "odds_fade_max": float(o_fades.max()),
            "implied_breakeven_mean": float((1.0 / o_fades).mean()),
            "hit_rate": float(np.mean([b["outcome"] == G.LEG_INDEX[b["fade_leg"]] for b in cell_bets])),
        }
        say(
            f"格 {label}：n={len(cell_bets)}（{coverage_cells[label]['n_matches']} 场）"
            f" 实测 tilt={mean_tilt:+.3f}pp（E-62 冻结向 {G.E62_SHADE_DIR[key[0]]:+d}"
            f"{'一致' if coverage_cells[label]['tilt_sign_matches_e62'] else '⚠反向'}）"
            f" |gap|={coverage_cells[label]['mean_abs_gap_pp']:.3f}pp"
            f" fade 赔率 {o_fades.min():.2f}–{o_fades.max():.2f}（隐含盈亏平衡 {coverage_cells[label]['implied_breakeven_mean']:.3f}）"
        )

    # -------------------------------- 主统计量：Bootstrap（备案 5，字典序=确定性）
    rng = np.random.default_rng(G.BOOTSTRAP_SEED)
    stats: dict[tuple[int, str], dict[str, Any]] = {}
    for key in sorted(by_cell):
        evs = np.array([b["ev"] for b in by_cell[key]])
        stats[key] = G.bootstrap_cell(evs, rng=rng)
    # 按场聚类敏感性臂（非门；第二轮字典序遍历，同一 Generator 确定性续抽）
    for key in sorted(by_cell):
        evs = np.array([b["ev"] for b in by_cell[key]])
        sids = np.array([b["sid"] for b in by_cell[key]])
        stats[key]["cluster"] = G.cluster_bootstrap_cell(evs, sids, rng=rng)

    # 全四格入 BH 族（空格 p=1.0 占位——m_full=4 形态，备案 6）
    cells_full: dict[tuple[int, str], dict[str, Any]] = {}
    for band in G.CANDIDATE_BANDS:
        for leg in G.SHADE_LEGS:
            key = G.cell_key(band, leg)
            cells_full[key] = stats.get(key, {"n": 0})
    verdict = G.verdict_from_cells(cells_full)

    say("== 主读数（扣 13% 抽水=按 JC 实际赔率结算；95% percentile CI；单侧 add-one p） ==")
    for key in sorted(cells_full):
        s = cells_full[key]
        label = G.cell_label(*key)
        if s.get("n", 0) == 0:
            say(f"格 {label}：供给 0（BH 占位 p=1.0）")
            continue
        say(
            f"格 {label}：n={s['n']} EV={s['ev_mean']:+.4f} CI95=[{s['ci95_lo']:+.4f}, {s['ci95_hi']:+.4f}]"
            f" p={s['p_one_sided_boot']:.4f} adj={verdict['adj_p'][label]:.4f}"
            f"（t={s['t_stat']:+.2f}；按场聚类 CI [{s['cluster']['ci95_lo']:+.4f}, {s['cluster']['ci95_hi']:+.4f}]）"
        )
    say(f"判决：{verdict['verdict']}（过门格 {verdict['winners'] or '无'}）")

    # 全注池描述（辅助）
    all_evs = np.array([b["ev"] for b in bets])
    pool = {
        "n": len(bets),
        "n_matches": len({b["sid"] for b in bets}),
        "ev_mean": float(all_evs.mean()) if bets else float("nan"),
        "hit_rate": float(np.mean([b["outcome"] == G.LEG_INDEX[b["fade_leg"]] for b in bets])) if bets else float("nan"),
        "seasons": dict(sorted(Counter([b["season"] for b in bets]).items())),
        "years": dict(sorted(Counter([b["year"] for b in bets]).items())),
    }
    say(
        f"全注池：n={pool['n']}（{pool['n_matches']} 场）EV={pool['ev_mean']:+.4f}"
        f" 命中率 {pool['hit_rate']:.3f}；赛季分布 {pool['seasons']}"
    )

    # -------------------------------- 落盘（机器账+逐注审计面+原始输出）
    machine = {
        "built_at": time.strftime("%F %T"),
        "prereg": "research/35-e66-europa-shade-prereg.md（prereg-32 逐字）",
        "frozen": {
            "league": G.LEAGUE,
            "bands": [L.BAND_LABELS[b] for b in G.CANDIDATE_BANDS],
            "e62_shade_dir": G.E62_SHADE_DIR,
            "bootstrap_b": G.BOOTSTRAP_B,
            "bootstrap_seed": G.BOOTSTRAP_SEED,
            "m_full": G.M_FULL,
            "alpha": G.ALPHA,
            "commission": "13% 含于 JC 实际赔率（总账 2026-11-12 人裁；结算自动满足）",
        },
        "face": {
            "had_rows": len(had_rows),
            "europa_rows": len(europa),
            "gate_json": "35-gate.json（两级复现门全过）",
        },
        "coverage": {
            "draw_leg_in_band": cov["draw_leg_in_band"],
            "both_team_legs_same_band": {str(k): v for k, v in cov["both_team_legs_same_band"].items()},
            "cells": coverage_cells,
        },
        "cells": {
            G.cell_label(*k): (
                {kk: vv for kk, vv in v.items() if kk != "cluster"}
                | {"cluster_ci95": [v["cluster"]["ci95_lo"], v["cluster"]["ci95_hi"]], "n_matches": v["cluster"]["n_matches"]}
                if v.get("n", 0) > 0
                else v
            )
            for k, v in cells_full.items()
        },
        "pool_all_bets": pool,
        "bh_adj_p": verdict["adj_p"],
        "verdict": verdict["verdict"],
        "winners": verdict["winners"],
    }
    (OUT_DIR / "35-e66-fade.json").write_text(
        json.dumps(machine, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )

    with (OUT_DIR / "35-e66-bets.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "sid", "jc_match_id", "season", "year", "band", "shaded_leg", "fade_leg",
                "odds_shaded", "odds_fade", "tilt_pp", "abs_gap_pp", "vig_pp",
                "outcome", "ev",
            ]
        )
        for b in sorted(bets, key=lambda x: (x["band"], x["shaded_leg"], x["sid"])):
            w.writerow(
                [
                    b["sid"], b["jc_match_id"], b["season"], b["year"],
                    L.BAND_LABELS[b["band"]],
                    FADE_LEG_ZH[b["shaded_leg"]], FADE_LEG_ZH[b["fade_leg"]],
                    b["odds_shaded"], b["odds_fade"],
                    round(b["tilt_pp"], 6), round(b["abs_gap_pp"], 6), round(b["vig_pp"], 6),
                    OUTCOME_ZH[b["outcome"]], round(b["ev"], 6),
                ]
            )

    say(f"=== 步骤 2 完成（{time.time()-t0:.1f}s）===")
    (OUT_DIR / "step2.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
