"""
彩池搏冷策略（票 pool-v2/02、03；review-20260928 票 02 自 api/pool.py 下沉）。

归属（ADR-0008）：选注决策逻辑归 betting 域；纯函数、无表、无 SQL——
期次/份额取数与读模型装配（概率源策略）在 data/pool.py（含视图模型
PoolMatchView/PoolSelectionView，票 08 与装配同住所），api/pool.py 只留
路由与 HTTP 形状；本模块消费视图做纯决策。

口径（与期次详情页一致，单一正典在数据域）：
- 冷门阈值 COLD_SHARE_MAX、返奖率 POOL_RETURN_RATE 均自 data.pool 直引；
- 估计派彩赔率 = POOL_RETURN_RATE ÷ 各场份额连乘（单次抽水近似，
  未建模分彩与 price impact）；EV = 概率 × 赔率 − 1；
- 冷替换候选（票 06，E-22 修正）：按「对基础票单处替换后的整票 EV 增益 > 0」
  过滤，增益>0 ⟺ p_to/s_to > p_from/s_from——单腿自身 EV≤0 的弱优势选项可凭
  整票连乘入选；任一基础腿缺概率/份额 → 增益不可证 → 无候选（诚实降级）。
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from goalx_backend.betting import decision
from goalx_backend.betting.store import PICK9_LEGS
from goalx_backend.data import decision_supply, kernel_reads, pool
from goalx_backend.data.pit import utc_time
from goalx_backend.data.pool import (
    COLD_SHARE_MAX,
    POOL_RETURN_RATE,
    PoolMatchView,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import solve_pricing_kernel

STAKE_PER_UNIT = 2.0  # 任9/14场 每注 ¥2
# 任9 固定腿数单源在 store（票 01：组合展开与选场决策同口径）
PICK9_COUNT = PICK9_LEGS

COLD_CALIBER_TEXT = (
    "变体 = 基础票按「单处替换的整票 EV 增益」降序贪心替换 1..N 处"
    "（冷选项 = 份额 <25% 且替换后整票 EV 增益为正——单腿弱负 EV 可凭"
    "连乘转正，与整票 EV 列同口径；份额可为 JC 隐含投影 P0，"
    "冷判定随之带投影不确定性）；"
    "命中概率 = 各场概率连乘；估计派彩赔率 = 返奖率 65% ÷ 各场份额连乘"
    "（单次抽水近似，未建模分彩与 price impact）；EV = 概率 × 赔率 − 1。"
)

TARGET_CALIBER_TEXT = (
    "任9 选场 = 各场最高概率的前 9（log 概率和最大化贪心）；"
    "派彩不足目标时按「单处替换的整票 EV 增益」降序替换抬赔率"
    "（与生成器同口径；增益相对 14 场基础票口径——排序等价，"
    "9 腿票上绝对值按同比例缩放）；"
    "估计派彩 = 返奖率 65% ÷ 份额连乘 × ¥2/注（单次抽水近似）——"
    '实际派彩随最终池变，输出是"若命中估计得 X"，不承诺目标达成；'
    "份额可为 JC 隐含投影 P0（非实测），估计派彩不确定性随之放大。"
)


def market_views(
    conn: sqlite3.Connection, period_id: int, now: str
) -> list[PoolMatchView]:
    """Share identifiable probabilities. Keep pool payouts separate."""
    rows = pool.match_views(conn, period_id, now)
    at = datetime.fromisoformat(now)
    fids = {r.fixture_id for r in rows if r.fixture_id}
    pages = decision_supply.latest(conn, dict.fromkeys(fids, at))
    inputs = kernel_reads.from_pages(pages)
    for row in rows:
        fid = row.fixture_id
        if (
            not fid
            or fid not in inputs
            or {s.code for s in row.selections} != {"h", "d", "a"}
        ):
            continue
        kickoff = next(iter(pages[fid].values())).target.kickoff
        if (
            row.kickoff_utc != kickoff.isoformat()
            and utc_time(row.kickoff_utc) != kickoff
        ):
            continue
        k = solve_pricing_kernel(
            decision.build_market_bundle(
                str(fid), inputs[fid], decision_clock=at, kickoff_utc=kickoff
            )
        )
        if not k or not all(
            k.verdict("had", s.code).identifiable for s in row.selections
        ):
            continue
        identity = "|".join(p.model_dump_json() for _, p in sorted(pages[fid].items()))
        row.probability_version = (
            calibrated.MODEL + ":" + hashlib.sha256(identity.encode()).hexdigest()
        )
        row.probability_identified = True
        for option in row.selections:
            option.prob = k.matrix.had()[option.code]
            option.prob_source = "joint_market"
            option.ev = (
                pool.parimutuel_ev(option.prob, option.share) if option.share else None
            )
    return rows


class ColdSwapView(BaseModel):
    """一处冷门替换。"""

    match_seq: int
    from_code: str
    to_code: str
    ev_gain: float  # 对基础票单处替换后的整票 EV 增益（票 06 口径）


class ColdTicketView(BaseModel):
    """一张票的估值：命中概率 / 估计派彩赔率 / EV。"""

    picks: dict[str, str]  # str(seq) → h/d/a
    swaps: list[ColdSwapView] = []
    hit_prob: float | None = None  # ∏p；任一场缺概率 → None
    est_odds: float | None = None  # POOL_RETURN_RATE ÷ ∏share（单次抽水口径）
    ev: float | None = None  # hit_prob × est_odds − 1


def ticket_view(
    picks: dict[int, str],
    views: list[PoolMatchView],
    swaps: list[ColdSwapView] | None = None,
) -> ColdTicketView:
    """票面 → 估值视图（任一场缺概率/份额或份额 ≤0 时估值 None，picks 照返）。"""
    by_seq = {v.match_seq: v for v in views}
    hit_prob: float | None = 1.0
    est_odds: float | None = None
    share_prod = 1.0
    for seq, code in sorted(picks.items()):
        sel = next((s for s in by_seq[seq].selections if s.code == code), None)
        # share ≤0（实测 0.0 可流入，与 cold_candidates 同护栏）与缺数据同路：
        # 否则 POOL_RETURN_RATE/share_prod 会 ZeroDivision
        if sel is None or sel.prob is None or sel.share is None or sel.share <= 0:
            hit_prob, est_odds = None, None
            break
        hit_prob *= sel.prob
        share_prod *= sel.share
    if hit_prob is not None:
        est_odds = POOL_RETURN_RATE / share_prod
    ev = (
        hit_prob * est_odds - 1
        if (hit_prob is not None and est_odds is not None)
        else None
    )
    return ColdTicketView(
        picks={str(seq): code for seq, code in sorted(picks.items())},
        swaps=swaps or [],
        hit_prob=round(hit_prob, 6) if hit_prob is not None else None,
        est_odds=round(est_odds, 2) if est_odds is not None else None,
        ev=round(ev, 4) if ev is not None else None,
    )


def default_base_picks(views: list[PoolMatchView]) -> dict[int, str]:
    """基础票缺省：各场最高概率向（无概率的场跳过）。"""
    picks: dict[int, str] = {}
    for view in views:
        prob_sel = max(
            (s for s in view.selections if s.prob is not None),
            key=lambda s: s.prob or 0,
            default=None,
        )
        if prob_sel is not None:
            picks[view.match_seq] = prob_sel.code
    return picks


def default_pick9_base_picks(views: list[PoolMatchView]) -> dict[int, str]:
    """任9 基础票缺省：按各场最高概率降序取前 9 场（与 target_plan 同口径）。"""
    base = default_base_picks(views)
    if len(base) < PICK9_COUNT:
        return {}
    top9 = sorted(
        base,
        key=lambda seq: (
            -max(s.prob or 0 for v in views if v.match_seq == seq for s in v.selections)
        ),
    )[:PICK9_COUNT]
    return {seq: base[seq] for seq in top9}


def cold_candidates(
    views: list[PoolMatchView], base_picks: dict[int, str]
) -> list[tuple[float, int, str, str]]:
    """
    冷替换候选（gain, seq, from, to），整票 EV 增益降序；与 ticket_view 整票口径一致。

    候选 gain = 对基础票做该单处替换后的整票 EV 增益
    = POOL_RETURN_RATE × ∏p/∏s × (r_to/r_from − 1)，r = p/s（其余腿不动）；
    增益 > 0 ⟺ r_to > r_from——单腿自身 EV≤0 的弱优势选项可凭整票
    连乘入选（票 06，E-22 修正：旧「候选自身单腿 EV>0 且高于被替换向」口径下
    乘积票型候选恒为空集）。任一基础腿缺概率/份额 → 整票增益不可证 → 无候选
    （诚实降级，不退回单腿口径排序）。
    """
    by_seq = {v.match_seq: v for v in views}
    base_legs: dict[int, tuple[float, float]] = {}
    for seq, from_code in base_picks.items():
        sel = next((s for s in by_seq[seq].selections if s.code == from_code), None)
        if sel is None or sel.prob is None or sel.share is None or sel.share <= 0:
            return []
        base_legs[seq] = (sel.prob, sel.share)
    prob_prod = math.prod(prob for prob, _ in base_legs.values())
    share_prod = math.prod(share for _, share in base_legs.values())
    candidates: list[tuple[float, int, str, str]] = []
    for seq, from_code in base_picks.items():
        from_prob, from_share = base_legs[seq]
        from_ratio = from_prob / from_share
        for sel in by_seq[seq].selections:
            if (
                sel.code == from_code
                or sel.share is None
                or sel.share <= 0
                or sel.share >= COLD_SHARE_MAX
                or sel.prob is None
            ):
                continue
            ratio_gain = sel.prob / sel.share - from_ratio
            if ratio_gain <= 0:
                continue
            gain = POOL_RETURN_RATE * prob_prod / share_prod * ratio_gain / from_ratio
            candidates.append((round(gain, 6), seq, from_code, sel.code))
    candidates.sort(reverse=True)
    return candidates


def cold_variants(
    views: list[PoolMatchView],
    base_picks: dict[int, str],
    coldness: int,
) -> tuple[ColdTicketView, list[ColdTicketView]]:
    """贪心：全局按整票 EV 增益降序候选，各场至多一处替换，输出冷度 1..N 变体。"""
    base = ticket_view(base_picks, views)
    candidates = cold_candidates(views, base_picks)
    variants: list[ColdTicketView] = []
    taken: dict[int, tuple[str, str, float]] = {}
    for ev_gain, seq, from_code, to_code in candidates:
        if len(taken) >= coldness:
            break
        if seq in taken:
            continue
        taken[seq] = (from_code, to_code, ev_gain)
        picks = dict(base_picks)
        swaps: list[ColdSwapView] = []
        for swap_seq, (swap_from, swap_to, swap_gain) in taken.items():
            picks[swap_seq] = swap_to
            swaps.append(
                ColdSwapView(
                    match_seq=swap_seq,
                    from_code=swap_from,
                    to_code=swap_to,
                    ev_gain=round(swap_gain, 4),
                )
            )
        variants.append(ticket_view(picks, views, swaps))
    return base, variants


def target_plan(
    views: list[PoolMatchView],
    *,
    target_amount: float,
    risk: Literal["steady", "balanced", "bold"],
) -> tuple[ColdTicketView, float | None, int, bool, str]:
    """
    目标金额反推（任9 贪心 + 冷替换抬派彩）：返回票面/每注派彩/注数/达标/说明。

    Raises:
            ValueError: 期次可用概率场次数不足任9。

    """
    base_picks = default_base_picks(views)
    if len(base_picks) < PICK9_COUNT:
        raise ValueError("期次可用概率场次数不足任9")

    if risk == "steady":
        picks, swaps = dict(base_picks), []
        note = "稳档：14 场全稳票，不做冷替换（派彩不足目标时如实告知）。"
    else:
        # 任9：按各场最高概率排序取前 9（log 概率和最大化的贪心近似）
        top9 = sorted(
            base_picks,
            key=lambda seq: (
                -max(
                    s.prob or 0
                    for v in views
                    if v.match_seq == seq
                    for s in v.selections
                )
            ),
        )[:PICK9_COUNT]
        picks = {seq: base_picks[seq] for seq in top9}
        max_swaps = 1 if risk == "balanced" else 3
        swaps: list[ColdSwapView] = []
        candidates = cold_candidates(views, base_picks)
        for ev_gain, seq, from_code, to_code in candidates:
            if len(swaps) >= max_swaps or seq not in picks:
                if len(swaps) >= max_swaps:
                    break
                continue
            picks[seq] = to_code
            swaps.append(
                ColdSwapView(
                    match_seq=seq,
                    from_code=from_code,
                    to_code=to_code,
                    ev_gain=round(ev_gain, 4),
                )
            )
        note = (
            f"{'中' if risk == 'balanced' else '搏'}档：任9 贪心选场"
            + (f" + {len(swaps)} 处冷替换抬派彩" if swaps else "（无整票增益冷门可换）")
            + "。"
        )

    ticket = ticket_view(picks, views, swaps)
    per_unit = ticket.est_odds * STAKE_PER_UNIT if ticket.est_odds is not None else None
    units = math.ceil(target_amount / per_unit) if per_unit else 0
    reached = per_unit is not None and per_unit >= target_amount
    if per_unit is None:
        note += "所选场次有缺份额/概率数据，估计派彩不可得——注数建议为 0（诚实降级）。"
    elif not reached:
        note += (
            f"单注估计派彩 ¥{per_unit:,.0f} 未达目标——"
            f"注数补金额（{units} 注），赔率本身不够。"
        )
    return ticket, per_unit, units, reached, note
