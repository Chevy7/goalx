#!/usr/bin/env python3
# 票 12 / E-48 H13 · n 计数（预注册前先跑，票 29 设计稿条 6）
#
# 只读研究脚本（票 29 先例：零写任何库）：
# - corpus duckdb 快照隔离：cp 到 /tmp 后 read_only 打开（J3 先例；视图引用的
#   parquet 只读访问，无写路径）；绝不写主库/语料树。
# - 重建逻辑 import 生产模块 A 件（worktree edge-deep-d-halfopen 2bc6541，
#   data/prematch_standings.py）——同一实现，计数与派生面零漂移。
#
# 计数三问（票面）：
# ① 9 联赛×三完整季（2023-24/2024-25/2025-26）+滚动 2026-27：每季末轮/末两轮
#    场数（matchday_index=kickoff 聚类，96h+队重复断轮，A 件口径）。
# ② dead-rubber 命中子集：无欲判定=三目标（冠军/欧战席位/保级）数学上全部
#    已定（设计稿三 flag=正向情形：提前夺冠/提前降级/欧战席位已定；本计数
#    同时含补集情形——数学上不可夺冠/不可达欧战，同为已无欲）；输出
#    「战意差（一死一活）配对面 n」与无欲对峙（双死）n、正向三 flag 命中数。
# ③ 对照 n≥200 门初判：三完整季末两轮一死一活配对面 n（主判读计数），
#    附末三轮放宽与 ±1 席位敏感性。
#
# 席位配置（2023-24..2025-26 常态近似，杯赛让席/附加赛浮动如实注记；边界
# 队受 ±1 影响，敏感性表同跑）：(欧战位 E, 直接降级 R, 安全线 S)——
# 英冠的「欧战位」=升级附加赛线（top6）。

from __future__ import annotations

import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import duckdb

WORKTREE_SRC = "/Users/chevy/Desktop/code/goalx-wt-d/apps/backend/src"
sys.path.insert(0, WORKTREE_SRC)

from goalx_backend.data import prematch_standings as ps  # noqa: E402

DUCK = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
COMPLETE_SEASONS = ("2023-24", "2024-25", "2025-26")
ROLLING_SEASON = "2026-27"

# (E 欧战/升级线, R 直接降级, S 安全线=R+附加赛占位)
SLOTS: dict[str, tuple[int, int, int]] = {
    "英超": (7, 3, 3),
    "西甲": (7, 3, 3),
    "德甲": (6, 2, 3),
    "意甲": (7, 3, 3),
    "法甲": (5, 2, 3),
    "英冠": (6, 3, 3),
    "苏超": (3, 1, 1),
    "土超": (4, 3, 3),
    "荷甲": (4, 2, 3),
    "葡超": (4, 2, 3),
}


def dead_flags(
    pts: dict[str, int],
    rem: dict[str, int],
    team: str,
    slots: tuple[int, int, int],
) -> dict[str, bool]:
    """一队三目标数学判定（maxpts=当前分+3×剩余；平分按 tie-break 未知=留活）。"""
    e_slots, r_direct, r_safe = slots
    n = len(pts)
    maxpts = {u: pts[u] + 3 * rem[u] for u in pts}
    others_max = {u: v for u, v in maxpts.items() if u != team}
    best_rival = max(others_max.values())
    # 冠军：已锁定 / 已不可达
    secured_title = pts[team] > best_rival
    cannot_win_title = best_rival > maxpts[team]
    # 欧战（E 线，含并列可能 → maxpts 恰处线上仍算活）
    above_max = sum(1 for v in others_max.values() if v > maxpts[team])
    cannot_reach_europe = above_max >= e_slots
    secured_europe = sum(1 for v in others_max.values() if v > pts[team]) < e_slots
    # 保级（直接降级 R；安全线 S=R+附加赛占位——附加赛位=仍活）
    guaranteed_below = sum(1 for u, v in others_max.items() if v < pts[team])
    safe = guaranteed_below >= r_safe
    guaranteed_above = sum(1 for u in others_max if pts[u] > maxpts[team])
    # T 必居倒数 R 内 ⇔ 至少 n−R 个队保证压过 T（含他队 n−R 或 n−R−1 个+
    # 平分 tie-break 未知不算保证——严格大于才计）
    relegated = guaranteed_above >= n - r_direct
    dead = (secured_title or cannot_win_title) and (
        secured_europe or cannot_reach_europe
    )
    dead = dead and (safe or relegated)
    return {
        "dead": dead,
        "secured_title": secured_title,
        "cannot_win_title": cannot_win_title,
        "secured_europe": secured_europe,
        "cannot_reach_europe": cannot_reach_europe,
        "safe": safe,
        "relegated": relegated,
    }


