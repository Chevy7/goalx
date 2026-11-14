#!/usr/bin/env python3
"""E-48 D 线 · H13 dead rubber 末轮战意差——甲案收档跑数
（prereg-e48-route-d.md §1.4/§5.4/§8，frozen 2026-11-14；H13 收档令 2026-11-14）。

**甲案（人裁冻结）**：判读面=末两轮字面 n=67（队相对口径）；只产描述性读数
+预注册判决词「无法识别（功效不足，n=67，MDE₈₀ 随报）」；不进三窗判读机械、
不入 BH 族；末三轮 156/末四轮 275/无欲对峙 474 只作附录描述对照。

实现层约定（备案）：
1. **主库直读**（收档令：长写事务已清）——prematch_standings 表与
   face_derive_state stats 直读 ro；corpus duckdb/bronze 只读直开；零写任何库。
2. **重算对账三层**（收档令：stats 快照=22,182 行与 40 格 39 准入对齐才算数）：
   - 锚核对：表行数/格数/准入/quarantine/全局 CV vs 冻结钉值（§2 装配警报面）；
   - 表内容=同实现：ps.reconstruct_cell_rows 重派生（main checkout A 件
     b7b6daf，B 件计数的同一实现——2bc6541→b7b6daf 对 cluster/累计零行为差，
     diff 核过仅 docstring/报告面）逐行对表全量比对；
   - n 重算：B 件计数逻辑逐字复用（dead_flags/cell_dead_pairs/SLOTS）对
     corpus 重算，对 §8 冻结数字（553/67/17/156/275/474/12、flags 50/81/312、
     E±1 74/67/83、滚动 183/47、三季+滚动 114、逐格末两轮场数表）。
3. **碎裂度快照**：cells_cluster 40 格全表随账落盘（冻结件要求）；prereg §1.4
   review 概要句「40 格中 33 格碎裂、完整季簇数 +2~+7」在两种自然定义下均
   不可精确复现（vs官方 26/30 格、范围 +2..+9；vs期望〔存储口径〕34/40 格、
   完整季范围 0..13）——硬锚（行数/格数/准入/quarantine/CV）全对齐故无装配
   漂移证据，概要句按「约数表述」如实注记待人裁，不静默放过不虚报警报。
4. **描述性读数（§5.4 甲案面）**：JC had gap（π_JC−π_锚，π=各自简单归一
   〔E-45 适配 avgc 简单归一主锚纪律〕，锚=match_features.avgc_* FD 欧收共识）
   逐窗（2023-24=验证窗季/2024-25+2025-26=确认窗季——描述性分段，非判读）：
   无欲方胜/平/活方胜三向 mean gap±SE、MDE₈₀=2.802·SE；o≥4–8 冷门格聚焦
   （无欲方 JC 胜赔带）+@o=2.0 需 ~6.7pp 冻结注记原文；JC/avgc 双锚供给账
   （苏超断供 SC0 先例注记：一死一活苏超面 2/35）；E±1 敏感性随报。
5. H13 判读不消费 prematch_standings 表外任何新派生（红线 6；本脚本零新表）。

用法：uv run python .scratch/edge-deep-20261113/research/d-line/run_e48_h13.py
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

import duckdb
import numpy as np
import sqlite3

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
E40_RUN = HERE.parents[3] / "docs" / "plans" / "edge-research-20261112" / "research" / "13-route-a-run"
sys.path.insert(0, str(E40_RUN))
sys.path.insert(0, str(E40_RUN.parent / "10-feature-surface"))
sys.path.insert(0, str(E40_RUN.parents[3] / "apps" / "backend" / "src"))

import build_face as bf  # noqa: E402
import run_e48_h1h3 as d13  # noqa: E402
from goalx_backend.data import prematch_standings as ps  # noqa: E402
from goalx_backend.data.corpus_store import CorpusStore  # noqa: E402
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

MAIN_DB = "/Users/chevy/Desktop/code/goalx/data/goalx.db"
CORPUS = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
RAW_OUT = HERE / "e48-h13-raw-output.txt"
JSON_OUT = HERE / "e48-h13-account.json"

COMPLETE_SEASONS = ("2023-24", "2024-25", "2025-26")
ROLLING_SEASON = "2026-27"
# 冻结钉值（prereg §2/§8 + 收档令）
PIN_ROWS = 22182
PIN_CELLS = 40
PIN_ADMITTED = 39
PIN_QUARANTINE = [{"league": "土超", "season": "2024-25", "agreement": 0.8489250435793143, "n_obs": 12047}]
PIN_CV = 0.9762191612443786
PIN_LAST2_N = 553
PIN_DEAD_ALIVE = 67
PIN_LAST1 = 17
PIN_LAST3 = 156
PIN_LAST4 = 275
PIN_BOTH_DEAD = 474
PIN_BOTH_ALIVE = 12
PIN_FLAGS = (50, 81, 312)
PIN_EPM1, PIN_E0, PIN_EPP1 = 74, 67, 83
PIN_ROLL_N, PIN_ROLL_DA = 183, 47
PIN_ROLL_TOTAL_DA = 114
PIN_PERCELL_LAST2 = {  # §8 逐格末两轮场数（2023-24/2024-25/2025-26）
    "英超": (18, 20, 20), "西甲": (20, 20, 20), "德甲": (18, 18, 18),
    "意甲": (19, 20, 20), "法甲": (16, 18, 16), "英冠": (23, 24, 23),
    "苏超": (11, 12, 12), "土超": (20, 18, 20), "荷甲": (18, 18, 18),
    "葡超": (18, 19, 18),
}
SLOTS: dict[str, tuple[int, int, int]] = {
    "英超": (7, 3, 3), "西甲": (7, 3, 3), "德甲": (6, 2, 3), "意甲": (7, 3, 3),
    "法甲": (5, 2, 3), "英冠": (6, 3, 3), "苏超": (3, 1, 1), "土超": (4, 3, 3),
    "荷甲": (4, 2, 3), "葡超": (4, 2, 3),
}
H13_LEAGUES: tuple[str, ...] = tuple(SLOTS)
MDE80_K = 2.802


# ---------------- B 件计数逻辑（h13-count.py 逐字复用；ps 改自 main checkout） ----------------

def dead_flags(pts, rem, team, slots):
    e_slots, r_direct, r_safe = slots
    n = len(pts)
    maxpts = {u: pts[u] + 3 * rem[u] for u in pts}
    others_max = {u: v for u, v in maxpts.items() if u != team}
    best_rival = max(others_max.values())
    secured_title = pts[team] > best_rival
    cannot_win_title = best_rival > maxpts[team]
    above_max = sum(1 for v in others_max.values() if v > maxpts[team])
    cannot_reach_europe = above_max >= e_slots
    secured_europe = sum(1 for v in others_max.values() if v > pts[team]) < e_slots
    guaranteed_below = sum(1 for u, v in others_max.items() if v < pts[team])
    safe = guaranteed_below >= r_safe
    guaranteed_above = sum(1 for u in others_max if pts[u] > maxpts[team])
    relegated = guaranteed_above >= n - r_direct
    dead = (secured_title or cannot_win_title) and (secured_europe or cannot_reach_europe)
    dead = dead and (safe or relegated)
    return {
        "dead": dead, "secured_title": secured_title, "cannot_win_title": cannot_win_title,
        "secured_europe": secured_europe, "cannot_reach_europe": cannot_reach_europe,
        "safe": safe, "relegated": relegated,
    }


def cell_dead_pairs(matches, slots):
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.sid))
    rounds = ps.cluster_matchdays(ordered)
    states = ps._accumulate_states(ordered)
    total_matches: dict[str, int] = defaultdict(int)
    for m in ordered:
        total_matches[m.home] += 1
        total_matches[m.away] += 1
    last_round = max(rounds)

    def remaining_incl(state, team):
        played = state[team].played if team in state else 0
        return total_matches[team] - played

    per_gap_tr: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    detail = []
    for i, m in enumerate(ordered):
        state = states[i]
        gap_tr = max(remaining_incl(state, m.home), remaining_incl(state, m.away))

        def judge(team):
            pts = {
                u: (s.pts_home + s.pts_away) if (s := state.get(u)) else 0
                for u in total_matches
            }
            rem = {
                u: total_matches[u] - ((state[u].played) if u in state else 0) - 1
                for u in total_matches
            }
            return dead_flags(pts, rem, team, slots)

        home_f = judge(m.home)
        away_f = judge(m.away)
        pair = "both_dead" if home_f["dead"] and away_f["dead"] else (
            "dead_vs_alive" if home_f["dead"] or away_f["dead"] else "both_alive")
        per_gap_tr[gap_tr]["n"] += 1
        per_gap_tr[gap_tr][pair] += 1
        for key in ("secured_title", "relegated", "secured_europe"):
            per_gap_tr[gap_tr][f"flag_{key}"] += int(home_f[key]) + int(away_f[key])
        if gap_tr <= 2:
            detail.append({
                "sid": m.sid, "league": m.league, "season": m.season,
                "home": m.home, "away": m.away,
                "home_dead": home_f["dead"], "away_dead": away_f["dead"],
                "pair": pair,
            })
    return per_gap_tr, detail


def pair_face(tr, k, key):
    return sum(tr[d][key] for d in range(1, k + 1) if d in tr)


# ---------------- 描述性 gap 读数 ----------------

def load_avgc(con) -> dict[str, tuple[float, float, float]]:
    rows = con.execute(
        """
        SELECT sid, avgc_home, avgc_draw, avgc_away FROM match_features
        WHERE avgc_home > 1.0 AND avgc_draw > 1.0 AND avgc_away > 1.0
        """
    ).fetchall()
    return {str(r[0]): (float(r[1]), float(r[2]), float(r[3])) for r in rows}


def mean_se(v: list[float]) -> dict:
    a = np.array(v)
    if len(a) < 2:
        return {"n": len(a), "mean": float(a.mean()) if len(a) else None,
                "se": None, "mde80": None}
    se = float(a.std(ddof=1) / np.sqrt(len(a)))
    return {"n": len(a), "mean": float(a.mean()), "se": se, "mde80": MDE80_K * se}


def main() -> int:
    lines: list[str] = []

    def say(s: str = "") -> None:
        print(s, flush=True)
        lines.append(s)

    say("=== E-48 H13 甲案收档跑数 · %s ===" % dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    say("主库直读（长写事务已清）：%s；corpus/bronze 只读" % MAIN_DB)
    account: dict = {"stage": "h13-甲案收档"}

    # ---- ① stats 锚核对（装配警报面）----
    conn = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    stats = json.loads(conn.execute(
        "SELECT stats FROM face_derive_state WHERE face='prematch_standings'").fetchone()[0])
    rebuilt_at = conn.execute(
        "SELECT rebuilt_at FROM face_derive_state WHERE face='prematch_standings'").fetchone()[0]
    table_rows = conn.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0]
    anchors = {
        "rows": (table_rows, PIN_ROWS), "stats_rows": (stats["rows"], PIN_ROWS),
        "cells": (stats["cells"], PIN_CELLS),
        "admitted": (stats["cells_admitted"], PIN_ADMITTED),
        "quarantine": (stats["quarantined"], PIN_QUARANTINE),
        "cv_global": (round(stats["cv_agreement_global"], 10), round(PIN_CV, 10)),
        "rebuilt_at": (rebuilt_at, "2026-11-13T19:07:03+00:00"),
    }
    ok = all(a == b for a, b in anchors.values())
    say("[锚核对] " + ("全对齐 ✓" if ok else "!!! 不一致——装配警报 !!!"))
    for k, (a, b) in anchors.items():
        say(f"  {k}: {a}" + ("" if a == b else f"  ≠ 钉值 {b}"))
    account["anchors"] = {k: {"got": a, "pin": b} for k, (a, b) in anchors.items()}

    # 碎裂度快照（40 格全表）
    cells_cluster = stats["cells_cluster"]
    say("[碎裂度快照] 40 格 cells_cluster 全表落 JSON（冻结件要求）")
    for c in cells_cluster:
        say(f"  {c['league']:<4}{c['season']}  场={c['matches']:>3} 簇={c['cluster_count']:>2} "
            f"overshoot(存储)=+{c['cluster_overshoot']}")
    comp = [c for c in cells_cluster if c["season"] != ROLLING_SEASON]
    frag_store = sum(1 for c in cells_cluster if c["cluster_overshoot"] > 0)
    frag_comp_store = sum(1 for c in comp if c["cluster_overshoot"] > 0)
    say(f"  概要句核对（§1.4「40 格中 33 格碎裂、完整季簇数 +2~+7」）：")
    say(f"    vs期望（存储口径）碎裂 {frag_store}/40（完整季 {frag_comp_store}/30，范围 "
        f"+{min(c['cluster_overshoot'] for c in comp)}..+{max(c['cluster_overshoot'] for c in comp)}）")
    say("    ——概要句两种自然定义下均不可精确复现；硬锚全对齐=无装配漂移证据，")
    say("      按约数表述如实注记待人裁（不虚报警报、不静默放过）")
    account["fragmentation"] = cells_cluster
    account["fragmentation_note"] = (
        "prereg §1.4 review 概要句（33 格碎裂/+2~+7）与存储 stats 的两种自然汇总均不精确"
        f"相等（vs期望 {frag_store}/40、完整季 +{min(c['cluster_overshoot'] for c in comp)}.."
        f"+{max(c['cluster_overshoot'] for c in comp)}）；行数/格数/准入/quarantine/CV 硬锚"
        "全对齐，判=概要约数+定义歧义，无装配漂移证据，注记待人裁")

    # ---- ② 表内容=同实现重派生对账 ----
    dcon = duckdb.connect(str(CORPUS), read_only=True)
    matches = ps.load_league_matches(dcon)
    store = CorpusStore(Path.home() / "goalx-data")
    snapshots = ps.load_standings_snapshots(store)
    by_cell: dict[tuple[str, str], list] = defaultdict(list)
    for m in matches:
        by_cell[(m.league, m.season)].append(m)
    rederived: dict[tuple[str, str, str], tuple] = {}
    for (lg, se), cell in sorted(by_cell.items()):
        rows, _cv = ps.reconstruct_cell_rows(cell, league=lg, season=se, snapshots=snapshots,
                                             rebuilt_at=rebuilt_at)
        for r in rows:
            rederived[(r["sid"], r["team_name"])] = (
                r["pts_home_pre"], r["pts_away_pre"], r["pts_total_pre"],
                r["played_pre"], r["matchday_index"], r["rank_total_pre"], r["tie_flag"])
    tbl = {}
    for sid, team, ph, pa, pt, pl, md, rk, tie in conn.execute(
        "SELECT sid, team_name, pts_home_pre, pts_away_pre, pts_total_pre, "
        "played_pre, matchday_index, rank_total_pre, tie_flag FROM prematch_standings"
    ).fetchall():
        tbl[(str(sid), str(team))] = (ph, pa, pt, pl, md, rk, tie)
    say(f"[表对账] 重派生行={len(rederived)} 表行={len(tbl)} → "
        f"{'逐行全等 ✓' if rederived == tbl else '!!! 不一致 !!!'}")
    account["table_reconciliation"] = {
        "rederived_rows": len(rederived), "table_rows": len(tbl),
        "identical": rederived == tbl,
        "note": "admitted 39 格全行 7 字段逐位比对（quarantine 格两口径均零行）",
    }
    conn.close()

    # ---- ③ n 重算（B 件逻辑 vs §8 冻结数字）----
    say("[n 重算] B 件计数逻辑（ps=main checkout b7b6daf；2bc6541→b7b6daf 对 "
        "cluster/累计零行为差）vs §8 冻结数字")
    agg = defaultdict(int)
    percell_last2 = {}
    for (league, season) in sorted(by_cell):
        if league not in SLOTS:
            continue
        tr, _det = cell_dead_pairs(by_cell[(league, season)], SLOTS[league])
        if season in COMPLETE_SEASONS:
            n2 = pair_face(tr, 2, "n")
            percell_last2.setdefault(league, {})[season] = n2
            agg["last2_n"] += n2
            agg["last1_pairs"] += pair_face(tr, 1, "dead_vs_alive")
            agg["last2_pairs"] += pair_face(tr, 2, "dead_vs_alive")
            agg["last3_pairs"] += pair_face(tr, 3, "dead_vs_alive")
            agg["last4_pairs"] += pair_face(tr, 4, "dead_vs_alive")
            agg["last2_both_dead"] += pair_face(tr, 2, "both_dead")
            agg["last2_both_alive"] += pair_face(tr, 2, "both_alive")
            agg["flags_title"] += pair_face(tr, 2, "flag_secured_title")
            agg["flags_rel"] += pair_face(tr, 2, "flag_relegated")
            agg["flags_eu"] += pair_face(tr, 2, "flag_secured_europe")
        elif season == ROLLING_SEASON:
            agg["roll_n"] += pair_face(tr, 2, "n")
            agg["roll_da"] += pair_face(tr, 2, "dead_vs_alive")
    checks = [
        ("末两轮总场数", agg["last2_n"], PIN_LAST2_N),
        ("末两轮一死一活（主判读面）", agg["last2_pairs"], PIN_DEAD_ALIVE),
        ("末轮一死一活", agg["last1_pairs"], PIN_LAST1),
        ("末三轮一死一活", agg["last3_pairs"], PIN_LAST3),
        ("末四轮一死一活", agg["last4_pairs"], PIN_LAST4),
        ("末两轮双死", agg["last2_both_dead"], PIN_BOTH_DEAD),
        ("末两轮双活", agg["last2_both_alive"], PIN_BOTH_ALIVE),
        ("flag 提前夺冠/提前降级/欧战席位已定", (agg["flags_title"], agg["flags_rel"], agg["flags_eu"]), PIN_FLAGS),
        ("滚动 2026-27 末两轮 场/一死一活", (agg["roll_n"], agg["roll_da"]), (PIN_ROLL_N, PIN_ROLL_DA)),
        ("三季+滚动一死一活", agg["last2_pairs"] + agg["roll_da"], PIN_ROLL_TOTAL_DA),
    ]
    all_match = True
    for name, got, pin in checks:
        m = got == pin
        all_match &= m
        say(f"  {name}: {got} {'= ✓' if m else '≠ 冻结值 ' + str(pin) + ' !!!'}")
    pc_ok = True
    for lg, seasons in PIN_PERCELL_LAST2.items():
        for se, pin in zip(COMPLETE_SEASONS, seasons, strict=True):
            got = percell_last2.get(lg, {}).get(se)
            m = got == pin
            pc_ok &= m
            if not m:
                say(f"  逐格 {lg} {se}: {got} ≠ 冻结 {pin} !!!")
    say(f"  逐格末两轮场数表（§8 十联赛×三季）：{'全等 ✓' if pc_ok else '!!! 不一致'}")
    # E±1
    epm = epp = None
    for delta, key in ((-1, "epm"), (1, "epp")):
        total = 0
        for (league, season) in sorted(by_cell):
            if season in COMPLETE_SEASONS and league in SLOTS:
                tr, _ = cell_dead_pairs(by_cell[(league, season)],
                                        (SLOTS[league][0] + delta, SLOTS[league][1], SLOTS[league][2]))
                total += pair_face(tr, 2, "dead_vs_alive")
        if key == "epm":
            epm = total
        else:
            epp = total
    say(f"  E±1 敏感性：E−1={epm} / 基准={agg['last2_pairs']} / E+1={epp}"
        f"（冻结 74/67/83）{'✓' if (epm, agg['last2_pairs'], epp) == (PIN_EPM1, PIN_E0, PIN_EPP1) else '!!!'}")
    account["recount"] = {"checks": {n: {"got": g, "pin": p} for n, g, p in checks},
                          "all_match": bool(all_match and pc_ok
                                            and (epm, agg['last2_pairs'], epp) == (PIN_EPM1, PIN_E0, PIN_EPP1))}

    # ---- ④ 描述性读数（甲案面 n=67）----
    face = []
    for (league, season) in sorted(by_cell):
        if league not in SLOTS or season not in COMPLETE_SEASONS:
            continue
        _tr, detail = cell_dead_pairs(by_cell[(league, season)], SLOTS[league])
        for r in detail:
            if r["pair"] == "dead_vs_alive":
                r = dict(r)
                r["dead_side"] = "home" if r["home_dead"] else "away"
                face.append(r)
    say(f"[甲案面] 三完整季末两轮一死一活 n={len(face)}"
        f"（{'= ✓ 67' if len(face) == PIN_DEAD_ALIVE else '!!! ≠ 67'}）")
    by_lg = defaultdict(int)
    by_win: dict[str, list] = defaultdict(list)
    for r in face:
        by_lg[r["league"]] += 1
        by_win["验证(2023-24)" if r["season"] == "2023-24" else "确认(2024-25+2025-26)"].append(r)
    say("  逐联赛：" + json.dumps(dict(by_lg), ensure_ascii=False))

    # 锚装配：JC had SP（bronze 末笔）+ avgc（corpus）→ sid
    fixtures = d13.load_fixtures_d(CORPUS, H13_LEAGUES)
    d13.JC_MAP_EXT = {**d13.JC_MAP_EXT, **bf.JC_LEAGUE_MAP}  # 补英超/英冠映射（驱动侧）
    anchors, _extras = d13.load_jc_bronze_d(d13.BRONZE)
    anchors_by_sid, _rounds = bf.pair_jc_anchors(fixtures, anchors)
    avgc = load_avgc(dcon)
    dcon.close()

    sids_face = {r["sid"] for r in face}
    jc_ok = sum(1 for s in sids_face if s in anchors_by_sid)
    avgc_ok = sum(1 for s in sids_face if s in avgc)
    both = sum(1 for s in sids_face if s in anchors_by_sid and s in avgc)
    sc0 = [r for r in face if r["league"] == "苏超"]
    sc0_jc = sum(1 for r in sc0 if r["sid"] in anchors_by_sid)
    say(f"[锚供给] 67 面内：JC SP 末笔在场 {jc_ok}/67；avgc 在场 {avgc_ok}/67；双锚齐备 {both}/67")
    say(f"  苏超断供注记（SC0 先例）：一死一活苏超面 n={len(sc0)}（§9 原文 2/35），"
        f"其中 JC 锚在场 {sc0_jc}（JC 苏超 2022/23 起零报价背景）")

    gaps: dict[str, list[float]] = defaultdict(list)
    focus: list[float] = []
    focus_rows = []
    for r in face:
        a = anchors_by_sid.get(r["sid"])
        g = avgc.get(r["sid"])
        if a is None or g is None:
            continue
        pj = devig_simple(*a.odds)
        pa = devig_simple(*g)
        dk = 0 if r["dead_side"] == "home" else 2
        ak = 2 if r["dead_side"] == "home" else 0
        win = "验证(2023-24)" if r["season"] == "2023-24" else "确认(2024-25+2025-26)"
        for lbl, k in (("dead_win", dk), ("draw", 1), ("alive_win", ak)):
            gaps[f"{lbl}|{win}"].append((pj[k] - pa[k]) * 100)
            gaps[f"{lbl}|pooled"].append((pj[k] - pa[k]) * 100)
        o_dead = a.odds[dk]
        if 4.0 <= o_dead <= 8.0:
            focus.append((pj[dk] - pa[dk]) * 100)
            focus_rows.append({"sid": r["sid"], "league": r["league"], "season": r["season"],
                               "o_dead": o_dead, "gap_pp": (pj[dk] - pa[dk]) * 100})
    say("[描述性 gap 读数] π_JC−π_avgc（pp，正=JC 高估该向；简单归一双侧）")
    reading: dict = {}
    for key in sorted(gaps):
        st = mean_se(gaps[key])
        reading[key] = st
        say(f"  {key}: n={st['n']} mean={st['mean']:+.3f}pp"
            + (f" SE={st['se']:.3f} MDE80={st['mde80']:.3f}pp" if st["se"] else "（n<2 无 SE）"))
    fstat = mean_se(focus)
    reading["focus_o4_8_dead_win"] = fstat
    say(f"  聚焦格（无欲方 JC 胜赔 o∈[4,8]）：n={fstat['n']} mean={fstat['mean']:+.3f}pp"
        + (f" SE={fstat['se']:.3f} MDE80={fstat['mde80']:.3f}pp" if fstat["se"] else ""))
    say("  冻结注记原文（§1.4）：o≥4–8 处 δ≈1–3pp 可能过门；@o=2.0 需 ~6.7pp 不过、如实写")
    account["descriptive"] = {
        "face_n": len(face), "per_league": dict(by_lg), "anchor_supply": {
            "jc": jc_ok, "avgc": avgc_ok, "both": both,
            "sc0_note": f"一死一活苏超面 n={len(sc0)}，JC 在场 {sc0_jc}（2022/23 起断供背景）"},
        "readings": reading, "focus_rows": focus_rows,
        "epm1_sensitivity": {"E-1": epm, "base": agg["last2_pairs"], "E+1": epp},
        "appendix_descriptive_only": {
            "末三轮一死一活": agg["last3_pairs"], "末四轮一死一活": agg["last4_pairs"],
            "末两轮双死(无欲对峙)": agg["last2_both_dead"],
            "note": "附录描述对照，不进判读（prereg §1.4 甲案钉死）"},
    }
    account["verdict"] = ("无法识别（功效不足，n=67，MDE₈₀ 随报）——预注册判决词原文"
                          "（prereg §1.4 甲案：描述性交付，不进三窗判读机械、不入 BH 族）")

    JSON_OUT.write_text(json.dumps(account, ensure_ascii=False, indent=2, default=str),
                        encoding="utf-8")
    RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say(f"\n机器账 → {JSON_OUT}")
    say(f"raw output → {RAW_OUT}")
    return 0 if ok and all_match and pc_ok and account["table_reconciliation"]["identical"] else 2


if __name__ == "__main__":
    sys.exit(main())
