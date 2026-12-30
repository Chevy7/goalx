"""
Offline paired development-set comparator for Ticket 08 / G4 sign-off.

Compares ``strict_dual_positive`` (production/paper default) against
``bounded_friction`` (near-fair companion allowed only when joint after-tax
``EV_lower >= min_joint_ev_lower > 0``) on the exact same development menus.

Strictly guarded by ``research_ledger.Access.require_development`` and blocks
``Phase.SEALED`` / ``Phase.FORWARD``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from goalx_backend.betting.pricing_gate import (
    DEFAULT_BOUNDED_FRICTION_EPSILON_MAX,
    DEFAULT_BOUNDED_FRICTION_MIN_JOINT_EV,
    CompanionMode,
    CompanionPoolOption,
    CompanionPrimaryLeg,
    RankedCompanionLeg,
    rank_companion_legs,
)
from goalx_backend.betting.tax import JC_GAME, TaxedBet, after_tax_totals
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import Phase
from goalx_backend.modelling.pricing_kernel import DEFAULT_K_CONSERVATIVE


@dataclass(frozen=True)
class CompanionMenuDay:
    """Single development-set menu slice with one primary leg and candidate pool."""

    business_date: str
    primary: CompanionPrimaryLeg
    pool: tuple[CompanionPoolOption, ...]
    stake: float
    winning_fixture_ids: frozenset[int]
    entity_keys: tuple[str, ...]


@dataclass(frozen=True)
class DayComparisonRow:
    """Per-menu paired selection summary for both companion strategies."""

    business_date: str
    strict_companion_id: int | None
    bounded_companion_id: int | None
    strict_joint_ev_lower: float | None
    bounded_joint_ev_lower: float | None
    strict_after_tax_pnl: float
    bounded_after_tax_pnl: float


@dataclass(frozen=True)
class ModeSummary:
    """Aggregated development-set metrics for one companion leg strategy."""

    mode: CompanionMode
    tickets_n: int
    disjoint_leg_tickets_n: int
    effective_independent_weeks: int
    turnover_yuan: float
    gross_prize_yuan: float
    tax_yuan: float
    after_tax_net_yuan: float
    after_tax_roi: float
    empty_days_n: int


@dataclass(frozen=True)
class CompanionModeComparison:
    """Paired dev-set comparison table supporting G4 decision in Ticket 12."""

    strict: ModeSummary
    bounded: ModeSummary
    delta_tickets: int
    delta_disjoint_leg_tickets: int
    delta_effective_weeks: int
    delta_after_tax_net_yuan: float
    per_day: tuple[DayComparisonRow, ...]
    epsilon_max: float
    min_joint_ev_lower: float
    rho_stress: float
    k: float


def _iso_week_key(business_date: str) -> str:
    d = date.fromisoformat(business_date)
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def _max_disjoint_leg_tickets(ticket_legs: Sequence[tuple[int, int]]) -> int:
    """Greedy lower-bound count of fixture-disjoint 2-leg tickets."""
    used: set[int] = set()
    count = 0
    for leg_a, leg_b in ticket_legs:
        if leg_a in used or leg_b in used:
            continue
        used.add(leg_a)
        used.add(leg_b)
        count += 1
    return count


def _settle_top_pick(
    day: CompanionMenuDay, pick: RankedCompanionLeg
) -> tuple[TaxedBet, float]:
    won = (
        day.primary.fixture_id in day.winning_fixture_ids
        and pick.option.fixture_id in day.winning_fixture_ids
    )
    gross_prize = (
        round(day.stake * day.primary.odds * pick.option.odds, 2) if won else 0.0
    )
    tax_group = pick.joint_tax_group
    bet = TaxedBet(
        game=JC_GAME,
        period=tax_group,
        status="won" if won else "lost",
        stake=day.stake,
        prize=gross_prize,
        period_date=date.fromisoformat(tax_group),
    )
    return bet, gross_prize


def _summarize_mode(
    mode: CompanionMode,
    bets: Sequence[TaxedBet],
    weeks: set[str],
    ticket_legs: Sequence[tuple[int, int]],
    empty_days_n: int,
) -> ModeSummary:
    totals = after_tax_totals(bets)
    roi = (totals.net_after_tax / totals.stake) if totals.stake > 0.0 else 0.0
    return ModeSummary(
        mode=mode,
        tickets_n=totals.settled_n,
        disjoint_leg_tickets_n=_max_disjoint_leg_tickets(ticket_legs),
        effective_independent_weeks=len(weeks),
        turnover_yuan=totals.stake,
        gross_prize_yuan=totals.prize_gross,
        tax_yuan=totals.tax,
        after_tax_net_yuan=totals.net_after_tax,
        after_tax_roi=round(roi, 4),
        empty_days_n=empty_days_n,
    )


def compare_companion_modes(  # noqa: PLR0913 - explicit offline evaluation guards and parameters
    menus: Sequence[CompanionMenuDay],
    access: Access,
    *,
    origin: str,
    phase: Phase = Phase.DEVELOPMENT,
    epsilon_max: float = DEFAULT_BOUNDED_FRICTION_EPSILON_MAX,
    min_joint_ev_lower: float = DEFAULT_BOUNDED_FRICTION_MIN_JOINT_EV,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> CompanionModeComparison:
    """
    Evaluate ``strict_dual_positive`` vs ``bounded_friction`` on identical dev menus.

    Raises ``PermissionError`` immediately if ``phase >= Phase.SEALED`` or if any
    menu entity falls outside the registered touched development allow-list.
    """
    if phase >= Phase.SEALED:
        raise PermissionError("sealed and forward phases cannot be evaluated here")
    if not menus:
        raise ValueError("menus 不能为空")
    all_entities: list[str] = []
    for day in menus:
        if not day.entity_keys:
            raise ValueError(f"menu {day.business_date} 缺少 entity_keys 登记")
        all_entities.extend(day.entity_keys)
    access.require_development(all_entities, origin=origin)

    strict_bets: list[TaxedBet] = []
    bounded_bets: list[TaxedBet] = []
    strict_weeks: set[str] = set()
    bounded_weeks: set[str] = set()
    strict_legs: list[tuple[int, int]] = []
    bounded_legs: list[tuple[int, int]] = []
    strict_empty = 0
    bounded_empty = 0
    per_day: list[DayComparisonRow] = []

    for day in menus:
        week = _iso_week_key(day.business_date)
        strict_cands = rank_companion_legs(
            day.primary,
            list(day.pool),
            stake=day.stake,
            mode="paper",
            top_k=1,
            companion_mode="strict_dual_positive",
            rho_stress=rho_stress,
            k=k,
        )
        bounded_cands = rank_companion_legs(
            day.primary,
            list(day.pool),
            stake=day.stake,
            mode="paper",
            top_k=1,
            companion_mode="bounded_friction",
            epsilon_max=epsilon_max,
            min_joint_ev_lower=min_joint_ev_lower,
            rho_stress=rho_stress,
            k=k,
        )

        s_bet: TaxedBet | None = None
        if strict_cands:
            s_pick = strict_cands[0]
            s_bet, _ = _settle_top_pick(day, s_pick)
            strict_bets.append(s_bet)
            strict_weeks.add(week)
            strict_legs.append((day.primary.fixture_id, s_pick.option.fixture_id))
        else:
            s_pick = None
            strict_empty += 1

        b_bet: TaxedBet | None = None
        if bounded_cands:
            b_pick = bounded_cands[0]
            b_bet, _ = _settle_top_pick(day, b_pick)
            bounded_bets.append(b_bet)
            bounded_weeks.add(week)
            bounded_legs.append((day.primary.fixture_id, b_pick.option.fixture_id))
        else:
            b_pick = None
            bounded_empty += 1

        per_day.append(
            DayComparisonRow(
                business_date=day.business_date,
                strict_companion_id=(
                    s_pick.option.fixture_id if s_pick is not None else None
                ),
                bounded_companion_id=(
                    b_pick.option.fixture_id if b_pick is not None else None
                ),
                strict_joint_ev_lower=(
                    s_pick.joint_after_tax_ev_lower if s_pick is not None else None
                ),
                bounded_joint_ev_lower=(
                    b_pick.joint_after_tax_ev_lower if b_pick is not None else None
                ),
                strict_after_tax_pnl=(
                    after_tax_totals([s_bet]).net_after_tax
                    if s_bet is not None
                    else 0.0
                ),
                bounded_after_tax_pnl=(
                    after_tax_totals([b_bet]).net_after_tax
                    if b_bet is not None
                    else 0.0
                ),
            )
        )

    strict_summary = _summarize_mode(
        "strict_dual_positive", strict_bets, strict_weeks, strict_legs, strict_empty
    )
    bounded_summary = _summarize_mode(
        "bounded_friction", bounded_bets, bounded_weeks, bounded_legs, bounded_empty
    )
    return CompanionModeComparison(
        strict=strict_summary,
        bounded=bounded_summary,
        delta_tickets=bounded_summary.tickets_n - strict_summary.tickets_n,
        delta_disjoint_leg_tickets=(
            bounded_summary.disjoint_leg_tickets_n
            - strict_summary.disjoint_leg_tickets_n
        ),
        delta_effective_weeks=(
            bounded_summary.effective_independent_weeks
            - strict_summary.effective_independent_weeks
        ),
        delta_after_tax_net_yuan=round(
            bounded_summary.after_tax_net_yuan - strict_summary.after_tax_net_yuan, 2
        ),
        per_day=tuple(per_day),
        epsilon_max=epsilon_max,
        min_joint_ev_lower=min_joint_ev_lower,
        rho_stress=rho_stress,
        k=k,
    )


def format_comparison_table(comp: CompanionModeComparison) -> str:
    """Render Markdown table comparing both modes for Ticket 12 G4 sign-off."""
    s, b = comp.strict, comp.bounded
    lines = [
        "### G4 Companion Mode Paired Dev-Set Comparison",
        (
            f"Params: `epsilon_max={comp.epsilon_max}`, "
            f"`min_joint_ev_lower={comp.min_joint_ev_lower}`, "
            f"`rho_stress={comp.rho_stress}`, `k={comp.k}`"
        ),
        "",
        (
            "| Mode | Tickets | Disjoint-Leg Tickets | Effective ISO Weeks "
            "| Empty Days | Turnover (¥) | Tax (¥) | After-Tax Net (¥) "
            "| After-Tax ROI |"
        ),
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| `{s.mode}` | {s.tickets_n} | {s.disjoint_leg_tickets_n} | "
            f"{s.effective_independent_weeks} | {s.empty_days_n} | "
            f"{s.turnover_yuan:.2f} | {s.tax_yuan:.2f} | "
            f"{s.after_tax_net_yuan:.2f} | {s.after_tax_roi:.2%} |"
        ),
        (
            f"| `{b.mode}` | {b.tickets_n} | {b.disjoint_leg_tickets_n} | "
            f"{b.effective_independent_weeks} | {b.empty_days_n} | "
            f"{b.turnover_yuan:.2f} | {b.tax_yuan:.2f} | "
            f"{b.after_tax_net_yuan:.2f} | {b.after_tax_roi:.2%} |"
        ),
        (
            f"| Delta (bounded - strict) | {comp.delta_tickets:+d} | "
            f"{comp.delta_disjoint_leg_tickets:+d} | {comp.delta_effective_weeks:+d} | "
            f"{b.empty_days_n - s.empty_days_n:+d} | "
            f"{b.turnover_yuan - s.turnover_yuan:+.2f} | "
            f"{b.tax_yuan - s.tax_yuan:+.2f} | "
            f"{comp.delta_after_tax_net_yuan:+.2f} | "
            f"{b.after_tax_roi - s.after_tax_roi:+.2%} |"
        ),
    ]
    return "\n".join(lines)