def cell_dead_pairs(
    matches: list,
    slots: tuple[int, int, int],
) -> tuple[dict[int, dict[str, int]], list[dict[str, object]]]:
    """
    一格逐场死活判定 → (按轮次距末轮的计数, 逐场明细)。

    计数键=距末轮距离（0=末轮，1=倒数第二轮，…）双口径：
    - cluster（kickoff 聚类轮次号，A 件口径）；
    - teamrel（队相对：双方含本场剩余 ≤k 场——补赛碎片免疫，主计数）。
    """
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.sid))
    rounds = ps.cluster_matchdays(ordered)
    states = ps._accumulate_states(ordered)
    total_matches: dict[str, int] = defaultdict(int)
    for m in ordered:
        total_matches[m.home] += 1
        total_matches[m.away] += 1
    last_round = max(rounds)

    def remaining_incl(state: dict, team: str) -> int:
        played = state[team].played if team in state else 0
        return total_matches[team] - played

    per_gap: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    per_gap_tr: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    detail: list[dict[str, object]] = []
    for i, m in enumerate(ordered):
        state = states[i]
        gap = last_round - rounds[i]
        gap_tr = max(
            remaining_incl(state, m.home), remaining_incl(state, m.away)
        )  # 双方剩余的较大值=距各自末轮的深度

        def judge(team: str) -> dict[str, bool]:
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
            "dead_vs_alive" if home_f["dead"] or away_f["dead"] else "both_alive"
        )
        for store, gap_key in ((per_gap, gap), (per_gap_tr, gap_tr)):
            store[gap_key]["n"] += 1
            store[gap_key][pair] += 1
            for key in ("secured_title", "relegated", "secured_europe"):
                store[gap_key][f"flag_{key}"] += int(home_f[key]) + int(away_f[key])
        if gap <= 2 or gap_tr <= 2:
            detail.append(
                {
                    "sid": m.sid,
                    "gap": gap,
                    "gap_teamrel": gap_tr,
                    "home": m.home,
                    "away": m.away,
                    "home_dead": home_f["dead"],
                    "away_dead": away_f["dead"],
                    "home_relegated": home_f["relegated"],
                    "away_relegated": away_f["relegated"],
                    "home_secured_title": home_f["secured_title"],
                    "away_secured_title": away_f["secured_title"],
                    "home_secured_europe": home_f["secured_europe"],
                    "away_secured_europe": away_f["secured_europe"],
                }
            )
    return {"cluster": per_gap, "teamrel": per_gap_tr}, detail


