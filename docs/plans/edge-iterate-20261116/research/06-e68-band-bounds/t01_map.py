#!/usr/bin/env python
"""E-68 ttg 带票合成定价地图（T-01，描述性零判读门）——入库版。

原件=.scratch/ttg-band-20261116/t01_map.py（2026-11-16 首读，研究件当时
不进 repo）；2026-11-18 edge-correct 票 08 可审查性补齐入库。改动仅限
路径锚定（REPO 根解析+research 库绝对锚定，从 repo 根可复跑），读数
逻辑与原件逐字一致。

anchor=OU/AH 收盘线→λ±→独立 Poisson 比分格→总进球分布（C 臂同构零拟合件）；
implied=bronze ttgList 末笔八档 1/o；地图=逐档/逐带 gap×联赛×era；
恒等门=十年面 overround 对 E-65 钉数（1.2786）±0.03 复现（提取口径自证）。
候选格只列不判（人裁后另立 prereg）。
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import duckdb

# 研究票：docs/ 下脚本不入产品 lint（pyproject ruff exclude=docs）
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.corpus_store import CorpusStore  # noqa: E402
from goalx_backend.data.jc_srct_identity import JC_PROVIDER, JC_SP_DATASET  # noqa: E402

BOARD = HERE
# worktree 下 data/ 为符号链接（主库只读）；research 库从 REPO 锚定（cwd 无关）
RESEARCH_DB = REPO / "data" / "goalx-research.db"
BINS = list(range(8))  # s0..s7（s7=7+）
BANDS: list[tuple[str, list[int]]] = [
    ("23", [2, 3]),
    ("123", [1, 2, 3]),
    ("0123", [0, 1, 2, 3]),
    ("2345", [2, 3, 4, 5]),
    ("45", [4, 5]),
    ("67p", [6, 7]),
]
TOP_LEAGUE_MIN_N = 200


def poisson_pmf_vec(lam: float, kmax: int = 12) -> list[float]:
    logs = [0.0]
    for k in range(1, kmax + 1):
        logs.append(logs[k - 1] + math.log(k))
    loglam = math.log(max(lam, 1e-9))
    out = [math.exp(k * loglam - lam - logs[k]) for k in range(kmax + 1)]
    out[-1] += max(0.0, 1.0 - sum(out))  # 尾并入末格
    return out


def total_pmf(lam_h: float, lam_a: float) -> list[float]:
    ph, pa = poisson_pmf_vec(lam_h), poisson_pmf_vec(lam_a)
    tot = [0.0] * (len(ph) + len(pa) - 1)
    for i, p in enumerate(ph):
        for j, q in enumerate(pa):
            tot[i + j] += p * q
    return tot  # tot[k]=P(总进球=k)（末格含尾）


def bin_prob(tot: list[float], k: int) -> float:
    if k < len(tot) - 1:
        return tot[k]
    return sum(tot[k:])  # 7+=k 及以上合并


def main() -> None:
    settings = get_settings()
    # ---- 1) bronze ttg 末笔八档 + 单关旗（latest-wins）----
    store = CorpusStore(settings.corpus_root)
    ttg: dict[str, dict] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        p = json.loads(line)
        if not (isinstance(p, dict) and isinstance(p.get("sid"), str)):
            continue
        oh = p.get("payload", {}).get("oddsHistory")
        if not isinstance(oh, dict):
            continue
        lst = oh.get("ttgList")
        if isinstance(lst, list) and lst:
            sl = {
                str(e.get("poolCode")): str(e.get("single"))
                for e in (oh.get("singleList") or [])
                if isinstance(e, dict)
            }
            ttg[p["sid"]] = {
                "close": lst[-1],
                "single": sl.get("TTG") == "1",
            }

    # ---- 2) 桥 tier1/2/4 → match_features（OU/AH 线+比分+联赛+era）----
    rconn = sqlite3.connect(str(RESEARCH_DB))
    bridge = rconn.execute(
        "select jc_match_id, sid from jc_srct_identity"
        " where tier in ('tier1','tier2','tier4')"
    ).fetchall()
    rconn.close()
    sid_of_mid = dict(bridge)

    dcon = duckdb.connect(
        str(settings.corpus_root / "duckdb" / "corpus.duckdb"), read_only=True
    )
    mf = {
        r[0]: r
        for r in dcon.execute(
            """
            select sid, league, era, home_goals, away_goals,
                   ou_close_line_med, ah_close_line_med
            from match_features
            where home_goals is not null and away_goals is not null
              and coalesce(admin_excluded, false) = false
              and ou_close_line_med is not null
              and ah_close_line_med is not null
            """
        ).fetchall()
    }
    dcon.close()

    # ---- 3) 组行 + 符号/恒等门 ----
    rows = []
    overrounds = []
    sign_check = defaultdict(list)  # AH 线档 → 实测净胜球均值
    for mid, snap in ttg.items():
        sid = sid_of_mid.get(mid)
        if sid is None or sid not in mf:
            continue
        _, league, era, hg, ag, ou, ah = mf[sid]
        close = snap["close"]
        odds = []
        ok = True
        for k in BINS:
            o = float(close.get(f"s{k}") or 0)
            if not (o and o > 1.01):  # 三价>1 守卫（spec §2.7 同款）
                ok = False
                break
            odds.append(o)
        if not ok:
            continue
        q = [1.0 / o for o in odds]
        overrounds.append(sum(q))
        sign_check[round(float(ah))].append(float(hg) - float(ag))
        lam_h = max(0.05, (float(ou) + float(ah)) / 2)
        lam_a = max(0.05, (float(ou) - float(ah)) / 2)
        tot = total_pmf(lam_h, lam_a)
        rows.append(
            {
                "sid": sid,
                "league": league,
                "era": era,
                "goals": int(hg) + int(ag),
                "q": q,
                "p": [bin_prob(tot, k) for k in BINS],
                "single": snap["single"],
            }
        )

    overrounds.sort()
    n = len(overrounds)
    med = overrounds[n // 2] if n else 0.0
    # 恒等门：E-65 ttg overround 1.2786 ±0.03
    gate = abs(med - 1.2786) <= 0.03

    # ---- 4) 地图 ----
    decade_bin = []
    for k in BINS:
        mq = sum(r["q"][k] for r in rows) / n
        mp = sum(r["p"][k] for r in rows) / n
        decade_bin.append(
            {"bin": f"s{k}{'+' if k == 7 else ''}", "q_implied": round(mq, 4),
             "p_fair": round(mp, 4), "gap_q_minus_p": round(mq - mp, 4)}
        )
    band_cells: list[dict] = []
    for name, ks in BANDS:
        cell_q = sum(sum(r["q"][k] for k in ks) for r in rows) / n
        cell_p = sum(sum(r["p"][k] for k in ks) for r in rows) / n
        pos_share = sum(
            1 for r in rows if sum(r["q"][k] for k in ks) < sum(r["p"][k] for k in ks)
        ) / n
        band_cells.append(
            {"band": name, "q_mass": round(cell_q, 4), "p_mass": round(cell_p, 4),
             "eff_overround": round(cell_q / cell_p, 4) if cell_p else None,
             "pos_gap_share": round(pos_share, 4)}
        )
    # 联赛×带 候选格（只列不判）
    lg_band = defaultdict(list)
    for r in rows:
        for name, ks in BANDS:
            lg_band[(r["league"], name)].append(
                (sum(r["q"][k] for k in ks), sum(r["p"][k] for k in ks))
            )
    candidates = []
    for (lg, name), vals in sorted(lg_band.items()):
        if len(vals) < TOP_LEAGUE_MIN_N:
            continue
        mq = sum(v[0] for v in vals) / len(vals)
        mp = sum(v[1] for v in vals) / len(vals)
        if mq < mp:
            candidates.append(
                {"league": lg, "band": name, "n": len(vals),
                 "q_mass": round(mq, 4), "p_mass": round(mp, 4),
                 "eff_overround": round(mq / mp, 4)}
            )
    # s*f 旗分布（末笔）
    fdist = defaultdict(int)
    for mid, snap in ttg.items():
        for k in BINS:
            fdist[str(snap["close"].get(f"s{k}f"))] += 1
    f_total = sum(fdist.values())

    report = {
        "rows": n,
        "single_open_share": round(sum(r["single"] for r in rows) / n, 4),
        "median_overround": round(med, 4),
        "e65_gate_1p2786_pm_0p03": gate,
        "era_bins": {
            era: [
                {"bin": f"s{k}{'+' if k == 7 else ''}",
                 "gap": round(
                     sum(r["q"][k] - r["p"][k] for r in rows if r["era"] == era)
                     / max(1, sum(1 for r in rows if r["era"] == era)), 4)}
                for k in BINS
            ]
            for era in sorted({r["era"] for r in rows})
        },
        "decade_bins": decade_bin,
        "band_cells": band_cells,
        "league_band_candidates": candidates,
        "sign_check_ah_line_vs_margin": {
            str(k): round(sum(v) / len(v), 3)
            for k, v in sorted(sign_check.items()) if len(v) >= 100
        },
        "sf_flag_dist": {k: round(v / f_total, 4) for k, v in sorted(fdist.items())},
    }
    (BOARD / "t01-ttg-map.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps({k: report[k] for k in (
        "rows", "single_open_share", "median_overround", "e65_gate_1p2786_pm_0p03")},
        ensure_ascii=False))
    print("sign(AH线→净胜球):", report["sign_check_ah_line_vs_margin"])
    print("sf旗分布:", report["sf_flag_dist"])
    print("带格:", json.dumps(report["band_cells"], ensure_ascii=False))
    print("联赛×带候选格数:", len(report["league_band_candidates"]))


if __name__ == "__main__":
    main()
