"""
封存历史确认窗与三项整票税后确认报告（Ticket 15 / Rules R4 & R5）。

严格分离 ``explore`` 探索折与 ``sealed_confirm`` 封存确认折，复用
``betting.tax``、``betting.tax_cliff`` 与 ``betting.pricing_gate`` 单源计算：
1. ``hhad_cross_line_and_2leg``：竞彩固定整数让球线跨线错价与同锚二串一；
2. ``ev_lower_tax_free_kelly``：``EV_lower`` 收缩准入 + 免税硬帽并发组合凯利；
3. ``pool_rollover_conditional_wakeup``：传统足彩高滚存/派奖条件唤醒
   （Dirichlet-Multinomial 过度离散 ``PublicShare`` + 自稀释 + >¥10,000 税）。
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from goalx_backend.betting.pricing_gate import (
    DEFAULT_K_CONSERVATIVE,
    SelectionCandidate,
    evaluate_selection_admission,
    evaluate_two_leg_parlay,
    joint_parlay_uncertainty,
)
from goalx_backend.betting.tax import (
    JC_GAME,
    TaxedBet,
    after_tax_totals,
    tax_on_prize,
)
from goalx_backend.betting.tax_cliff import (
    DEAD_ZONE_UPPER_PRIZE,
    TAX_FREE_THRESHOLD,
    PortfolioTicketInput,
    concurrent_portfolio_kelly,
    evaluate_tax_cliff,
)
from goalx_backend.markets import BASE_TICKET_YUAN
from goalx_backend.settlement import base_ticket_win_payout

ConfirmationVerdict = Literal["reject", "insufficient_evidence", "insufficient_power"]
PoolStatus = Literal["dormant", "active"]

_EPS = 1e-12


@dataclass(frozen=True)
class PreRegisteredThreshold:
    """预注册晋升门槛（封存确认窗前锁定，禁止事后调参）。"""

    min_tickets: int | None = None  # legacy diagnostic only, never a power certificate
    min_after_tax_roi: float = 0.0
    zero_dead_zone_required: bool = True


@dataclass(frozen=True)
class DatedRecord:
    """带业务日期与唯一键的历史样本（用于探索/封存折硬隔离校验）。"""

    record_id: str
    business_date: date


@dataclass(frozen=True)
class HistoricalTicketRow:
    """单张固定赔率历史整票候选（含赛前冻结报价与事后结算结果）。"""

    ticket_id: str
    business_date: date
    tax_group: str
    correlation_group: str
    leg_a: SelectionCandidate
    stake: float
    won: bool
    leg_b: SelectionCandidate | None = None
    closing_odds_joint: float | None = None


@dataclass(frozen=True)
class HistoricalPoolPeriod:
    """传统足彩单期奖池评估输入（含赛前 PublicShare 与实际头奖状态）。"""

    period_id: str
    business_date: date
    game: Literal["ttt14", "pick9"]
    rollover_yuan: float
    bonus_yuan: float
    total_pool_sales_yuan: float
    #: 真实模型胜率分布 P 与赛前 PublicShare 分布 Q（同顺序）
    true_probs: tuple[float, ...]
    public_shares: tuple[float, ...]
    #: Dirichlet-Multinomial 过度离散集中度 κ（越小离散度越高）
    overdispersion_kappa: float = 20.0
    #: 本方案单组合注额（¥2 倍数）与最大组合数
    stake_per_combo: float = 2.0
    budget_yuan: float = 200.0
    rollover_wakeup_threshold: float = 5_000_000.0
    #: 实际命中头奖的组合索引（未命中为 None）
    winning_combo_index: int | None = None
    base_prize_pool_ratio: float = 0.65
    #: 候选为子集时可传入完整组合空间大小（如 ttt14 的 3**14）
    universe_size: int | None = None


def split_explore_confirm[T: DatedRecord](
    records: Sequence[T],
    *,
    confirm_start_date: date,
) -> tuple[list[T], list[T]]:
    """
    严格按日期切分 ``explore`` 与 ``sealed_confirm`` 折（禁止跨折重叠）。

    若发现重复 ``record_id`` 或跨折交集直接抛 ``ValueError``。
    """
    explore: list[T] = []
    confirm: list[T] = []
    seen_explore: set[str] = set()
    seen_confirm: set[str] = set()
    for rec in records:
        if rec.business_date < confirm_start_date:
            if rec.record_id in seen_explore:
                raise ValueError(f"explore 折存在重复 record_id: {rec.record_id}")
            seen_explore.add(rec.record_id)
            explore.append(rec)
        else:
            if rec.record_id in seen_confirm:
                raise ValueError(
                    f"sealed_confirm 折存在重复 record_id: {rec.record_id}"
                )
            seen_confirm.add(rec.record_id)
            confirm.append(rec)
    overlap = seen_explore & seen_confirm
    if overlap:
        raise ValueError(f"explore 与 sealed_confirm 折存在重叠 ID: {sorted(overlap)}")
    return explore, confirm


def _assert_disjoint_dates(
    explore: Sequence[HistoricalTicketRow],
    confirm: Sequence[HistoricalTicketRow],
) -> None:
    if not explore or not confirm:
        return
    max_exp = max(r.business_date for r in explore)
    min_conf = min(r.business_date for r in confirm)
    if max_exp >= min_conf:
        raise ValueError(
            f"探索折末日 {max_exp} >= 封存确认折首日 {min_conf}，违反严格时间隔离"
        )
    overlap_ids = {r.ticket_id for r in explore} & {r.ticket_id for r in confirm}
    if overlap_ids:
        raise ValueError(f"探索折与封存确认折存在重叠票据 ID: {sorted(overlap_ids)}")


def _verdict_from_metrics(
    *,
    n_tickets: int,
    after_tax_roi: float,
    dead_zone_entries: int,
    threshold: PreRegisteredThreshold,
) -> ConfirmationVerdict:
    if threshold.zero_dead_zone_required and dead_zone_entries > 0:
        return "reject"
    if n_tickets == 0:
        return "insufficient_evidence"
    # Legacy records lack an independent reservation and a pre-registered
    # clustered power design. No caller-supplied count can replace these.
    return "insufficient_power"


def _is_in_dead_zone(prize: float) -> bool:
    return TAX_FREE_THRESHOLD + _EPS < prize <= DEAD_ZONE_UPPER_PRIZE + _EPS


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _assert_unique_ticket_ids(rows: Sequence[HistoricalTicketRow]) -> None:
    seen: set[str] = set()
    for row in rows:
        if row.ticket_id in seen:
            raise ValueError(f"确认折存在重复 ticket_id: {row.ticket_id}")
        seen.add(row.ticket_id)


def _is_valid_even_stake(stake: float) -> bool:
    return (
        math.isfinite(stake)
        and stake >= BASE_TICKET_YUAN
        and float(stake).is_integer()
        and int(stake) % BASE_TICKET_YUAN == 0
    )


def _filter_pit_row(row: HistoricalTicketRow) -> bool:
    """严格 PIT 过滤：强制带时区时间戳，报价不得晚于决策锚/停售窗。"""
    legs = (row.leg_a, row.leg_b) if row.leg_b is not None else (row.leg_a,)
    for leg in legs:
        dec = _require_aware_utc(leg.decision_clock, "decision_clock")
        obs = _require_aware_utc(leg.quote_observed_at, "quote_observed_at")
        cut = (
            min(dec, _require_aware_utc(leg.salestop_utc, "salestop_utc"))
            if leg.salestop_utc is not None
            else dec
        )
        if obs > cut:
            return False
    return True


def _eval_hhad_candidate(
    row: HistoricalTicketRow,
    k: float,
    rejected_counts: dict[str, int],
    *,
    same_group_existing_prize: float,
) -> float | None:
    if not _is_valid_even_stake(row.stake):
        rejected_counts["invalid_stake"] = rejected_counts.get("invalid_stake", 0) + 1
        return None
    if row.leg_b is not None:
        decision = evaluate_two_leg_parlay(
            row.leg_a,
            row.leg_b,
            stake=row.stake,
            same_group_existing_prize=same_group_existing_prize,
            k=k,
        )
        if not decision.admitted:
            for code in decision.reason_codes:
                rejected_counts[code] = rejected_counts.get(code, 0) + 1
            return None
        return decision.joint_odds
    single_dec = evaluate_selection_admission(row.leg_a, k=k)
    if not single_dec.admitted:
        for code in single_dec.reason_codes:
            rejected_counts[code] = rejected_counts.get(code, 0) + 1
        return None
    cliff = evaluate_tax_cliff(
        [row.leg_a.odds],
        row.stake,
        same_group_existing_prize=same_group_existing_prize,
        conservative_prob=single_dec.p_conservative,
    )
    if cliff.blocked_by_default:
        rejected_counts["tax_cliff_dead_zone"] = (
            rejected_counts.get("tax_cliff_dead_zone", 0) + 1
        )
        return None
    return row.leg_a.odds


def _ticket_gross_prize(row: HistoricalTicketRow, stake: float) -> float:
    if not row.won:
        return 0.0
    leg_odds = (
        [row.leg_a.odds, row.leg_b.odds] if row.leg_b is not None else [row.leg_a.odds]
    )
    base_dec, _ = base_ticket_win_payout(leg_odds)
    multiplier = int(stake) // BASE_TICKET_YUAN
    return float(base_dec * multiplier)


def confirm_hhad_cross_line_and_2leg(
    confirm_rows: Sequence[HistoricalTicketRow],
    *,
    explore_rows: Sequence[HistoricalTicketRow] = (),
    k: float = DEFAULT_K_CONSERVATIVE,
    threshold: PreRegisteredThreshold | None = None,
) -> dict[str, Any]:
    """报告 1：竞彩固定整数 ``HHAD`` 跨线错价与同锚二串一整票税后确认。"""
    _assert_disjoint_dates(explore_rows, confirm_rows)
    _assert_unique_ticket_ids(confirm_rows)
    th = threshold or PreRegisteredThreshold()
    taxed_bets: list[TaxedBet] = []
    clv_values: list[float] = []
    rejected_counts: dict[str, int] = {}
    filtered_future = 0
    corr_max_prize: dict[tuple[str, str], float] = defaultdict(float)
    corr_won_prize: dict[tuple[str, str], float] = defaultdict(float)

    for row in confirm_rows:
        if not _filter_pit_row(row):
            filtered_future += 1
            continue
        c_key = (row.tax_group, row.correlation_group)
        joint_odds = _eval_hhad_candidate(
            row, k, rejected_counts, same_group_existing_prize=corr_max_prize[c_key]
        )
        if joint_odds is None:
            continue
        leg_odds = (
            [row.leg_a.odds, row.leg_b.odds]
            if row.leg_b is not None
            else [row.leg_a.odds]
        )
        base_dec, _ = base_ticket_win_payout(leg_odds)
        corr_max_prize[c_key] += float(base_dec * (int(row.stake) // BASE_TICKET_YUAN))
        gross_prize = _ticket_gross_prize(row, row.stake)
        if row.won:
            corr_won_prize[c_key] += gross_prize
        taxed_bets.append(
            TaxedBet(
                game=JC_GAME,
                period=row.tax_group,
                status="won" if row.won else "lost",
                stake=row.stake,
                prize=gross_prize,
                period_date=row.business_date,
            )
        )
        if row.closing_odds_joint is not None and row.closing_odds_joint > 1.0:
            clv_values.append(joint_odds / row.closing_odds_joint - 1.0)

    # 核验同相关性组（含同场同向拆分票）合并奖金是否落入 (10k, 12.5k] 死区
    dead_zone_entries = sum(1 for v in corr_won_prize.values() if _is_in_dead_zone(v))
    totals = after_tax_totals(taxed_bets)
    roi = (totals.net_after_tax / totals.stake) if totals.stake > 0.0 else 0.0
    mean_clv = (sum(clv_values) / len(clv_values)) if clv_values else None
    verdict = _verdict_from_metrics(
        n_tickets=totals.settled_n,
        after_tax_roi=roi,
        dead_zone_entries=dead_zone_entries,
        threshold=th,
    )
    return {
        "arm": "hhad_cross_line_and_2leg",
        "n_input": len(confirm_rows),
        "filtered_future": filtered_future,
        "admitted_tickets": totals.settled_n,
        "rejected_counts": rejected_counts,
        "stake_yuan": totals.stake,
        "prize_gross_yuan": totals.prize_gross,
        "tax_yuan": totals.tax,
        "net_after_tax_yuan": totals.net_after_tax,
        "after_tax_roi": round(roi, 4),
        "mean_clv": round(mean_clv, 4) if mean_clv is not None else None,
        "dead_zone_entries": dead_zone_entries,
        "verdict": verdict,
    }


def _to_portfolio_input(
    row: HistoricalTicketRow, tax_group: str, k: float
) -> PortfolioTicketInput | None:
    if row.leg_b is not None:
        p_dec = evaluate_two_leg_parlay(row.leg_a, row.leg_b, stake=0.0, k=k)
        if not p_dec.admitted:
            return None
        p_hat, sigma_eff = joint_parlay_uncertainty(
            row.leg_a.p_point,
            row.leg_a.sigma_p,
            row.leg_b.p_point,
            row.leg_b.sigma_p,
        )
        leg_odds = [row.leg_a.odds, row.leg_b.odds]
    else:
        dec = evaluate_selection_admission(row.leg_a, k=k)
        if not dec.admitted:
            return None
        p_hat = row.leg_a.p_point
        sigma_eff = row.leg_a.sigma_p
        leg_odds = [row.leg_a.odds]
    return PortfolioTicketInput(
        ticket_id=row.ticket_id,
        tax_group=tax_group,
        correlation_group=row.correlation_group,
        leg_odds=leg_odds,
        p_hat=p_hat,
        sigma_p=sigma_eff,
    )


def _solve_group_kelly(
    tax_group: str,
    rows_g: Sequence[HistoricalTicketRow],
    *,
    bankroll: float,
    kelly_fraction: float,
    k: float,
) -> tuple[list[TaxedBet], float, int]:
    inputs: list[PortfolioTicketInput] = []
    row_map: dict[str, HistoricalTicketRow] = {}
    for row in rows_g:
        item = _to_portfolio_input(row, tax_group, k)
        if item is not None:
            inputs.append(item)
            row_map[row.ticket_id] = row
    if not inputs:
        return [], 0.0, 0
    kelly = concurrent_portfolio_kelly(
        bankroll=bankroll,
        tickets=inputs,
        kelly_fraction=kelly_fraction,
        k_conservative=k,
    )
    bets: list[TaxedBet] = []
    dz_count = 0
    for alloc in kelly.allocations:
        if alloc.recommended_stake < BASE_TICKET_YUAN:
            continue
        src = row_map[alloc.ticket_id]
        prize = _ticket_gross_prize(src, alloc.recommended_stake)
        if alloc.dead_zone_blocked or (src.won and _is_in_dead_zone(prize)):
            dz_count += 1
        bets.append(
            TaxedBet(
                game=JC_GAME,
                period=tax_group,
                status="won" if src.won else "lost",
                stake=alloc.recommended_stake,
                prize=prize,
                period_date=src.business_date,
            )
        )
    return bets, kelly.expected_tax, dz_count


def _count_tail_row(row: HistoricalTicketRow, k: float) -> tuple[int, int]:
    legs = (row.leg_a, row.leg_b) if row.leg_b is not None else (row.leg_a,)
    if not any(leg.market_code in ("crs", "ttg", "hafu") for leg in legs):
        return 0, 0
    if row.leg_b is not None:
        p_j, _ = joint_parlay_uncertainty(
            row.leg_a.p_point,
            row.leg_a.sigma_p,
            row.leg_b.p_point,
            row.leg_b.sigma_p,
        )
        pt = int(p_j * row.leg_a.odds * row.leg_b.odds - 1.0 > 0.0)
        lo = int(evaluate_two_leg_parlay(row.leg_a, row.leg_b, stake=0.0, k=k).admitted)
        return pt, lo
    pt = int(row.leg_a.p_point * row.leg_a.odds - 1.0 > 0.0)
    lo = int(evaluate_selection_admission(row.leg_a, k=k).admitted)
    return pt, lo


def confirm_ev_lower_tax_free_kelly(
    confirm_rows: Sequence[HistoricalTicketRow],
    *,
    bankroll: float = 50_000.0,
    kelly_fraction: float = 0.25,
    k: float = DEFAULT_K_CONSERVATIVE,
    explore_rows: Sequence[HistoricalTicketRow] = (),
    threshold: PreRegisteredThreshold | None = None,
) -> dict[str, Any]:
    """报告 2：``EV_lower`` 收缩准入 + 免税硬帽 Baker-McHale 并发组合凯利确认。"""
    _assert_disjoint_dates(explore_rows, confirm_rows)
    _assert_unique_ticket_ids(confirm_rows)
    th = threshold or PreRegisteredThreshold()
    by_group: dict[str, list[HistoricalTicketRow]] = {}
    point_ev_tail_admitted = 0
    ev_lower_tail_admitted = 0
    filtered_future = 0

    for row in confirm_rows:
        if not _filter_pit_row(row):
            filtered_future += 1
            continue
        pt, lo = _count_tail_row(row, k)
        point_ev_tail_admitted += pt
        ev_lower_tail_admitted += lo
        by_group.setdefault(row.tax_group, []).append(row)

    taxed_bets: list[TaxedBet] = []
    expected_tax_sum = 0.0
    dead_zone_entries = 0
    for tg in sorted(by_group):
        bets_g, exp_tax_g, dz_g = _solve_group_kelly(
            tg,
            by_group[tg],
            bankroll=bankroll,
            kelly_fraction=kelly_fraction,
            k=k,
        )
        taxed_bets.extend(bets_g)
        expected_tax_sum += exp_tax_g
        dead_zone_entries += dz_g

    totals = after_tax_totals(taxed_bets)
    roi = (totals.net_after_tax / totals.stake) if totals.stake > 0.0 else 0.0
    verdict = _verdict_from_metrics(
        n_tickets=totals.settled_n,
        after_tax_roi=roi,
        dead_zone_entries=dead_zone_entries,
        threshold=th,
    )
    return {
        "arm": "ev_lower_tax_free_kelly",
        "n_input": len(confirm_rows),
        "filtered_future": filtered_future,
        "admitted_tickets": totals.settled_n,
        "point_ev_tail_admitted": point_ev_tail_admitted,
        "ev_lower_tail_admitted": ev_lower_tail_admitted,
        "expected_tax_yuan": round(expected_tax_sum, 2),
        "stake_yuan": totals.stake,
        "prize_gross_yuan": totals.prize_gross,
        "tax_yuan": totals.tax,
        "net_after_tax_yuan": totals.net_after_tax,
        "after_tax_roi": round(roi, 4),
        "dead_zone_entries": dead_zone_entries,
        "verdict": verdict,
    }


def _overdispersed_public_shares(
    public_shares: Sequence[float],
    kappa: float,
    *,
    universe_size: int | None = None,
) -> list[float]:
    """
    Dirichlet-Multinomial 过度离散后验均值。

    - 显式 ``0.0`` 份额不伪造成 ``1.0``（仅在给出 ``universe_size`` 时按
      ``1 / universe_size`` 轻度平滑）；
    - ``sum > 1.0`` 视为未归一计数先归一至 1；
    - 子集（``0 < sum < 1.0``）且未提供 ``universe_size`` 时保留原份额，
      避免用子集均值将冷门组合过度放大。
    """
    n = len(public_shares)
    if n == 0:
        return []
    clipped = [max(0.0, s) for s in public_shares]
    total = sum(clipped)
    k = max(1e-3, kappa)
    if universe_size is not None and universe_size > 0:
        prior = 1.0 / float(universe_size)
        norm = [s / total for s in clipped] if total > 1.0 + _EPS else clipped
        return [(k * q + prior) / (k + 1.0) for q in norm]
    if total <= 0.0:
        return [0.0] * n
    if total > 1.0 + _EPS:
        norm = [s / total for s in clipped]
        prior = 1.0 / n
        return [(k * q + prior) / (k + 1.0) for q in norm]
    if abs(total - 1.0) <= 1e-6:  # noqa: PLR2004
        prior = 1.0 / n
        return [(k * q + prior) / (k + 1.0) for q in clipped]
    return clipped


def _empty_pool_row(
    period: HistoricalPoolPeriod, status: PoolStatus, eff_return_ratio: float
) -> tuple[dict[str, Any], None]:
    return (
        {
            "period_id": period.period_id,
            "game": period.game,
            "status": status,
            "effective_return_ratio": round(eff_return_ratio, 4),
            "selected_combos": [],
            "stake_yuan": 0.0,
            "prize_gross_yuan": 0.0,
            "tax_yuan": 0.0,
            "net_after_tax_yuan": 0.0,
        },
        None,
    )


def evaluate_pool_regime(
    sales_amount: float | None,
    rollover_in: float | None,
    *,
    bonus_yuan: float = 0.0,
    rollover_threshold: float = 5_000_000.0,
    base_ratio: float = 0.65,
) -> tuple[PoolStatus, float | None]:
    """单源判定传统足彩奖池状态（``dormant`` / ``active``）与有效返奖率。"""
    if sales_amount is None or not math.isfinite(sales_amount) or sales_amount <= 0.0:
        return "dormant", None
    rollover = float(rollover_in) if rollover_in is not None else 0.0
    bonus = float(bonus_yuan) if math.isfinite(bonus_yuan) else 0.0
    total_pool = sales_amount * base_ratio + rollover + bonus
    eff_return_ratio = total_pool / sales_amount
    rollover_hit = (
        rollover > 0.0 if rollover_threshold <= 0.0 else rollover >= rollover_threshold
    )
    is_active = (rollover_hit or bonus > 0.0) and eff_return_ratio > 1.0
    return ("active" if is_active else "dormant"), eff_return_ratio


def _evaluate_pool_period(
    period: HistoricalPoolPeriod,
) -> tuple[dict[str, Any], TaxedBet | None]:
    if not _is_valid_even_stake(period.stake_per_combo):
        raise ValueError(
            f"stake_per_combo 须为 ¥2 偶数整数元，收到 {period.stake_per_combo}"
        )
    regime, eff_ratio_opt = evaluate_pool_regime(
        period.total_pool_sales_yuan,
        period.rollover_yuan,
        bonus_yuan=period.bonus_yuan,
        rollover_threshold=period.rollover_wakeup_threshold,
        base_ratio=period.base_prize_pool_ratio,
    )
    eff_return_ratio = eff_ratio_opt if eff_ratio_opt is not None else 0.0
    if regime != "active":
        return _empty_pool_row(period, "dormant", eff_return_ratio)
    if period.budget_yuan < period.stake_per_combo:
        return _empty_pool_row(period, "active", eff_return_ratio)

    q_adj = _overdispersed_public_shares(
        period.public_shares,
        period.overdispersion_kappa,
        universe_size=period.universe_size,
    )
    from goalx_backend.betting.pool_strategy import (  # noqa: PLC0415
        POOL_UNIT_BASE_CAP,
        expected_diluted_tier_payout,
    )

    n_public_tickets = period.total_pool_sales_yuan / float(BASE_TICKET_YUAN)
    max_combos = int(period.budget_yuan // period.stake_per_combo)
    my_units = max(1, round(period.stake_per_combo / float(BASE_TICKET_YUAN)))
    base_fund = (
        period.total_pool_sales_yuan * period.base_prize_pool_ratio
        + period.rollover_yuan
    )

    scored: list[tuple[float, int]] = []
    for idx, (p_true, q_share) in enumerate(zip(period.true_probs, q_adj, strict=True)):
        # 泊松分奖稀释 + 单注 ¥5M 基本奖金封顶 + 超 ¥10,000 扣 20% 税（无 Jensen 偏差）
        expected_net_if_hit = expected_diluted_tier_payout(
            n_public_tickets * q_share,
            my_units,
            base_fund,
            POOL_UNIT_BASE_CAP,
            fund_bonus=period.bonus_yuan,
            apply_tax=True,
        )
        ev_yuan = p_true * expected_net_if_hit - period.stake_per_combo
        if ev_yuan > 0.0:
            scored.append((ev_yuan, idx))
    scored.sort(reverse=True)
    selected = [idx for _, idx in scored[:max_combos]]
    stake = round(len(selected) * period.stake_per_combo, 2)

    gross_prize = 0.0
    if (
        period.winning_combo_index is not None
        and period.winning_combo_index in selected
    ):
        win_idx = period.winning_combo_index
        denom = n_public_tickets * q_adj[win_idx] + my_units
        base_unit = min(POOL_UNIT_BASE_CAP, base_fund / denom)
        bonus_unit = period.bonus_yuan / denom if period.bonus_yuan > 0.0 else 0.0
        gross_prize = round(my_units * (base_unit + bonus_unit), 2)
    tax, net_prize = tax_on_prize(gross_prize)
    bet = (
        TaxedBet(
            game=period.game,
            period=period.period_id,
            status="won" if gross_prize > 0.0 else "lost",
            stake=stake,
            prize=gross_prize,
            period_date=period.business_date,
        )
        if stake > 0.0
        else None
    )
    return (
        {
            "period_id": period.period_id,
            "game": period.game,
            "status": "active",
            "effective_return_ratio": round(eff_return_ratio, 4),
            "selected_combos": selected,
            "stake_yuan": stake,
            "prize_gross_yuan": gross_prize,
            "tax_yuan": tax,
            "net_after_tax_yuan": round(net_prize - stake, 2),
        },
        bet,
    )


def confirm_pool_rollover_conditional_wakeup(
    periods: Sequence[HistoricalPoolPeriod],
    *,
    explore_periods: Sequence[HistoricalPoolPeriod] = (),
    threshold: PreRegisteredThreshold | None = None,
) -> dict[str, Any]:
    """报告 3：传统足彩高滚存/派奖期条件唤醒整票税后确认（经 ``after_tax_totals``）。"""
    if explore_periods and periods:
        if max(p.business_date for p in explore_periods) >= min(
            p.business_date for p in periods
        ):
            raise ValueError("奖池探索折与封存确认折日期重叠，违反严格时间隔离")
        if {p.period_id for p in explore_periods} & {p.period_id for p in periods}:
            raise ValueError("奖池探索折与封存确认折存在重叠 period_id")
    th = threshold or PreRegisteredThreshold()
    rows: list[dict[str, Any]] = []
    taxed_bets: list[TaxedBet] = []
    for period in periods:
        row, bet = _evaluate_pool_period(period)
        rows.append(row)
        if bet is not None:
            taxed_bets.append(bet)
    active_rows = [r for r in rows if r["status"] == "active"]
    dormant_rows = [r for r in rows if r["status"] == "dormant"]
    totals = after_tax_totals(taxed_bets)
    roi = (totals.net_after_tax / totals.stake) if totals.stake > 0.0 else 0.0
    verdict = _verdict_from_metrics(
        n_tickets=len(active_rows),
        after_tax_roi=roi,
        dead_zone_entries=0,
        threshold=th,
    )
    return {
        "arm": "pool_rollover_conditional_wakeup",
        "n_periods": len(periods),
        "dormant_periods": len(dormant_rows),
        "active_periods": len(active_rows),
        "stake_yuan": totals.stake,
        "prize_gross_yuan": totals.prize_gross,
        "tax_yuan": totals.tax,
        "net_after_tax_yuan": totals.net_after_tax,
        "after_tax_roi": round(roi, 4),
        "verdict": verdict,
        "periods": rows,
    }


def render_confirmation_markdown(suite: dict[str, Any]) -> str:
    """渲染三项整票税后确认报告的确定性 Markdown 摘要。"""
    lines = [
        "# GoalX 封存历史确认窗三项整票税后报告（Ticket 15）",
        "",
        (
            "| 策略臂 | 样本/期数 | 总注额(¥) | 税额(¥) | 税后净额(¥) "
            "| 税后ROI | 死区数 | 结论 |"
        ),
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for arm in suite["reports"]:
        n = arm.get("admitted_tickets", arm.get("active_periods", 0))
        dz = arm.get("dead_zone_entries", 0)
        lines.append(
            f"| `{arm['arm']}` | {n} | {arm['stake_yuan']:,.2f} | "
            f"{arm['tax_yuan']:,.2f} | {arm['net_after_tax_yuan']:,.2f} | "
            f"{arm['after_tax_roi'] * 100:+.2f}% | {dz} | **{arm['verdict']}** |"
        )
    lines.append("")
    lines.append(f"总体晋升臂：{suite['promoted_arms'] or '无'}")
    lines.append(f"总体淘汰臂：{suite['rejected_arms'] or '无'}")
    return "\n".join(lines) + "\n"


def run_sealed_confirmation_suite(  # noqa: PLR0913 聚合入口直收三臂封存集与参数
    *,
    hhad_confirm: Sequence[HistoricalTicketRow],
    kelly_confirm: Sequence[HistoricalTicketRow],
    pool_periods: Sequence[HistoricalPoolPeriod],
    hhad_explore: Sequence[HistoricalTicketRow] = (),
    kelly_explore: Sequence[HistoricalTicketRow] = (),
    bankroll: float = 50_000.0,
    k: float = DEFAULT_K_CONSERVATIVE,
    threshold: PreRegisteredThreshold | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """一次运行三项封存历史确认报告并输出晋升/淘汰裁决。"""
    r1 = confirm_hhad_cross_line_and_2leg(
        hhad_confirm, explore_rows=hhad_explore, k=k, threshold=threshold
    )
    r2 = confirm_ev_lower_tax_free_kelly(
        kelly_confirm,
        bankroll=bankroll,
        k=k,
        explore_rows=kelly_explore,
        threshold=threshold,
    )
    r3 = confirm_pool_rollover_conditional_wakeup(pool_periods, threshold=threshold)
    reports = [r1, r2, r3]
    suite: dict[str, Any] = {
        "schema_version": "pricing-confirmation-v1",
        "k_conservative": k,
        "reports": reports,
        "promoted_arms": [],
        "purpose": "development_only",
        "rejected_arms": [r["arm"] for r in reports if r["verdict"] == "reject"],
        "insufficient_arms": [
            r["arm"] for r in reports if r["verdict"] == "insufficient_evidence"
        ],
    }
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "pricing-confirmation-v1.json").write_text(
            json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output_dir / "pricing-confirmation-v1.md").write_text(
            render_confirmation_markdown(suite), encoding="utf-8"
        )
    return suite