def _pair_face(gaps: dict[int, dict[str, int]], k: int, key: str) -> int:
    """末 k 轮面（teamrel 口径键 1..k；cluster 口径调用方自并 0..k−1）。"""
    return sum(gaps[d][key] for d in range(1, k + 1) if d in gaps)


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="h13-count-"))
    snap = tmp / "corpus.duckdb"
    shutil.copy(DUCK, snap)
    con = duckdb.connect(str(snap), read_only=True)
    matches = ps.load_league_matches(con)
    con.close()

    by_cell: dict[tuple[str, str], list] = defaultdict(list)
    for m in matches:
        by_cell[(m.league, m.season)].append(m)

    print("=" * 96)
    print("H13 n 计数（票 12 B 件；A 件重建逻辑 import，快照隔离只读）")
    print(f"语料={DUCK}（cp 快照后 read_only）；联赛面 settled 场={len(matches)}")
    print("末两轮=队相对口径（双方含本场剩余 ≤2，补赛碎片免疫）；")
    print("无欲判定=三目标（冠军/欧战/保级）数学全部已定（含不可达补集情形）")
    print("=" * 96)

    # ① 末轮/末两轮场数（逐格，队相对口径）+ ② 死活配对
    print()
    print(
        f"{'联赛 季':>16} {'总场':>4} {'末两轮场':>8} {'末轮一死一活':>12} "
        f"{'末两轮一死一活':>14} {'末两轮双死':>10} {'末两轮双活':>10} "
        f"{'夺冠锁':>6} {'已降':>6} {'欧席定':>6}"
    )
    agg = defaultdict(int)
    for (league, season) in sorted(by_cell):
        cell = by_cell[(league, season)]
        slots = SLOTS[league]
        gaps, _detail = cell_dead_pairs(cell, slots)
        tr = gaps["teamrel"]
        last1_pairs = _pair_face(tr, 1, "dead_vs_alive")
        last2_pairs = _pair_face(tr, 2, "dead_vs_alive")
        n2 = _pair_face(tr, 2, "n")
        print(
            f"{(league + ' ' + season):>16} {len(cell):>4} {n2:>8} "
            f"{last1_pairs:>12} {last2_pairs:>14} "
            f"{_pair_face(tr, 2, 'both_dead'):>10} "
            f"{_pair_face(tr, 2, 'both_alive'):>10} "
            f"{_pair_face(tr, 2, 'flag_secured_title'):>6} "
            f"{_pair_face(tr, 2, 'flag_relegated'):>6} "
            f"{_pair_face(tr, 2, 'flag_secured_europe'):>6}"
        )
        if season in COMPLETE_SEASONS:
            agg["last2_n"] += n2
            agg["last1_pairs"] += last1_pairs
            agg["last2_pairs"] += last2_pairs
            agg["last2_both_dead"] += _pair_face(tr, 2, "both_dead")
            agg["last2_both_alive"] += _pair_face(tr, 2, "both_alive")
            agg["last3_pairs"] += _pair_face(tr, 3, "dead_vs_alive")
            agg["last4_pairs"] += _pair_face(tr, 4, "dead_vs_alive")
            agg["last2_flags_title"] += _pair_face(tr, 2, "flag_secured_title")
            agg["last2_flags_rel"] += _pair_face(tr, 2, "flag_relegated")
            agg["last2_flags_eu"] += _pair_face(tr, 2, "flag_secured_europe")

    print()
    print("③ n≥200 门初判（三完整季 2023-24/2024-25/2025-26 合计，队相对口径）")
    print(f"  末两轮总场数                  n={agg['last2_n']}")
    print(f"  末两轮一死一活配对面（主判读）  n={agg['last2_pairs']}   门 200 → "
          f"{'过' if agg['last2_pairs'] >= 200 else '不过'}")
    print(f"  末轮一死一活配对面            n={agg['last1_pairs']}")
    print(f"  末三轮一死一活（放宽）        n={agg['last3_pairs']}")
    print(f"  末四轮一死一活（再放宽）      n={agg['last4_pairs']}")
    print(f"  末两轮双死（无欲对峙面）      n={agg['last2_both_dead']}")
    print(f"  末两轮双活                    n={agg['last2_both_alive']}")
    print(f"  末两轮正向三 flag 队次：提前夺冠 {agg['last2_flags_title']}"
          f" / 提前降级 {agg['last2_flags_rel']} / 欧战席位已定 {agg['last2_flags_eu']}")

    # 敏感性：E ±1（欧战线浮动）
    print()
    print("敏感性（席位配置 E±1，三完整季末两轮一死一活合计）")
    for label, delta in (("E−1", -1), ("基准", 0), ("E+1", 1)):
        total = 0
        for (league, season) in sorted(by_cell):
            if season not in COMPLETE_SEASONS:
                continue
            slots = SLOTS[league]
            gaps, _ = cell_dead_pairs(
                by_cell[(league, season)], (slots[0] + delta, slots[1], slots[2])
            )
            total += _pair_face(gaps["teamrel"], 2, "dead_vs_alive")
        print(f"  {label:>4}: n={total}")

    # 逐格末两轮一死一活配对（prereg 表用）
    print()
    print("逐格末两轮一死一活配对面（联赛×季，队相对口径）")
    for (league, season) in sorted(by_cell):
        gaps, _ = cell_dead_pairs(by_cell[(league, season)], SLOTS[league])
        tr = gaps["teamrel"]
        print(
            f"  {league} {season}: "
            f"{_pair_face(tr, 2, 'dead_vs_alive'):>3}/{_pair_face(tr, 2, 'n')}"
        )


if __name__ == "__main__":
    main()
