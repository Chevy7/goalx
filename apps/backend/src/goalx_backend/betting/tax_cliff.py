"""
税阶悬崖评估与 Baker-McHale 并发组合凯利（Ticket 11 / D-4 / Rule U4）。

纯领域计算：无 SQL、无外部 I/O。与 ``settlement.base_ticket_win_payout`` 和
``betting.tax`` 共用同一套 ¥2 基础票舍入/封顶与 20% 全额偶然所得税单源规则。
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from goalx_backend.betting.tax import (
    INCIDENTAL_TAX_RATE,
    TAX_FREE_THRESHOLD,
    tax_on_prize,
)
from goalx_backend.markets import BASE_TICKET_YUAN, single_ticket_payout_cap
from goalx_backend.modelling.score_matrix import (
    HALF_SPLIT,
    ScoreMatrix,
    matrix_from_lambdas,
)
from goalx_backend.settlement import (
    LegSpec,
    ResultFacts,
    base_ticket_win_payout,
    judge_leg,
)

DEAD_ZONE_UPPER_PRIZE = round(TAX_FREE_THRESHOLD / (1.0 - INCIDENTAL_TAX_RATE), 2)
_EPS = 1e-12
_MAX_EXACT_STATES = 4096
_MAX_COORDINATE_PASSES = 6
_DEFAULT_MC_SAMPLES = 8192
_DEFAULT_MC_SEED = 20261230
_IPF_ITERS = 80
_IPF_TOL = 1e-9
_MIN_HAFU_CELL_PROB = 1e-12
_SCORE_DETERMINED_MARKETS: frozenset[str] = frozenset({"had", "hhad", "ttg", "crs"})
_HAFU_MARKETS: frozenset[str] = frozenset({"hafu", "htft6"})
_SAMPLE_SCORELINES: tuple[ResultFacts, ...] = tuple(
    ResultFacts(home_goals=h, away_goals=a)
    for h, a in sorted(
        {(h, a) for h in range(8) for a in range(8)}
        | {
            (6, 0),
            (6, 3),
            (5, 3),
            (0, 6),
            (3, 6),
            (3, 5),
            (4, 4),
            (5, 5),
            (10, 0),
            (0, 10),
        }
    )
)

TaxZone = Literal["tax_free", "dead_zone", "above_cliff"]
PortfolioKellyMethod = Literal[
    "exact_joint",
    "exact_top10_plus_individual",
    "exact_state_tree",
    "stratified_mc",
]


@dataclass(frozen=True)
class TaxLegRef:
    """Leg identity for same-fixture mutual-exclusion checks."""

    fixture_id: int
    market_code: str
    selection_code: str
    goal_line: float | None = None


@dataclass(frozen=True)
class OpenLiveTaxBet:
    """Open live fixed-odds bet contributing to its Jingcai tax-group exposure."""

    bet_id: int
    tax_group: str
    stake: float
    gross_prize: float
    legs: tuple[TaxLegRef, ...]


def _floor_even_yuan(value: float) -> float:
    """向下取整到 ¥2 偶数整数元（不足 ¥2 返回 0.0）。"""
    if not math.isfinite(value) or value < BASE_TICKET_YUAN:
        return 0.0
    return float((math.floor(value + _EPS) // BASE_TICKET_YUAN) * BASE_TICKET_YUAN)


def _ceil_two_decimals(value: float) -> float:
    """向上取整到两位小数（确保红线赔率下保守 EV >= 0）。"""
    return math.ceil(value * 100.0 - _EPS) / 100.0


def _validate_leg_odds(leg_odds: list[float]) -> list[float]:
    if not leg_odds:
        raise ValueError("leg_odds 不能为空")
    for odds in leg_odds:
        if not math.isfinite(odds) or odds <= 1.0:
            raise ValueError(f"单腿赔率须 > 1.0，收到 {odds}")
    return leg_odds


def _safe_tax_free_stake_cap(
    *,
    joint_odds: float,
    base_ticket_prize: float,
    same_group_existing_prize: float,
) -> float:
    """免税硬帽：同时防范裸乘积与 ¥2 基础票舍入上浮（如 1.998 -> 基础票 ¥4.00）。"""
    remaining = max(0.0, TAX_FREE_THRESHOLD - max(0.0, same_group_existing_prize))
    effective_unit_odds = max(joint_odds, base_ticket_prize / float(BASE_TICKET_YUAN))
    if effective_unit_odds <= 0.0 or remaining <= 0.0:
        return 0.0
    cap = _floor_even_yuan(remaining / effective_unit_odds)
    # Double-check with exact integer ¥2 base-ticket payout to prevent rounding leak.
    while cap >= BASE_TICKET_YUAN:
        prize_at_cap = (cap / float(BASE_TICKET_YUAN)) * base_ticket_prize
        if prize_at_cap + same_group_existing_prize <= TAX_FREE_THRESHOLD + _EPS:
            break
        cap -= float(BASE_TICKET_YUAN)
    return max(0.0, cap)


def walk_away_odds_floor(
    conservative_prob: float | None,
    zone: TaxZone = "tax_free",
) -> float | None:
    """最低可买赔率红线（向上取整到 2 位小数，含 ``_EPS`` 浮点容差）。"""
    if (
        conservative_prob is None
        or not math.isfinite(conservative_prob)
        or conservative_prob <= 0.0
    ):
        return None
    if zone == "tax_free":
        raw_floor = 1.0 / conservative_prob
    else:
        raw_floor = 1.0 / (conservative_prob * (1.0 - INCIDENTAL_TAX_RATE))
    return _ceil_two_decimals(raw_floor)


def _compute_walk_away_floor(
    conservative_prob: float | None,
    zone: TaxZone,
) -> float | None:
    """最低可买赔率红线（向上取整到 2 位小数）。"""
    return walk_away_odds_floor(conservative_prob, zone)


def _cliff_warning_message(
    *,
    zone: TaxZone,
    incremental_tax: float,
    net_payout_after_tax: float,
    after_tax_ev: float | None,
    tax_free_stake_cap: float,
    same_group_existing_prize: float = 0.0,
) -> str | None:
    if zone == "dead_zone":
        ev_text = (
            f"，税后净期望 {after_tax_ev * 100:+.1f}%"
            if after_tax_ev is not None
            else ""
        )
        prefix = (
            f"同计税组在途已占 ¥{same_group_existing_prize:,.0f}，本单叠加后"
            if same_group_existing_prize > 0
            else ""
        )
        return (
            f"{prefix}触发 20% 全额偶然所得税（预估扣税 ¥{incremental_tax:,.2f}），"
            f"税后实得降至 ¥{net_payout_after_tax:,.2f}{ev_text}。"
            f"默认拦截 [¥10,000.01, ¥12,500.00] 负效用死区；"
            f"建议吸附免税上限 ¥{tax_free_stake_cap:,.0f}。"
        )
    if zone == "above_cliff":
        return (
            f"已跨过 ¥12,500 税阶恢复线（预估扣税 ¥{incremental_tax:,.2f}，"
            f"税后实得 ¥{net_payout_after_tax:,.2f}）；须显式确认跨阶扣税风险。"
        )
    return None


class TaxCliffRequest(BaseModel):
    """单票（及同计税组同向拆分票）税阶悬崖评估输入。"""

    leg_odds: list[float] = Field(min_length=1, max_length=8)
    stake: float = Field(ge=0.0, le=1e9)
    same_group_existing_prize: float = Field(default=0.0, ge=0.0, le=1e9)
    conservative_prob: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("leg_odds")
    @classmethod
    def _check_odds(cls, value: list[float]) -> list[float]:
        return _validate_leg_odds(value)

    @field_validator("stake")
    @classmethod
    def _check_stake(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("stake 须为有限数")
        if value > 0.0 and (
            value < BASE_TICKET_YUAN
            or not float(value).is_integer()
            or int(value) % BASE_TICKET_YUAN != 0
        ):
            raise ValueError(f"stake 须为 0 或 ¥2 × 倍数的偶数整数元，收到 {value}")
        return float(int(value))


class TaxCliffEvaluation(BaseModel):
    """税阶悬崖评估结果（前端 TaxCliffMeter 与打票卡红线唯一权威源）。"""

    joint_odds: float
    base_ticket_prize: float
    gross_prize: float
    same_group_existing_prize: float
    combined_gross_prize: float
    tax_free_threshold: float
    dead_zone_upper_prize: float
    tax_free_stake_cap: float
    zone: TaxZone
    estimated_tax: float
    combined_net_payout: float
    net_payout_after_tax: float
    pre_tax_ev: float | None
    after_tax_ev: float | None
    blocked_by_default: bool
    allow_cross_cliff_override: bool
    walk_away_odds_floor: float | None
    warning_message: str | None
    cap_notes: list[str] = Field(default_factory=list)


def evaluate_tax_cliff(
    leg_odds: list[float],
    stake: float,
    *,
    same_group_existing_prize: float = 0.0,
    conservative_prob: float | None = None,
) -> TaxCliffEvaluation:
    """评估单票（合并同场同向在途票）相对 ¥10,000 免税线与死区的位置。"""
    _validate_leg_odds(leg_odds)
    if stake > 0.0 and (
        stake < BASE_TICKET_YUAN
        or not float(stake).is_integer()
        or int(stake) % BASE_TICKET_YUAN != 0
    ):
        raise ValueError(f"stake 须为 0 或 ¥2 × 倍数的偶数整数元，收到 {stake}")

    joint_odds = math.prod(leg_odds)
    base_prize_dec, cap_notes = base_ticket_win_payout(leg_odds)
    base_ticket_prize = float(base_prize_dec)
    multiplier = int(stake) // BASE_TICKET_YUAN if stake >= BASE_TICKET_YUAN else 0
    gross_prize = float(base_prize_dec * multiplier)
    existing = round(max(0.0, same_group_existing_prize), 2)
    combined_gross = round(gross_prize + existing, 2)

    tax_free_stake_cap = _safe_tax_free_stake_cap(
        joint_odds=joint_odds,
        base_ticket_prize=base_ticket_prize,
        same_group_existing_prize=existing,
    )

    if combined_gross <= TAX_FREE_THRESHOLD + _EPS:
        zone: TaxZone = "tax_free"
    elif combined_gross <= DEAD_ZONE_UPPER_PRIZE + _EPS:
        zone = "dead_zone"
    else:
        zone = "above_cliff"

    combined_tax, combined_net = tax_on_prize(combined_gross)
    existing_tax, _ = tax_on_prize(existing)
    incremental_tax = round(combined_tax - existing_tax, 2)
    net_payout_after_tax = round(gross_prize - incremental_tax, 2)

    pre_tax_ev: float | None = None
    after_tax_ev: float | None = None
    if conservative_prob is not None:
        if stake > 0.0:
            pre_tax_ev = round(conservative_prob * (gross_prize / stake) - 1.0, 4)
            after_tax_ev = round(
                conservative_prob * (net_payout_after_tax / stake) - 1.0, 4
            )
        else:
            pre_tax_ev = round(conservative_prob * joint_odds - 1.0, 4)
            after_tax_ev = pre_tax_ev

    blocked_by_default = zone == "dead_zone"
    allow_cross_cliff_override = zone == "above_cliff" and (
        after_tax_ev is None or after_tax_ev > 0.0
    )
    walk_away_floor = _compute_walk_away_floor(conservative_prob, zone)
    warning_message = _cliff_warning_message(
        zone=zone,
        incremental_tax=incremental_tax,
        net_payout_after_tax=net_payout_after_tax,
        after_tax_ev=after_tax_ev,
        tax_free_stake_cap=tax_free_stake_cap,
        same_group_existing_prize=existing,
    )

    return TaxCliffEvaluation(
        joint_odds=round(joint_odds, 4),
        base_ticket_prize=base_ticket_prize,
        gross_prize=round(gross_prize, 2),
        same_group_existing_prize=existing,
        combined_gross_prize=combined_gross,
        tax_free_threshold=TAX_FREE_THRESHOLD,
        dead_zone_upper_prize=DEAD_ZONE_UPPER_PRIZE,
        tax_free_stake_cap=tax_free_stake_cap,
        zone=zone,
        estimated_tax=incremental_tax,
        combined_net_payout=round(combined_net, 2),
        net_payout_after_tax=net_payout_after_tax,
        pre_tax_ev=pre_tax_ev,
        after_tax_ev=after_tax_ev,
        blocked_by_default=blocked_by_default,
        allow_cross_cliff_override=allow_cross_cliff_override,
        walk_away_odds_floor=walk_away_floor,
        warning_message=warning_message,
        cap_notes=cap_notes,
    )


class PortfolioTicketInput(BaseModel):
    """并发组合凯利单张候选票（支持可选腿描述以启用互斥赛果状态树）。"""

    ticket_id: str = Field(min_length=1, max_length=120)
    tax_group: str = Field(min_length=1, max_length=64)
    correlation_group: str = Field(min_length=1, max_length=120)
    leg_odds: list[float] = Field(min_length=1, max_length=8)
    p_hat: float = Field(gt=0.0, lt=1.0)
    p_lower: float | None = Field(default=None, ge=0.0, le=1.0)
    sigma_p: float = Field(default=0.0, ge=0.0, le=0.5)
    existing_group_prize: float = Field(default=0.0, ge=0.0, le=1e9)
    legs: tuple[TaxLegRef, ...] = ()
    leg_probs: tuple[float, ...] = ()

    @field_validator("leg_odds")
    @classmethod
    def _check_odds(cls, value: list[float]) -> list[float]:
        return _validate_leg_odds(value)


class PortfolioTicketAllocation(BaseModel):
    """单张候选票的税后并发组合凯利配额结果。"""

    ticket_id: str
    tax_group: str
    correlation_group: str
    joint_odds: float
    p_conservative: float
    effective_ev_lower: float
    baker_mchale_shrink: float
    tax_free_stake_cap: float
    recommended_stake: float
    merged_group_gross_prize: float
    dead_zone_blocked: bool


class PortfolioKellyResponse(BaseModel):
    """并发组合凯利求解响应。"""

    bankroll: float
    total_stake: float
    expected_tax: float
    expected_after_tax_log_growth: float
    method: PortfolioKellyMethod
    mc_std_error: float | None = None
    allocations: list[PortfolioTicketAllocation]


def _leg_hits_score(leg: TaxLegRef, score: ResultFacts) -> bool:
    outcome = judge_leg(
        LegSpec(
            fixture_id=leg.fixture_id,
            market_code=leg.market_code,
            selection_code=leg.selection_code,
            locked_odds=2.0,
            goal_line=leg.goal_line,
        ),
        score,
    )
    return outcome.hit is True


def _official_payout_cap_stake(n_legs: int, base_ticket_prize: float) -> float | None:
    """官方过关单票奖金封顶对应的最大偶数元注额（单关无过关封顶返回 None）。"""
    cap = single_ticket_payout_cap(n_legs)
    if cap is None or base_ticket_prize <= 0.0:
        return None
    return _floor_even_yuan((float(cap) / base_ticket_prize) * float(BASE_TICKET_YUAN))


def _above_cliff_min_even_stake(
    base_ticket_prize: float,
    same_group_existing_prize: float,
) -> float:
    """跨过 (¥10,000, ¥12,500] 死区所需的最小偶数元注额。"""
    remaining = DEAD_ZONE_UPPER_PRIZE - max(0.0, same_group_existing_prize)
    if remaining <= 0.0 or base_ticket_prize <= 0.0:
        return float(BASE_TICKET_YUAN)
    raw_mult = math.floor(remaining / base_ticket_prize + _EPS) + 1
    stake = max(BASE_TICKET_YUAN, raw_mult * BASE_TICKET_YUAN)
    while (
        (stake / BASE_TICKET_YUAN) * base_ticket_prize + same_group_existing_prize
    ) <= (DEAD_ZONE_UPPER_PRIZE + _EPS):
        stake += BASE_TICKET_YUAN
    return float(stake)


def _add_fractional_steps(vals: set[float], lo: float, hi: float) -> None:
    span = hi - lo
    for frac in (0.1, 0.25, 0.4, 0.5, 0.65, 0.8, 0.9, 1.0):
        step = _floor_even_yuan(lo + span * frac)
        if lo <= step <= hi:
            vals.add(step)


def _above_cliff_candidates(pt: _PreparedTicket) -> set[float]:
    if not (pt.ev_after > 0.0 and pt.j_after > 1.0):
        return set()
    lo2 = _floor_even_yuan(pt.band2_lo)
    hi2 = _floor_even_yuan(pt.band2_hi)
    if hi2 < lo2 or lo2 < BASE_TICKET_YUAN:
        return set()
    vals: set[float] = {lo2, hi2}
    if lo2 + BASE_TICKET_YUAN <= hi2:
        vals.add(lo2 + BASE_TICKET_YUAN)
    if hi2 - BASE_TICKET_YUAN >= lo2:
        vals.add(hi2 - BASE_TICKET_YUAN)
    _add_fractional_steps(vals, lo2, hi2)
    for center in (pt.taxed_opt, pt.taxed_full_opt):
        for delta in (-BASE_TICKET_YUAN, 0, BASE_TICKET_YUAN):
            cand = _floor_even_yuan(center + delta)
            if lo2 <= cand <= hi2:
                vals.add(cand)
    return vals


def _two_band_candidate_grid(
    pt: _PreparedTicket,
    *,
    existing_prize: float,
    band1_hi: float,
) -> list[float]:
    """生成免税带 [0, band1_hi] + 跨税阶带 [band2_lo, band2_hi] 双带偶数元网格。"""
    vals: set[float] = {0.0}
    hi1 = _floor_even_yuan(band1_hi)
    if hi1 >= BASE_TICKET_YUAN:
        vals.add(hi1)
        if hi1 - BASE_TICKET_YUAN >= BASE_TICKET_YUAN:
            vals.add(hi1 - BASE_TICKET_YUAN)
        _add_fractional_steps(vals, float(BASE_TICKET_YUAN), hi1)
    vals.update(_above_cliff_candidates(pt))
    if existing_prize > _EPS:
        return sorted(vals)
    return sorted(
        s
        for s in vals
        if s == 0.0
        or not (
            TAX_FREE_THRESHOLD + _EPS
            < (s / float(BASE_TICKET_YUAN)) * pt.base_prize
            <= DEAD_ZONE_UPPER_PRIZE + _EPS
        )
    )


def _ipf_update_bit(
    weights: list[float],
    valid_masks: list[int],
    bit_idx: int,
    target: float,
) -> float:
    bit = 1 << bit_idx
    hit_sum = sum(w for w, m in zip(weights, valid_masks, strict=True) if m & bit)
    miss_sum = sum(
        w for w, m in zip(weights, valid_masks, strict=True) if not (m & bit)
    )
    total = hit_sum + miss_sum
    if total <= 0.0:
        return 0.0
    err = abs(hit_sum / total - target)
    if target <= _EPS:
        for i, m in enumerate(valid_masks):
            if m & bit:
                weights[i] = 0.0
    elif target >= 1.0 - _EPS:
        for i, m in enumerate(valid_masks):
            if not (m & bit):
                weights[i] = 0.0
    elif hit_sum > 0.0 and miss_sum > 0.0:
        scale_hit = target / hit_sum
        scale_miss = (1.0 - target) / miss_sum
        for i, m in enumerate(valid_masks):
            weights[i] *= scale_hit if (m & bit) else scale_miss
    return err


def _ipf_fit_masks(
    valid_masks: list[int],
    target_probs: dict[int, float],
) -> list[tuple[float, int]]:
    """Max-entropy IPF fitting known leg marginals over physically realizable masks."""
    if not valid_masks:
        return [(1.0, 0)]
    weights = [1.0] * len(valid_masks)
    for _ in range(_IPF_ITERS):
        max_err = max(
            (
                _ipf_update_bit(weights, valid_masks, b, t)
                for b, t in target_probs.items()
            ),
            default=0.0,
        )
        if max_err < _IPF_TOL:
            break
    total_w = sum(weights)
    if total_w <= 0.0:
        return [(1.0 / len(valid_masks), m) for m in valid_masks]
    return [
        (w / total_w, m) for w, m in zip(weights, valid_masks, strict=True) if w > _EPS
    ]


def _score_hit_bitmask(legs: list[TaxLegRef], facts: ResultFacts) -> int:
    mask = 0
    for bit_idx, lg in enumerate(legs):
        if _leg_hits_score(lg, facts):
            mask |= 1 << bit_idx
    return mask


def _matrix_hafu_states(
    legs: list[TaxLegRef],
    matrix: ScoreMatrix,
    alpha_ht: float,
) -> dict[int, float]:
    size = len(matrix.grid)
    half = matrix_from_lambdas(
        matrix.lam_home * alpha_ht, matrix.lam_away * alpha_ht, size=size
    )
    second = matrix_from_lambdas(
        matrix.lam_home * (1.0 - alpha_ht),
        matrix.lam_away * (1.0 - alpha_ht),
        size=size,
    )
    probs_by_mask: dict[int, float] = defaultdict(float)
    for h1 in range(size):
        for a1 in range(size):
            ph = half[h1][a1]
            if ph < _MIN_HAFU_CELL_PROB:
                continue
            for h2 in range(size):
                for a2 in range(size):
                    ps = second[h2][a2]
                    if ps < _MIN_HAFU_CELL_PROB:
                        continue
                    facts = ResultFacts(
                        home_goals=h1 + h2,
                        away_goals=a1 + a2,
                        half_home_goals=h1,
                        half_away_goals=a1,
                    )
                    probs_by_mask[_score_hit_bitmask(legs, facts)] += ph * ps
    return probs_by_mask


def _matrix_fixture_states(
    legs: list[TaxLegRef],
    matrix: ScoreMatrix,
    alpha_ht: float,
) -> list[tuple[float, int]]:
    """Coalesce a ScoreMatrix (or H1xH2 grid for hafu) by leg-hit bitmask."""
    if any(lg.market_code in _HAFU_MARKETS for lg in legs):
        probs_by_mask = _matrix_hafu_states(legs, matrix, alpha_ht)
    else:
        probs_by_mask = defaultdict(float)
        size = len(matrix.grid)
        for h in range(size):
            for a in range(size):
                p = matrix.grid[h][a]
                if p > 0.0:
                    facts = ResultFacts(home_goals=h, away_goals=a)
                    probs_by_mask[_score_hit_bitmask(legs, facts)] += p
    total = sum(probs_by_mask.values())
    if total <= 0.0:
        return [(1.0, 0)]
    return [(p / total, m) for m, p in sorted(probs_by_mask.items()) if p > 0.0]


def _independent_leg_states(
    n_legs: int,
    target_probs: dict[int, float],
) -> list[tuple[float, int]]:
    states: dict[int, float] = {0: 1.0}
    for bit_idx in range(n_legs):
        p = min(1.0, max(0.0, target_probs.get(bit_idx, 0.5)))
        bit = 1 << bit_idx
        nxt: dict[int, float] = defaultdict(float)
        for m, pr in states.items():
            if p > 0.0:
                nxt[m | bit] += pr * p
            if p < 1.0:
                nxt[m] += pr * (1.0 - p)
        states = dict(nxt)
    return [(pr, m) for m, pr in sorted(states.items()) if pr > _EPS]


def _mutually_exclusive_states(
    n_legs: int,
    target_probs: dict[int, float],
) -> list[tuple[float, int]]:
    known_sum = sum(target_probs.get(i, 0.0) for i in range(n_legs))
    unknown_idxs = [i for i in range(n_legs) if i not in target_probs]
    out_pairs: list[tuple[float, int]] = []
    if known_sum <= 1.0 + _EPS:
        rem = max(0.0, 1.0 - known_sum)
        out_pairs.extend(
            (target_probs[i], 1 << i)
            for i in range(n_legs)
            if i in target_probs and target_probs[i] > _EPS
        )
        if unknown_idxs and rem > _EPS:
            share = (0.5 * rem) / len(unknown_idxs)
            out_pairs.extend((share, 1 << i) for i in unknown_idxs if share > _EPS)
            out_pairs.append((0.5 * rem, 0))
        elif rem > _EPS:
            out_pairs.append((rem, 0))
    else:
        out_pairs.extend(
            (target_probs.get(i, 0.0) / known_sum, 1 << i)
            for i in range(n_legs)
            if target_probs.get(i, 0.0) > _EPS
        )
    total = sum(p for p, _ in out_pairs)
    return [(p / total, m) for p, m in out_pairs] if total > 0.0 else [(1.0, 0)]


def _synthetic_fixture_states(
    legs: list[TaxLegRef],
    target_probs: dict[int, float],
) -> list[tuple[float, int]]:
    """Build atomic states from realizable scorelines when no ScoreMatrix is given."""
    n_legs = len(legs)
    if n_legs == 1:
        p = min(1.0, max(0.0, target_probs.get(0, 0.5)))
        return [(pr, m) for pr, m in ((p, 1), (1.0 - p, 0)) if pr > _EPS]
    if not all(lg.market_code in _SCORE_DETERMINED_MARKETS for lg in legs):
        return _independent_leg_states(n_legs, target_probs)
    valid_masks = sorted({_score_hit_bitmask(legs, sc) for sc in _SAMPLE_SCORELINES})
    if all(m.bit_count() <= 1 for m in valid_masks):
        return _mutually_exclusive_states(n_legs, target_probs)
    return _ipf_fit_masks(valid_masks, target_probs)


@dataclass(frozen=True)
class _PreparedTicket:
    """Precomputed single-haircut calibration & two-band bounds for one ticket."""

    idx: int
    ticket: PortfolioTicketInput
    base_prize: float
    j_odds: float
    j_after: float
    p_cons: float
    ev_lower: float
    ev_after: float
    shrink: float
    tf_cap: float
    legal_cap: float
    band1_hi: float
    band2_lo: float
    band2_hi: float
    taxed_opt: float
    taxed_full_opt: float


@dataclass(frozen=True)
class _AtomicFactor:
    """Independent factor (fixture or synthetic correlation node) with atomic states."""

    states: tuple[tuple[float, int], ...]  # (prob, hit_bitmask)


@dataclass
class _StateTree:
    """Flattened joint outcome distribution (exact or deterministic stratified MC)."""

    method: PortfolioKellyMethod
    mc_std_error: float | None
    tg_names: list[str]
    probs: list[float]
    # ticket_hit_states[idx] -> list of state indices where ticket idx hits
    ticket_hit_states: dict[int, list[int]]
    # open_gross_by_state[s] -> list of open gross prizes aligned with tg_names
    open_gross_by_state: list[list[float]]
    # baseline_tax_by_state[s] -> list of open taxes aligned with tg_names
    baseline_tax_by_state: list[list[float]]
    # baseline_net_by_state[s] -> sum of open nets across tax groups
    baseline_net_by_state: list[float]
    # ticket_tg_idx[idx] -> integer index into tg_names
    ticket_tg_idx: dict[int, int]
    # factor_probs_sum & exact/sampled marker
    existing_scalar_by_tg: list[float]


def _canonical_leg_key(leg: TaxLegRef) -> tuple[str, str, float | None]:
    return (leg.market_code, leg.selection_code, leg.goal_line)


def _sample_stratified_states(
    factors: list[_AtomicFactor],
    mc_samples: int,
    mc_seed: int,
) -> list[tuple[float, tuple[int, ...]]]:
    """Deterministic fixed-seed stratified Monte Carlo over factor state tuples."""
    n_samples = max(256, mc_samples)
    rng = random.Random(mc_seed)  # noqa: S311 - deterministic MC simulation seed
    order = sorted(
        range(len(factors)), key=lambda i: len(factors[i].states), reverse=True
    )
    first_idx = order[0]
    first_states = factors[first_idx].states

    # Proportional stratified allocation for the largest factor.
    first_draws: list[int] = []
    remainders: list[tuple[float, int]] = []
    for mask_pos, (prob, _mask) in enumerate(first_states):
        exact = prob * n_samples
        count = math.floor(exact)
        first_draws.extend([mask_pos] * count)
        remainders.append((exact - count, mask_pos))
    deficit = n_samples - len(first_draws)
    for _, mask_pos in sorted(remainders, reverse=True)[:deficit]:
        first_draws.append(mask_pos)
    rng.shuffle(first_draws)

    cdfs: list[list[float]] = []
    for f in factors:
        acc = 0.0
        cdf: list[float] = []
        for prob, _ in f.states:
            acc += prob
            cdf.append(acc)
        cdf[-1] = 1.0
        cdfs.append(cdf)

    w = 1.0 / float(n_samples)
    joint_masks: dict[tuple[int, ...], float] = defaultdict(float)
    n_factors = len(factors)
    for s_i in range(n_samples):
        masks = [0] * n_factors
        for f_idx in order:
            if f_idx == first_idx:
                chosen = first_draws[s_i]
            else:
                chosen = bisect.bisect_left(cdfs[f_idx], rng.random())
                if chosen >= len(factors[f_idx].states):
                    chosen = len(factors[f_idx].states) - 1
            masks[f_idx] = factors[f_idx].states[chosen][1]
        joint_masks[tuple(masks)] += w
    return [(prob, m_tuple) for m_tuple, prob in joint_masks.items()]


def _register_ticket_legs(
    *,
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
    register_leg: dict[int, dict[tuple[str, str, float | None], int]],
    fixture_legs: dict[int, list[TaxLegRef]],
    fixture_target_probs: dict[int, dict[int, float]],
) -> tuple[dict[int, dict[int, int]], dict[tuple[str, str], list[int]]]:
    synthetic_groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    ticket_reqs_by_fixture: dict[int, dict[int, int]] = defaultdict(dict)
    for idx in active_ids:
        pt = prepared[idx]
        if not pt.ticket.legs:
            synthetic_groups[(pt.ticket.tax_group, pt.ticket.correlation_group)].append(
                idx
            )
            continue
        has_leg_probs = len(pt.ticket.leg_probs) == len(pt.ticket.legs)
        for pos, lg in enumerate(pt.ticket.legs):
            f_map = register_leg[lg.fixture_id]
            key = _canonical_leg_key(lg)
            if key not in f_map:
                f_map[key] = len(f_map)
                fixture_legs.setdefault(lg.fixture_id, []).append(lg)
            bit_idx = f_map[key]
            prev = ticket_reqs_by_fixture[idx].get(lg.fixture_id, 0)
            ticket_reqs_by_fixture[idx][lg.fixture_id] = prev | (1 << bit_idx)
            if len(pt.ticket.legs) == 1:
                fixture_target_probs[lg.fixture_id].setdefault(bit_idx, pt.p_cons)
            elif has_leg_probs:
                fixture_target_probs[lg.fixture_id].setdefault(
                    bit_idx, min(1.0, max(0.0, pt.ticket.leg_probs[pos]))
                )
    return ticket_reqs_by_fixture, dict(synthetic_groups)


def _collect_factors_and_reqs(
    *,
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
    active_open: list[OpenLiveTaxBet],
    score_matrices: Mapping[int, ScoreMatrix] | None,
    half_splits: Mapping[int, float] | None,
) -> tuple[
    list[_AtomicFactor],
    dict[int, list[tuple[int, int]]],
    list[list[tuple[int, int]]],
    dict[tuple[str, str], list[int]],
]:
    fixture_legs: dict[int, list[TaxLegRef]] = {}
    fixture_leg_map: dict[int, dict[tuple[str, str, float | None], int]] = defaultdict(
        dict
    )
    fixture_target_probs: dict[int, dict[int, float]] = defaultdict(dict)
    ticket_reqs_by_fixture, synthetic_groups = _register_ticket_legs(
        prepared=prepared,
        active_ids=active_ids,
        register_leg=fixture_leg_map,
        fixture_legs=fixture_legs,
        fixture_target_probs=fixture_target_probs,
    )

    open_reqs_by_fixture: dict[int, dict[int, int]] = defaultdict(dict)
    for b_idx, ob in enumerate(active_open):
        for lg in ob.legs:
            f_map = fixture_leg_map[lg.fixture_id]
            key = _canonical_leg_key(lg)
            if key not in f_map:
                f_map[key] = len(f_map)
                fixture_legs.setdefault(lg.fixture_id, []).append(lg)
            bit_idx = f_map[key]
            prev = open_reqs_by_fixture[b_idx].get(lg.fixture_id, 0)
            open_reqs_by_fixture[b_idx][lg.fixture_id] = prev | (1 << bit_idx)

    matrices = score_matrices or {}
    splits = half_splits or {}
    factors: list[_AtomicFactor] = []
    fixture_to_factor: dict[int, int] = {}
    for fid in sorted(fixture_legs):
        legs_f = fixture_legs[fid]
        states_f = (
            _matrix_fixture_states(legs_f, matrices[fid], splits.get(fid, HALF_SPLIT))
            if fid in matrices
            else _synthetic_fixture_states(legs_f, fixture_target_probs[fid])
        )
        fixture_to_factor[fid] = len(factors)
        factors.append(_AtomicFactor(states=tuple(states_f)))

    ticket_reqs: dict[int, list[tuple[int, int]]] = {
        idx: [
            (fixture_to_factor[fid], req_mask)
            for fid, req_mask in ticket_reqs_by_fixture[idx].items()
        ]
        for idx in active_ids
        if prepared[idx].ticket.legs
    }
    for g_key in sorted(synthetic_groups):
        members = synthetic_groups[g_key]
        p_group = min(prepared[m].p_cons for m in members)
        f_idx = len(factors)
        g_states = tuple(
            (pr, m) for pr, m in ((p_group, 1), (1.0 - p_group, 0)) if pr > _EPS
        )
        factors.append(_AtomicFactor(states=g_states or ((1.0, 0),)))
        for m in members:
            ticket_reqs[m] = [(f_idx, 1)]
    open_reqs = [
        [
            (fixture_to_factor[fid], req_mask)
            for fid, req_mask in open_reqs_by_fixture[b_idx].items()
        ]
        for b_idx in range(len(active_open))
    ]
    return factors, ticket_reqs, open_reqs, synthetic_groups


def _expand_joint_states(
    factors: list[_AtomicFactor], mc_samples: int, mc_seed: int
) -> tuple[PortfolioKellyMethod, list[tuple[float, tuple[int, ...]]]]:
    if not factors:
        return "exact_state_tree", [(1.0, ())]
    if math.prod(len(f.states) for f in factors) <= _MAX_EXACT_STATES:
        raw_joint = [
            (math.prod(c[0] for c in combo), tuple(c[1] for c in combo))
            for combo in itertools.product(*(f.states for f in factors))
        ]
        return "exact_state_tree", [item for item in raw_joint if item[0] > 0.0]
    return "stratified_mc", _sample_stratified_states(factors, mc_samples, mc_seed)


def _build_state_tree(
    *,
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
    open_bets: Sequence[OpenLiveTaxBet],
    score_matrices: Mapping[int, ScoreMatrix] | None,
    half_splits: Mapping[int, float] | None,
    mc_samples: int,
    mc_seed: int,
) -> tuple[_StateTree, dict[tuple[str, str], list[int]]]:
    """Build connected-component atomic outcome state-tree for active tickets & bets."""
    active_tgs = sorted({prepared[i].ticket.tax_group for i in active_ids})
    tg_to_idx = {tg: i for i, tg in enumerate(active_tgs)}
    active_open = [
        b
        for b in open_bets
        if b.tax_group in tg_to_idx and b.gross_prize > 0.0 and b.legs
    ]
    factors, ticket_reqs, open_reqs, synthetic_groups = _collect_factors_and_reqs(
        prepared=prepared,
        active_ids=active_ids,
        active_open=active_open,
        score_matrices=score_matrices,
        half_splits=half_splits,
    )
    method, raw_joint = _expand_joint_states(factors, mc_samples, mc_seed)

    existing_scalar = [0.0] * len(active_tgs)
    for idx in active_ids:
        pt = prepared[idx]
        t_i = tg_to_idx[pt.ticket.tax_group]
        existing_scalar[t_i] = max(existing_scalar[t_i], pt.ticket.existing_group_prize)

    probs: list[float] = []
    ticket_hit_states: dict[int, list[int]] = {idx: [] for idx in active_ids}
    open_gross_by_state: list[list[float]] = []
    baseline_tax_by_state: list[list[float]] = []
    baseline_net_by_state: list[float] = []
    for s_idx, (prob, m_tuple) in enumerate(raw_joint):
        probs.append(prob)
        for idx in active_ids:
            if all((m_tuple[fi] & req) == req for fi, req in ticket_reqs[idx]):
                ticket_hit_states[idx].append(s_idx)
        og = list(existing_scalar)
        for b_idx, ob in enumerate(active_open):
            if all((m_tuple[fi] & req) == req for fi, req in open_reqs[b_idx]):
                og[tg_to_idx[ob.tax_group]] += ob.gross_prize
        taxes_nets = [tax_on_prize(g_val) for g_val in og]
        open_gross_by_state.append(og)
        baseline_tax_by_state.append([t for t, _ in taxes_nets])
        baseline_net_by_state.append(sum(n for _, n in taxes_nets))

    tree = _StateTree(
        method=method,
        mc_std_error=None,
        tg_names=active_tgs,
        probs=probs,
        ticket_hit_states=ticket_hit_states,
        open_gross_by_state=open_gross_by_state,
        baseline_tax_by_state=baseline_tax_by_state,
        baseline_net_by_state=baseline_net_by_state,
        ticket_tg_idx={
            idx: tg_to_idx[prepared[idx].ticket.tax_group] for idx in active_ids
        },
        existing_scalar_by_tg=existing_scalar,
    )
    return tree, synthetic_groups


def _evaluate_tree_metrics(
    *,
    tree: _StateTree,
    bankroll: float,
    stakes_by_idx: dict[int, float],
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
) -> tuple[float, float, float | None]:
    """Compute (expected_tax, expected_after_tax_log_growth, mc_std_error)."""
    n_states = len(tree.probs)
    n_tg = len(tree.tg_names)
    total_stake = sum(stakes_by_idx.values())
    base_wealth = bankroll - total_stake
    if base_wealth <= 0.0:
        return float("inf"), float("-inf"), None

    gross_matrix = [list(row) for row in tree.open_gross_by_state]
    for idx in active_ids:
        stake = stakes_by_idx.get(idx, 0.0)
        if stake <= 0.0:
            continue
        prize = (stake / float(BASE_TICKET_YUAN)) * prepared[idx].base_prize
        tg_i = tree.ticket_tg_idx[idx]
        for s_idx in tree.ticket_hit_states[idx]:
            gross_matrix[s_idx][tg_i] += prize

    exp_tax = 0.0
    exp_tax_sq = 0.0
    exp_growth = 0.0
    for s_idx in range(n_states):
        prob = tree.probs[s_idx]
        og = gross_matrix[s_idx]
        bt = tree.baseline_tax_by_state[s_idx]
        state_tax = 0.0
        state_net = 0.0
        for tg_i in range(n_tg):
            t_amt, n_amt = tax_on_prize(og[tg_i])
            ex_t = bt[tg_i]
            ex_n = tree.open_gross_by_state[s_idx][tg_i] - ex_t
            state_tax += max(0.0, t_amt - ex_t)
            state_net += n_amt - ex_n
        final_w = base_wealth + state_net
        if final_w <= 0.0:
            return float("inf"), float("-inf"), None
        exp_tax += prob * state_tax
        exp_tax_sq += prob * state_tax * state_tax
        exp_growth += prob * math.log(final_w / bankroll)

    mc_err: float | None = None
    if tree.method == "stratified_mc":
        var = max(0.0, exp_tax_sq - exp_tax * exp_tax)
        mc_err = round(math.sqrt(var / float(max(1, n_states))), 4)
    return exp_tax, exp_growth, mc_err


def _other_state_baselines(
    *,
    idx: int,
    tree: _StateTree,
    stakes_by_idx: dict[int, float],
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
) -> tuple[float, list[float], list[float], list[float]]:
    n_states = len(tree.probs)
    n_tg = len(tree.tg_names)
    tg_i = tree.ticket_tg_idx[idx]
    other_total = sum(v for k, v in stakes_by_idx.items() if k != idx)
    other_gross_tg = [row[tg_i] for row in tree.open_gross_by_state]
    other_gross_all = [list(row) for row in tree.open_gross_by_state]
    for other_id in active_ids:
        st = stakes_by_idx.get(other_id, 0.0) if other_id != idx else 0.0
        if st <= 0.0:
            continue
        pr = (st / float(BASE_TICKET_YUAN)) * prepared[other_id].base_prize
        o_tg = tree.ticket_tg_idx[other_id]
        for s_idx in tree.ticket_hit_states[other_id]:
            other_gross_all[s_idx][o_tg] += pr
            if o_tg == tg_i:
                other_gross_tg[s_idx] += pr
    other_net_total: list[float] = []
    other_net_tg: list[float] = []
    for s_idx in range(n_states):
        bt = tree.baseline_tax_by_state[s_idx]
        diffs = [
            tax_on_prize(other_gross_all[s_idx][t])[1]
            - (tree.open_gross_by_state[s_idx][t] - bt[t])
            for t in range(n_tg)
        ]
        other_net_total.append(sum(diffs))
        other_net_tg.append(diffs[tg_i])
    return other_total, other_gross_tg, other_net_total, other_net_tg


def _optimize_ticket_stake(
    *,
    idx: int,
    tree: _StateTree,
    bankroll: float,
    stakes_by_idx: dict[int, float],
    prepared: dict[int, _PreparedTicket],
    active_ids: list[int],
    candidates: list[float],
) -> float:
    """Fast exact single-coordinate optimization using precomputed other-ticket sums."""
    n_states = len(tree.probs)
    pt = prepared[idx]
    tg_i = tree.ticket_tg_idx[idx]
    other_total, other_gross_tg, other_net_total, other_net_tg = _other_state_baselines(
        idx=idx,
        tree=tree,
        stakes_by_idx=stakes_by_idx,
        prepared=prepared,
        active_ids=active_ids,
    )
    probs = tree.probs
    hit_indices = tree.ticket_hit_states[idx]
    hit_set = set(hit_indices)
    miss_indices = [s for s in range(n_states) if s not in hit_set]
    baseline_tax_tg = [row[tg_i] for row in tree.baseline_tax_by_state]
    open_gross_tg = [row[tg_i] for row in tree.open_gross_by_state]

    def _eval_cand(cand: float) -> float:
        base_w = bankroll - other_total - cand
        if base_w <= 0.0:
            return float("-inf")
        prize = (cand / float(BASE_TICKET_YUAN)) * pt.base_prize
        g = 0.0
        for s_idx in miss_indices:
            fw = base_w + other_net_total[s_idx]
            if fw <= 0.0:
                return float("-inf")
            g += probs[s_idx] * math.log(fw / bankroll)
        for s_idx in hit_indices:
            n_amt = tax_on_prize(other_gross_tg[s_idx] + prize)[1]
            ex_n = open_gross_tg[s_idx] - baseline_tax_tg[s_idx]
            fw = (
                base_w + (other_net_total[s_idx] - other_net_tg[s_idx]) + (n_amt - ex_n)
            )
            if fw <= 0.0:
                return float("-inf")
            g += probs[s_idx] * math.log(fw / bankroll)
        return g

    best_stake = stakes_by_idx[idx]
    best_growth = _eval_cand(best_stake)
    for cand in candidates:
        if cand == best_stake or other_total + cand >= bankroll:
            continue
        cg = _eval_cand(cand)
        if cg > best_growth + _EPS:
            best_growth = cg
            best_stake = cand
    return best_stake


def _build_portfolio_allocations(
    *,
    tickets: list[PortfolioTicketInput],
    prepared: dict[int, _PreparedTicket],
    stakes_by_idx: dict[int, float],
    tree: _StateTree,
    open_bets: Sequence[OpenLiveTaxBet],
) -> list[PortfolioTicketAllocation]:
    """构造单票并发凯利结果明细（按状态树实际命中联合毛奖判定死区）。"""
    n_states = len(tree.probs)
    gross_by_state_tg = [list(row) for row in tree.open_gross_by_state]
    for idx, stake in stakes_by_idx.items():
        if stake <= 0.0 or idx not in tree.ticket_hit_states:
            continue
        prize = (stake / float(BASE_TICKET_YUAN)) * prepared[idx].base_prize
        tg_i = tree.ticket_tg_idx[idx]
        for s_idx in tree.ticket_hit_states[idx]:
            gross_by_state_tg[s_idx][tg_i] += prize

    allocations: list[PortfolioTicketAllocation] = []
    for idx, ticket in enumerate(tickets):
        pt = prepared[idx]
        stake = stakes_by_idx[idx]
        if (
            stake > 0.0
            and idx in tree.ticket_hit_states
            and tree.ticket_hit_states[idx]
        ):
            tg_i = tree.ticket_tg_idx[idx]
            hit_prizes = [
                gross_by_state_tg[s_idx][tg_i] for s_idx in tree.ticket_hit_states[idx]
            ]
            max_gross = round(max(hit_prizes), 2)
            min_gross = round(min(hit_prizes), 2)
            dead_blocked = (
                TAX_FREE_THRESHOLD + _EPS < min_gross <= DEAD_ZONE_UPPER_PRIZE + _EPS
            )
        elif n_states > 0 and stake > 0.0:
            own_gross = round((stake / float(BASE_TICKET_YUAN)) * pt.base_prize, 2)
            max_gross = own_gross
            dead_blocked = (
                TAX_FREE_THRESHOLD + _EPS < own_gross <= DEAD_ZONE_UPPER_PRIZE + _EPS
            )
        else:
            max_gross = round(ticket.existing_group_prize, 2)
            dead_blocked = False

        if open_bets and ticket.legs:
            eff_existing = compute_conditional_tax_group_prize(
                list(open_bets),
                target_tax_group=ticket.tax_group,
                draft_legs=list(ticket.legs),
            )
            tf_cap = _safe_tax_free_stake_cap(
                joint_odds=pt.j_odds,
                base_ticket_prize=pt.base_prize,
                same_group_existing_prize=eff_existing,
            )
        else:
            tf_cap = pt.tf_cap

        allocations.append(
            PortfolioTicketAllocation(
                ticket_id=ticket.ticket_id,
                tax_group=ticket.tax_group,
                correlation_group=ticket.correlation_group,
                joint_odds=round(pt.j_odds, 4),
                p_conservative=round(pt.p_cons, 4),
                effective_ev_lower=round(pt.ev_lower, 4),
                baker_mchale_shrink=round(pt.shrink, 4),
                tax_free_stake_cap=tf_cap,
                recommended_stake=round(stake, 2),
                merged_group_gross_prize=max_gross,
                dead_zone_blocked=dead_blocked,
            )
        )
    return allocations


def _prepare_ticket(
    idx: int,
    ticket: PortfolioTicketInput,
    *,
    bankroll: float,
    kelly_fraction: float,
    max_single_cny: float,
    k_conservative: float,
) -> _PreparedTicket:
    """Single-haircut calibrated ticket parameters & two-band stake bounds."""
    base_dec, _ = base_ticket_win_payout(ticket.leg_odds)
    base_prize = float(base_dec)
    if ticket.p_lower is None:
        p_cons = max(0.0, ticket.p_hat - k_conservative * ticket.sigma_p)
    else:
        if ticket.p_lower > ticket.p_hat:
            raise ValueError("p_lower exceeds p_hat")
        p_cons = ticket.p_lower
    shrink = 1.0
    j_odds = base_prize / float(BASE_TICKET_YUAN)
    j_after = j_odds * (1.0 - INCIDENTAL_TAX_RATE)
    ev_lower = p_cons * j_odds - 1.0
    ev_after = p_cons * j_after - 1.0

    tf_cap = _safe_tax_free_stake_cap(
        joint_odds=j_odds,
        base_ticket_prize=base_prize,
        same_group_existing_prize=ticket.existing_group_prize,
    )
    official_cap = _official_payout_cap_stake(len(ticket.leg_odds), base_prize)
    legal_cap = min(
        max_single_cny, _floor_even_yuan(max(0.0, bankroll - float(BASE_TICKET_YUAN)))
    )
    if official_cap is not None:
        legal_cap = min(legal_cap, official_cap)

    if ev_lower > 0.0 and p_cons > 0.0:
        raw_tf = bankroll * (ev_lower / (j_odds - 1.0)) * kelly_fraction
        band1_hi = min(_floor_even_yuan(raw_tf), tf_cap, legal_cap)
    else:
        band1_hi = 0.0

    band2_lo = _above_cliff_min_even_stake(base_prize, ticket.existing_group_prize)
    if ev_after > 0.0 and j_after > 1.0 and p_cons > 0.0:
        taxed_full = bankroll * (ev_after / (j_after - 1.0))
        taxed_opt = taxed_full * kelly_fraction
        band2_hi = min(_floor_even_yuan(taxed_opt), legal_cap)
    else:
        taxed_full = 0.0
        taxed_opt = 0.0
        band2_hi = 0.0

    return _PreparedTicket(
        idx=idx,
        ticket=ticket,
        base_prize=base_prize,
        j_odds=j_odds,
        j_after=j_after,
        p_cons=p_cons,
        ev_lower=ev_lower,
        ev_after=ev_after,
        shrink=shrink,
        tf_cap=tf_cap,
        legal_cap=legal_cap,
        band1_hi=band1_hi,
        band2_lo=band2_lo,
        band2_hi=band2_hi,
        taxed_opt=_floor_even_yuan(taxed_opt),
        taxed_full_opt=_floor_even_yuan(taxed_full),
    )


def concurrent_portfolio_kelly(  # noqa: PLR0913 - keyword-only public solver API
    *,
    bankroll: float,
    tickets: list[PortfolioTicketInput],
    kelly_fraction: float = 0.25,
    max_single_fraction: float = 0.05,
    k_conservative: float = 1.0,
    open_bets: Sequence[OpenLiveTaxBet] = (),
    score_matrices: Mapping[int, ScoreMatrix] | None = None,
    half_splits: Mapping[int, float] | None = None,
    mc_samples: int = _DEFAULT_MC_SAMPLES,
    mc_seed: int = _DEFAULT_MC_SEED,
) -> PortfolioKellyResponse:
    """
    离散赛果状态树并发组合凯利求解（Ex-V4-8 / 2024 年第 12 号公告）。

    - 单一保守概率口径（无 Baker-McHale 二次收缩断崖）与 ¥2 基础票官方舍入赔率；
    - 按底层比赛构造互斥原子赛果状态树（同场互斥零虚构税、同场相容精确合并）；
    - 双带偶数元全局寻优覆盖免税带与跨过 (¥10,000, ¥12,500] 死区的税后高收益带。
    """
    if bankroll <= 0.0:
        raise ValueError("bankroll 须 > 0")
    if not tickets:
        raise ValueError("tickets 不能为空")

    max_single_cny = _floor_even_yuan(bankroll * max_single_fraction)
    prepared: dict[int, _PreparedTicket] = {
        idx: _prepare_ticket(
            idx,
            ticket,
            bankroll=bankroll,
            kelly_fraction=kelly_fraction,
            max_single_cny=max_single_cny,
            k_conservative=k_conservative,
        )
        for idx, ticket in enumerate(tickets)
    }

    active_ids = sorted(
        (
            idx
            for idx, pt in prepared.items()
            if pt.band1_hi >= BASE_TICKET_YUAN or pt.band2_hi >= pt.band2_lo
        ),
        key=lambda i: prepared[i].ev_lower,
        reverse=True,
    )
    tree, synthetic_groups = _build_state_tree(
        prepared=prepared,
        active_ids=active_ids,
        open_bets=open_bets,
        score_matrices=score_matrices,
        half_splits=half_splits,
        mc_samples=mc_samples,
        mc_seed=mc_seed,
    )
    stakes_by_idx: dict[int, float] = dict.fromkeys(range(len(tickets)), 0.0)

    for _pass in range(_MAX_COORDINATE_PASSES):
        improved = False
        for idx in active_ids:
            pt = prepared[idx]
            band1_hi = pt.band1_hi
            existing_eff = pt.ticket.existing_group_prize
            if not pt.ticket.legs:
                g_key = (pt.ticket.tax_group, pt.ticket.correlation_group)
                members = synthetic_groups.get(g_key, ())
                if len(members) > 1:
                    sibling_prize = sum(
                        (stakes_by_idx[m] / float(BASE_TICKET_YUAN))
                        * prepared[m].base_prize
                        for m in members
                        if m != idx
                    )
                    existing_eff = (
                        max(prepared[m].ticket.existing_group_prize for m in members)
                        + sibling_prize
                    )
                    rem_cap = _safe_tax_free_stake_cap(
                        joint_odds=pt.j_odds,
                        base_ticket_prize=pt.base_prize,
                        same_group_existing_prize=existing_eff,
                    )
                    band1_hi = min(band1_hi, rem_cap)
            candidates = _two_band_candidate_grid(
                pt,
                existing_prize=existing_eff,
                band1_hi=band1_hi,
            )
            chosen = _optimize_ticket_stake(
                idx=idx,
                tree=tree,
                bankroll=bankroll,
                stakes_by_idx=stakes_by_idx,
                prepared=prepared,
                active_ids=active_ids,
                candidates=candidates,
            )
            if chosen != stakes_by_idx[idx]:
                stakes_by_idx[idx] = chosen
                improved = True
        if not improved:
            break

    total_stake = round(sum(stakes_by_idx.values()), 2)
    exp_tax, exp_growth, mc_err = _evaluate_tree_metrics(
        tree=tree,
        bankroll=bankroll,
        stakes_by_idx=stakes_by_idx,
        prepared=prepared,
        active_ids=active_ids,
    )
    exp_tax = exp_tax if math.isfinite(exp_tax) else 0.0
    exp_growth = exp_growth if math.isfinite(exp_growth) else 0.0

    return PortfolioKellyResponse(
        bankroll=round(bankroll, 2),
        total_stake=total_stake,
        expected_tax=round(exp_tax, 2),
        expected_after_tax_log_growth=round(exp_growth, 6),
        method=tree.method,
        mc_std_error=mc_err,
        allocations=_build_portfolio_allocations(
            tickets=tickets,
            prepared=prepared,
            stakes_by_idx=stakes_by_idx,
            tree=tree,
            open_bets=open_bets,
        ),
    )


# ---- 同计税组在途真金敞口聚合与同场互斥去重（MD-02 / Ex-1） ----


class OpenLiveTaxLegView(BaseModel):
    """API view of a leg belonging to an open live bet in a tax group."""

    fixture_id: int
    market_code: str
    selection_code: str
    goal_line: float | None = None


class OpenLiveTaxBetView(BaseModel):
    """API view of an open live bet used by frontend conditional tax-cliff math."""

    bet_id: int
    tax_group: str
    stake: float
    gross_prize: float
    legs: list[OpenLiveTaxLegView]


class TaxGroupBucketView(BaseModel):
    """Per-tax-group open live exposure summary."""

    tax_group: str
    open_bets_n: int
    conservative_gross_prize: float
    remaining_tax_free_headroom: float


class TaxGroupExposureView(BaseModel):
    """All open live Jingcai tax-group exposures (paper/cancelled excluded)."""

    tax_free_threshold: float
    open_tax_group_exposure: dict[str, float]
    groups: list[TaxGroupBucketView]
    open_bets: list[OpenLiveTaxBetView]


def are_outcomes_compatible(leg_a: TaxLegRef, leg_b: TaxLegRef) -> bool:
    """Return False iff two legs on the same fixture can never both win in 90m."""
    if leg_a.fixture_id != leg_b.fixture_id:
        return True
    if (
        leg_a.market_code == leg_b.market_code
        and leg_a.goal_line == leg_b.goal_line
        and leg_a.selection_code == leg_b.selection_code
    ):
        return True
    if leg_a.market_code == leg_b.market_code and leg_a.goal_line == leg_b.goal_line:
        return False
    if (
        leg_a.market_code in _SCORE_DETERMINED_MARKETS
        and leg_b.market_code in _SCORE_DETERMINED_MARKETS
    ):
        return any(
            _leg_hits_score(leg_a, sc) and _leg_hits_score(leg_b, sc)
            for sc in _SAMPLE_SCORELINES
        )
    return True


def _max_concurrent_sum_for_bets(bets: list[OpenLiveTaxBet]) -> float:
    """Compute conservative upper bound on concurrent payout with same-fixture dedup."""
    single_by_fixture: dict[int, list[OpenLiveTaxBet]] = defaultdict(list)
    multi_total = 0.0
    for bet in bets:
        if len(bet.legs) == 1:
            single_by_fixture[bet.legs[0].fixture_id].append(bet)
        else:
            multi_total += bet.gross_prize
    single_total = 0.0
    for fix_bets in single_by_fixture.values():
        if len(fix_bets) == 1:
            single_total += fix_bets[0].gross_prize
            continue
        all_score_based = all(
            b.legs[0].market_code in _SCORE_DETERMINED_MARKETS for b in fix_bets
        )
        if all_score_based:
            best_score_prize = max(
                sum(b.gross_prize for b in fix_bets if _leg_hits_score(b.legs[0], sc))
                for sc in _SAMPLE_SCORELINES
            )
            single_total += best_score_prize
        else:
            single_total += sum(b.gross_prize for b in fix_bets)
    return round(single_total + multi_total, 2)


def compute_conditional_tax_group_prize(
    open_bets: list[OpenLiveTaxBet],
    *,
    target_tax_group: str,
    draft_legs: list[TaxLegRef] | None = None,
    exclude_bet_id: int | None = None,
) -> float:
    """
    Max concurrent gross payout already occupied in ``target_tax_group``.

    When ``draft_legs`` is provided, excludes open bets whose outcomes are
    mutually exclusive with any leg in the draft (Ex-1 boundary 1).
    """
    candidates = [
        bet
        for bet in open_bets
        if bet.tax_group == target_tax_group
        and (exclude_bet_id is None or bet.bet_id != exclude_bet_id)
        and (
            not draft_legs
            or all(
                are_outcomes_compatible(o_leg, d_leg)
                for o_leg in bet.legs
                for d_leg in draft_legs
            )
        )
    ]
    return _max_concurrent_sum_for_bets(candidates)


def build_tax_group_exposure_view(
    open_bets: list[OpenLiveTaxBet],
) -> TaxGroupExposureView:
    """Aggregate open live bets into the API exposure response payload."""
    by_group: dict[str, list[OpenLiveTaxBet]] = defaultdict(list)
    for bet in open_bets:
        by_group[bet.tax_group].append(bet)
    exposure_map: dict[str, float] = {}
    groups: list[TaxGroupBucketView] = []
    for tg in sorted(by_group):
        group_bets = by_group[tg]
        conservative = _max_concurrent_sum_for_bets(group_bets)
        exposure_map[tg] = conservative
        groups.append(
            TaxGroupBucketView(
                tax_group=tg,
                open_bets_n=len(group_bets),
                conservative_gross_prize=conservative,
                remaining_tax_free_headroom=round(
                    max(0.0, TAX_FREE_THRESHOLD - conservative), 2
                ),
            )
        )
    return TaxGroupExposureView(
        tax_free_threshold=TAX_FREE_THRESHOLD,
        open_tax_group_exposure=exposure_map,
        groups=groups,
        open_bets=[
            OpenLiveTaxBetView(
                bet_id=b.bet_id,
                tax_group=b.tax_group,
                stake=b.stake,
                gross_prize=b.gross_prize,
                legs=[
                    OpenLiveTaxLegView(
                        fixture_id=lg.fixture_id,
                        market_code=lg.market_code,
                        selection_code=lg.selection_code,
                        goal_line=lg.goal_line,
                    )
                    for lg in b.legs
                ],
            )
            for b in open_bets
        ],
    )
