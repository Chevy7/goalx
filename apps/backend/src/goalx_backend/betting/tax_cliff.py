"""
税阶悬崖评估与 Baker-McHale 并发组合凯利（Ticket 11 / D-4 / Rule U4）。

纯领域计算：无 SQL、无外部 I/O。与 ``settlement.base_ticket_win_payout`` 和
``betting.tax`` 共用同一套 ¥2 基础票舍入/封顶与 20% 全额偶然所得税单源规则。
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from goalx_backend.betting.tax import (
    INCIDENTAL_TAX_RATE,
    TAX_FREE_THRESHOLD,
    tax_on_prize,
)
from goalx_backend.markets import BASE_TICKET_YUAN
from goalx_backend.settlement import (
    LegSpec,
    ResultFacts,
    base_ticket_win_payout,
    judge_leg,
)

DEAD_ZONE_UPPER_PRIZE = round(TAX_FREE_THRESHOLD / (1.0 - INCIDENTAL_TAX_RATE), 2)
_EPS = 1e-12
_MAX_EXACT_JOINT_GROUPS = 10
_MAX_COORDINATE_PASSES = 6

TaxZone = Literal["tax_free", "dead_zone", "above_cliff"]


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


def _compute_walk_away_floor(
    conservative_prob: float | None,
    zone: TaxZone,
) -> float | None:
    """最低可买赔率红线（向上取整到 2 位小数）。"""
    if conservative_prob is None or conservative_prob <= 0.0:
        return None
    if zone == "tax_free":
        raw_floor = 1.0 / conservative_prob
    else:
        raw_floor = 1.0 / (conservative_prob * (1.0 - INCIDENTAL_TAX_RATE))
    return _ceil_two_decimals(raw_floor)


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
    """Baker-McHale 并发组合凯利单张候选票。"""

    ticket_id: str = Field(min_length=1, max_length=120)
    tax_group: str = Field(min_length=1, max_length=64)
    correlation_group: str = Field(min_length=1, max_length=120)
    leg_odds: list[float] = Field(min_length=1, max_length=8)
    p_hat: float = Field(gt=0.0, lt=1.0)
    sigma_p: float = Field(default=0.0, ge=0.0, le=0.5)
    existing_group_prize: float = Field(default=0.0, ge=0.0, le=1e9)

    @field_validator("leg_odds")
    @classmethod
    def _check_odds(cls, value: list[float]) -> list[float]:
        return _validate_leg_odds(value)


class PortfolioKellyRequest(BaseModel):
    """Baker-McHale 并发组合凯利求解请求。"""

    bankroll: float = Field(gt=0.0, le=1e9)
    tickets: list[PortfolioTicketInput] = Field(min_length=1, max_length=24)
    kelly_fraction: float = Field(default=0.25, gt=0.0, le=1.0)
    max_single_fraction: float = Field(default=0.05, gt=0.0, le=0.25)
    k_conservative: float = Field(default=1.0, ge=0.0, le=3.0)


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
    method: Literal["exact_joint", "exact_top10_plus_individual"]
    allocations: list[PortfolioTicketAllocation]


def _baker_mchale_shrink(p_hat: float, sigma_p: float) -> float:
    """Baker-McHale (2013) 概率不确定性收缩系数。"""
    if sigma_p <= 0.0:
        return 1.0
    denom = max(p_hat * (1.0 - p_hat), 1e-6)
    return 1.0 / (1.0 + (sigma_p * sigma_p) / denom)


def _eval_mask_state(
    mask: int,
    group_probs: list[float],
    group_prizes: list[float],
    group_tax_groups: list[str],
    existing_by_tax_group: dict[str, float],
    base_wealth: float,
    bankroll: float,
) -> tuple[float, float] | None:
    """单个联合命中掩码状态下的 (概率加权税额, 概率加权对数增长)。"""
    state_prob = 1.0
    tax_group_gross: dict[str, float] = defaultdict(float, existing_by_tax_group)
    for bit in range(len(group_probs)):
        if mask & (1 << bit):
            state_prob *= group_probs[bit]
            tax_group_gross[group_tax_groups[bit]] += group_prizes[bit]
        else:
            state_prob *= 1.0 - group_probs[bit]
    if state_prob <= 0.0:
        return 0.0, 0.0
    state_tax = 0.0
    state_net_prize = 0.0
    for tg, g_gross in tax_group_gross.items():
        t_amt, net_amt = tax_on_prize(g_gross)
        ex_tax, ex_net = tax_on_prize(existing_by_tax_group.get(tg, 0.0))
        state_tax += max(0.0, t_amt - ex_tax)
        state_net_prize += net_amt - ex_net
    final_wealth = base_wealth + state_net_prize
    if final_wealth <= 0.0:
        return None
    return state_prob * state_tax, state_prob * math.log(final_wealth / bankroll)


def _group_expected_metrics(
    *,
    bankroll: float,
    stakes_by_idx: dict[int, float],
    ticket_meta: dict[int, tuple[float, float, float, float, str, str]],
    joint_groups: list[tuple[str, list[int]]],
    all_total_stake: float,
    existing_by_tax_group: dict[str, float] | None = None,
) -> tuple[float, float]:
    """在独立相关性组联合分布下计算期望税负与期望税后对数资金增长率。"""
    if not joint_groups:
        return 0.0, 0.0
    base_wealth = bankroll - all_total_stake
    if base_wealth <= 0.0:
        return float("inf"), float("-inf")
    existing_map = existing_by_tax_group or {}
    group_probs = [
        min(ticket_meta[idx][1] for idx in members) for _, members in joint_groups
    ]
    group_prizes = [
        sum(
            (stakes_by_idx.get(idx, 0.0) / float(BASE_TICKET_YUAN))
            * ticket_meta[idx][0]
            for idx in members
        )
        for _, members in joint_groups
    ]
    group_tax_groups = [tg for tg, _ in joint_groups]

    expected_tax = 0.0
    expected_log_growth = 0.0
    for mask in range(1 << len(joint_groups)):
        res = _eval_mask_state(
            mask,
            group_probs,
            group_prizes,
            group_tax_groups,
            existing_map,
            base_wealth,
            bankroll,
        )
        if res is None:
            return float("inf"), float("-inf")
        expected_tax += res[0]
        expected_log_growth += res[1]
    return expected_tax, expected_log_growth


def _candidate_grid(cap: float, target: float) -> list[float]:
    """生成包含 0、target 附近与 cap 的有界偶数元候选网格。"""
    vals: set[float] = {0.0}
    hi = _floor_even_yuan(cap)
    if hi >= BASE_TICKET_YUAN:
        vals.add(hi)
    tgt = _floor_even_yuan(min(max(0.0, target), hi))
    if tgt >= BASE_TICKET_YUAN:
        vals.add(tgt)
    for frac in (0.1, 0.25, 0.4, 0.5, 0.65, 0.8, 0.9, 1.0):
        step = _floor_even_yuan(hi * frac)
        if step >= BASE_TICKET_YUAN:
            vals.add(step)
    return sorted(vals)


def _best_stake_for_ticket(
    state: _PortfolioState,
    *,
    idx: int,
    eff_cap: float,
    target: float,
) -> float:
    """在离散偶数元候选网格上为单票选取最大化期望税后对数增长的注额。"""
    current_total = sum(state.stakes_by_idx.values())
    best_stake = state.stakes_by_idx[idx]
    _, best_growth = _group_expected_metrics(
        bankroll=state.bankroll,
        stakes_by_idx=state.stakes_by_idx,
        ticket_meta=state.ticket_meta,
        joint_groups=state.joint_groups,
        all_total_stake=current_total,
        existing_by_tax_group=state.existing_by_tax_group,
    )
    old = state.stakes_by_idx[idx]
    for cand in _candidate_grid(eff_cap, target):
        if cand == old:
            continue
        next_total = current_total - old + cand
        if next_total >= state.bankroll:
            continue
        state.stakes_by_idx[idx] = cand
        _, cand_growth = _group_expected_metrics(
            bankroll=state.bankroll,
            stakes_by_idx=state.stakes_by_idx,
            ticket_meta=state.ticket_meta,
            joint_groups=state.joint_groups,
            all_total_stake=next_total,
            existing_by_tax_group=state.existing_by_tax_group,
        )
        if cand_growth > best_growth + _EPS:
            best_growth = cand_growth
            best_stake = cand
    state.stakes_by_idx[idx] = old
    return best_stake


@dataclass
class _PortfolioState:
    """并发组合凯利求解内部可变状态。"""

    bankroll: float
    tickets: list[PortfolioTicketInput]
    stakes_by_idx: dict[int, float]
    ticket_meta: dict[int, tuple[float, float, float, float, str, str]]
    joint_odds_map: dict[int, float]
    individual_caps: dict[int, float]
    target_stakes: dict[int, float]
    group_members: dict[tuple[str, str], list[int]]
    joint_groups: list[tuple[str, list[int]]]
    existing_by_tax_group: dict[str, float]


def _optimize_joint_groups(state: _PortfolioState) -> None:
    """坐标上升求解联合分布下的最优离散偶数元注额。"""
    joint_indices = [i for _, members in state.joint_groups for i in members]
    for _pass in range(_MAX_COORDINATE_PASSES):
        improved = False
        for idx in joint_indices:
            g_key = (state.tickets[idx].tax_group, state.tickets[idx].correlation_group)
            members = state.group_members[g_key]
            other_prize = max(
                state.tickets[i].existing_group_prize for i in members
            ) + sum(
                (state.stakes_by_idx[s] / float(BASE_TICKET_YUAN))
                * state.ticket_meta[s][0]
                for s in members
                if s != idx
            )
            rem_cap = _safe_tax_free_stake_cap(
                joint_odds=state.joint_odds_map[idx],
                base_ticket_prize=state.ticket_meta[idx][0],
                same_group_existing_prize=other_prize,
            )
            eff_cap = min(rem_cap, state.target_stakes[idx], state.individual_caps[idx])
            if eff_cap < BASE_TICKET_YUAN:
                if state.stakes_by_idx[idx] != 0.0:
                    state.stakes_by_idx[idx] = 0.0
                    improved = True
                continue
            chosen = _best_stake_for_ticket(
                state,
                idx=idx,
                eff_cap=eff_cap,
                target=state.target_stakes[idx],
            )
            if chosen != state.stakes_by_idx[idx]:
                state.stakes_by_idx[idx] = chosen
                improved = True
        if not improved:
            break


def _existing_prize_maps(
    tickets: list[PortfolioTicketInput],
) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
    """按计税组与相关性组聚合既有在途最高奖金。"""
    by_tax: dict[str, float] = defaultdict(float)
    by_corr: dict[tuple[str, str], float] = defaultdict(float)
    for ticket in tickets:
        by_tax[ticket.tax_group] = max(
            by_tax[ticket.tax_group], ticket.existing_group_prize
        )
        c_key = (ticket.tax_group, ticket.correlation_group)
        by_corr[c_key] = max(by_corr[c_key], ticket.existing_group_prize)
    return dict(by_tax), dict(by_corr)


def _seed_overflow_groups(
    overflow_groups: list[tuple[tuple[str, str], list[int]]],
    state: _PortfolioState,
) -> None:
    """将超出 10 组精确联合上限的溢出组按剩余预算与免税硬帽贪心分配。"""
    allocated_total = 0.0
    for _, members in overflow_groups:
        used_prize = max(state.tickets[i].existing_group_prize for i in members)
        for i in sorted(
            members, key=lambda idx: state.ticket_meta[idx][2], reverse=True
        ):
            rem_bankroll = _floor_even_yuan(
                max(0.0, state.bankroll - allocated_total - 2.0)
            )
            rem_cap = _safe_tax_free_stake_cap(
                joint_odds=state.joint_odds_map[i],
                base_ticket_prize=state.ticket_meta[i][0],
                same_group_existing_prize=used_prize,
            )
            chosen = min(
                state.target_stakes[i], rem_cap, state.individual_caps[i], rem_bankroll
            )
            state.stakes_by_idx[i] = chosen
            allocated_total += chosen
            used_prize += (chosen / float(BASE_TICKET_YUAN)) * state.ticket_meta[i][0]


def _build_portfolio_allocations(
    tickets: list[PortfolioTicketInput],
    ticket_meta: dict[int, tuple[float, float, float, float, str, str]],
    joint_odds_map: dict[int, float],
    stakes_by_idx: dict[int, float],
    existing_by_corr_group: dict[tuple[str, str], float],
) -> list[PortfolioTicketAllocation]:
    """构造单票并发凯利结果明细（合并同相关性组最高奖金）。"""
    merged_prize_by_group: dict[tuple[str, str], float] = defaultdict(float)
    for idx, ticket in enumerate(tickets):
        key = (ticket.tax_group, ticket.correlation_group)
        merged_prize_by_group[key] += (
            stakes_by_idx[idx] / float(BASE_TICKET_YUAN)
        ) * ticket_meta[idx][0]

    allocations: list[PortfolioTicketAllocation] = []
    for idx, ticket in enumerate(tickets):
        c_key = (ticket_meta[idx][4], ticket_meta[idx][5])
        merged_gross = round(
            merged_prize_by_group[c_key] + existing_by_corr_group.get(c_key, 0.0), 2
        )
        allocations.append(
            PortfolioTicketAllocation(
                ticket_id=ticket.ticket_id,
                tax_group=ticket_meta[idx][4],
                correlation_group=ticket_meta[idx][5],
                joint_odds=round(joint_odds_map[idx], 4),
                p_conservative=round(ticket_meta[idx][1], 4),
                effective_ev_lower=round(ticket_meta[idx][2], 4),
                baker_mchale_shrink=round(ticket_meta[idx][3], 4),
                tax_free_stake_cap=_safe_tax_free_stake_cap(
                    joint_odds=joint_odds_map[idx],
                    base_ticket_prize=ticket_meta[idx][0],
                    same_group_existing_prize=existing_by_corr_group.get(c_key, 0.0),
                ),
                recommended_stake=round(stakes_by_idx[idx], 2),
                merged_group_gross_prize=merged_gross,
                dead_zone_blocked=(
                    TAX_FREE_THRESHOLD + _EPS
                    < merged_gross
                    <= DEAD_ZONE_UPPER_PRIZE + _EPS
                ),
            )
        )
    return allocations


def concurrent_portfolio_kelly(
    *,
    bankroll: float,
    tickets: list[PortfolioTicketInput],
    kelly_fraction: float = 0.25,
    max_single_fraction: float = 0.05,
    k_conservative: float = 1.0,
) -> PortfolioKellyResponse:
    """
    Baker-McHale 并发组合凯利求解。

    同 (tax_group, correlation_group) 100% 合并扣减 ¥10,000 免税额度；
    跨独立组按联合命中概率精确最大化期望税后对数资金增长率。
    """
    if bankroll <= 0.0:
        raise ValueError("bankroll 须 > 0")
    if not tickets:
        raise ValueError("tickets 不能为空")

    ticket_meta: dict[int, tuple[float, float, float, float, str, str]] = {}
    joint_odds_map: dict[int, float] = {}
    individual_caps: dict[int, float] = {}
    target_stakes: dict[int, float] = {}
    group_members: dict[tuple[str, str], list[int]] = defaultdict(list)

    max_single_cny = _floor_even_yuan(bankroll * max_single_fraction)
    for idx, ticket in enumerate(tickets):
        j_odds = math.prod(ticket.leg_odds)
        base_dec, _ = base_ticket_win_payout(ticket.leg_odds)
        base_prize = float(base_dec)
        p_cons = max(0.0, ticket.p_hat - k_conservative * ticket.sigma_p)
        shrink = _baker_mchale_shrink(ticket.p_hat, ticket.sigma_p)
        ev_lower = p_cons * j_odds - 1.0
        tf_cap = _safe_tax_free_stake_cap(
            joint_odds=j_odds,
            base_ticket_prize=base_prize,
            same_group_existing_prize=ticket.existing_group_prize,
        )
        ticket_meta[idx] = (
            base_prize,
            p_cons,
            ev_lower,
            shrink,
            ticket.tax_group,
            ticket.correlation_group,
        )
        joint_odds_map[idx] = j_odds
        individual_caps[idx] = min(tf_cap, max_single_cny)
        if ev_lower > 0.0 and p_cons > 0.0:
            raw_stake = bankroll * (ev_lower / (j_odds - 1.0)) * kelly_fraction * shrink
            target_stakes[idx] = min(_floor_even_yuan(raw_stake), individual_caps[idx])
            group_members[(ticket.tax_group, ticket.correlation_group)].append(idx)
        else:
            target_stakes[idx] = 0.0

    ranked_groups = sorted(
        group_members.items(),
        key=lambda item: max(ticket_meta[i][2] for i in item[1]),
        reverse=True,
    )
    method: Literal["exact_joint", "exact_top10_plus_individual"] = (
        "exact_joint"
        if len(ranked_groups) <= _MAX_EXACT_JOINT_GROUPS
        else "exact_top10_plus_individual"
    )
    joint_groups = [
        (key[0], members) for key, members in ranked_groups[:_MAX_EXACT_JOINT_GROUPS]
    ]
    existing_by_tax_group, existing_by_corr_group = _existing_prize_maps(tickets)
    stakes_by_idx: dict[int, float] = dict.fromkeys(range(len(tickets)), 0.0)
    state = _PortfolioState(
        bankroll=bankroll,
        tickets=tickets,
        stakes_by_idx=stakes_by_idx,
        ticket_meta=ticket_meta,
        joint_odds_map=joint_odds_map,
        individual_caps=individual_caps,
        target_stakes=target_stakes,
        group_members=group_members,
        joint_groups=joint_groups,
        existing_by_tax_group=existing_by_tax_group,
    )
    _seed_overflow_groups(ranked_groups[_MAX_EXACT_JOINT_GROUPS:], state)
    _optimize_joint_groups(state)

    total_stake = round(sum(stakes_by_idx.values()), 2)
    expected_tax, expected_log_growth = _group_expected_metrics(
        bankroll=bankroll,
        stakes_by_idx=stakes_by_idx,
        ticket_meta=ticket_meta,
        joint_groups=joint_groups,
        all_total_stake=total_stake,
        existing_by_tax_group=existing_by_tax_group,
    )
    expected_tax = expected_tax if math.isfinite(expected_tax) else 0.0
    expected_log_growth = (
        expected_log_growth if math.isfinite(expected_log_growth) else 0.0
    )
    return PortfolioKellyResponse(
        bankroll=round(bankroll, 2),
        total_stake=total_stake,
        expected_tax=round(expected_tax, 2),
        expected_after_tax_log_growth=round(expected_log_growth, 6),
        method=method,
        allocations=_build_portfolio_allocations(
            tickets,
            ticket_meta,
            joint_odds_map,
            stakes_by_idx,
            existing_by_corr_group,
        ),
    )


# ---- 同计税组在途真金敞口聚合与同场互斥去重（MD-02 / Ex-1） ----

_SCORE_DETERMINED_MARKETS: frozenset[str] = frozenset({"had", "hhad", "ttg", "crs"})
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
