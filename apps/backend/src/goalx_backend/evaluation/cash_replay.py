"""
Research cash ledger.

Freeze a ticket before outcomes and reconcile one final
receipt per order. Amounts are yuan. One portfolio belongs to a single holder.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from goalx_backend import settlement
from goalx_backend.betting import decision, saleable, tax, ticket
from goalx_backend.betting.probes import AUTO_V2_PARAMS
from goalx_backend.data.sale_clock import BEIJING
from goalx_backend.data.selection import CanonicalSelectionValuation
from goalx_backend.evaluation.block_power import infer
from goalx_backend.evaluation.exposure import Exposure, exposure_summary
from goalx_backend.markets import BASE_TICKET_YUAN

_POOL = ("ttt14", "pick9")
_GOALS = (20000, 80000)


@dataclass(frozen=True)
class Receipt:
    """Final revision including fees even when the principal is returned."""

    order: str
    exposure: Exposure
    paid: date
    prize: float
    fee: float
    revision: str
    refund: bool = False
    valid_unpaid_at_transition: bool = False

    def __post_init__(self) -> None:
        """Reject open, malformed and unsupported amounts."""
        if (
            not self.order
            or not self.revision
            or self.paid < self.exposure.day
            or self.exposure.stake % BASE_TICKET_YUAN
            or any(
                x < 0 or not math.isfinite(x) or round(x, 2) != x
                for x in (self.prize, self.fee)
            )
            or (self.refund and self.prize)
        ):
            raise ValueError("invalid settled receipt")

    @property
    def regime(self) -> str:
        """The 2024 rule also covers qualifying outstanding tickets at transition."""
        if self.exposure.day >= tax.CURRENT_TAX_RULE.effective_from:
            return "current"
        return "transition" if self.valid_unpaid_at_transition else "counterfactual"

    @property
    def cost(self) -> float:
        """Refunds do not enter risk turnover."""
        return 0.0 if self.refund else self.exposure.stake


@dataclass(frozen=True)
class Order:
    """The lock contains no result, projected winners or closing price."""

    order: str
    risk: Exposure
    fee: float
    legs: tuple[settlement.LegSpec, ...]

    def grade(
        self, results: Mapping[int, settlement.ResultFacts], paid: date, revision: str
    ) -> Receipt:
        """Settle through the same ¥2 rounding, void handling and payout limits."""
        out = settlement.settle_fixed_bet(self.risk.stake, list(self.legs), results)
        if out.status not in ("won", "lost", "void"):
            raise ValueError("unresolved leg")
        return Receipt(
            self.order,
            self.risk,
            paid,
            out.payout if out.status == "won" else 0.0,
            self.fee,
            revision,
            refund=out.status == "void",
        )


def lock(
    order: str,
    items: Sequence[decision.Entry],
    cut: datetime,
    stake: float,
    exposure: ticket.Exposure,
    costs: ticket.Costs,
    policy: saleable.SalePolicy = saleable.STRICT,
) -> Order:
    """Keep the five clocks, individual and stressed joint edge and in-flight tax."""
    if not order or not math.isfinite(stake) or stake % BASE_TICKET_YUAN:
        raise ValueError("invalid stake")
    q = ticket.evaluate(items, cut, stake, exposure, costs=costs, policy=policy)
    if q.reasons:
        raise ValueError(",".join(q.reasons))
    legs = []
    for item in items:
        v = item.value
        if not isinstance(v, CanonicalSelectionValuation):
            raise ValueError("missing valuation")
        legs.append(
            settlement.LegSpec(
                fixture_id=v.fixture_id,
                market_code=v.market_code,
                selection_code=v.selection_code,
                goal_line=v.goal_line,
                locked_odds=v.quoted_odds,
            )
        )
    risk = Exposure(
        cut.astimezone(BEIJING).date(),
        tuple(str(leg.fixture_id) for leg in legs),
        f"{tax.JC_GAME}:{q.tax_group}",
        stake,
    )
    return Order(order, risk, q.fee_yuan, tuple(legs))


def _groups(rows: Sequence[Receipt]) -> tuple[list[dict[str, Any]], list[float]]:
    members: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        members[r.exposure.tax_group].append(i)
    periods = []
    values = [round(r.prize - r.cost - r.fee, 2) for r in rows]
    for name, idx in members.items():
        gross = round(sum(rows[i].prize for i in idx), 2)
        due, after = tax.tax_on_prize(gross)
        # Members move together in every resample. The tax debit appears once.
        last = max(idx, key=lambda i: rows[i].paid)
        values[last] = round(values[last] - due, 2)
        periods.append(
            {
                "group": name,
                "paid": rows[last].paid.isoformat(),
                "orders": len(idx),
                "prize": gross,
                "tax": due,
                "after_tax": after,
                "net": round(sum(values[i] for i in idx), 2),
            }
        )
    return sorted(periods, key=lambda x: (x["paid"], x["group"])), values


def _validate(rows: Sequence[Receipt], days: Sequence[date]) -> None:
    calendar = set(days)
    if len({r.order for r in rows}) != len(rows):
        raise ValueError("duplicate order or revision")
    if (
        len(calendar) != len(days)
        or not days
        or {r.exposure.day for r in rows} - calendar
    ):
        raise ValueError("missing scheduled day")
    budgets: dict[date, float] = defaultdict(float)
    positions = set()
    for r in rows:
        game, sep, period = r.exposure.tax_group.partition(":")
        if not sep or not period or game not in (tax.JC_GAME, *_POOL):
            raise ValueError("missing game or period")
        if game in _POOL:
            if (game, period) in positions:
                raise ValueError("aggregate own pool winners before dilution")
            positions.add((game, period))
            budgets[r.exposure.day] += r.exposure.stake
    if any(v > AUTO_V2_PARAMS.pool_daily_cap for v in budgets.values()):
        raise ValueError("daily pool limit")


def _history(
    rows: Sequence[Receipt], days: Sequence[date], values: Sequence[float]
) -> dict[str, Any]:
    realized: dict[date, float] = defaultdict(float)
    holds: dict[date, float] = defaultdict(float)
    releases: dict[date, float] = defaultdict(float)
    fees: dict[date, float] = defaultdict(float)
    paid_fees: dict[date, float] = defaultdict(float)
    for r, y in zip(rows, values, strict=True):
        fees[r.exposure.day] += r.fee
        paid_fees[r.paid] += r.fee
        # On a paid day the fee is included in realized net, after all purchases.
        realized[r.paid] += y
        holds[r.exposure.day] += r.exposure.stake
        releases[r.paid] += r.exposure.stake
    years = {day.year: 0.0 for day in days}
    running = peak = drawdown = locked = capital = required = outstanding_fees = 0.0
    twelve_months = {}
    window = 0.0
    dates = sorted(set(days) | realized.keys())
    left = 0
    for d in dates:
        years[d.year] = round(years.get(d.year, 0.0) + realized[d], 2)
        locked += holds[d]
        capital = max(capital, locked)
        outstanding_fees += fees[d]
        required = max(required, locked + outstanding_fees - running)
        outstanding_fees -= paid_fees[d]
        locked -= releases[d]
        running += realized[d]
        peak = max(peak, running)
        drawdown = max(drawdown, peak - running)
        # Trailing 12 calendar months, inclusive of the current day only.
        prev = d.replace(year=d.year - 1, day=1)
        cutoff = min(
            prev + timedelta(days=d.day - 1),
            (prev + timedelta(days=32)).replace(day=1) - timedelta(days=1),
        )
        window += realized[d]
        while dates[left] <= cutoff:
            window -= realized[dates[left]]
            left += 1
        if dates[0] <= cutoff + timedelta(days=1):
            twelve_months[d.isoformat()] = round(window, 2)
    return {
        "years": years,
        "worst_year": min(years, key=lambda y: years[y]),
        "loss_years": [y for y, n in years.items() if n < 0],
        "max_drawdown": round(drawdown, 2),
        "peak_locked": capital,
        "required_capital": round(required, 2),
        "rolling_12m": twelve_months,
    }


def _capacity(rows: Sequence[Receipt], net: float, turnover: float) -> dict[str, Any]:
    days = len({r.exposure.day for r in rows if r.cost})
    weeks = len({r.exposure.week for r in rows if r.cost})
    return {
        str(goal): (
            {
                "turnover": round(goal * turnover / net, 2),
                "days": math.ceil(goal * days / net),
                "exposure_weeks": math.ceil(goal * weeks / net),
            }
            if net > 0 and turnover > 0
            else None
        )
        for goal in _GOALS
    }


def _report(rows: Sequence[Receipt], days: Sequence[date]) -> dict[str, Any]:
    periods, values = _groups(rows)
    net = round(sum(values), 2)
    turnover = sum(t.cost for t in rows)
    tickets = [r.exposure for r in rows]
    calendar = sorted({d.strftime("%G-W%V") for d in days})
    empty = len(set(calendar) - {e.week for e in tickets})
    summary = exposure_summary([r.exposure for r in rows if r.cost], calendar)
    best = max(periods, key=lambda p: p["prize"], default=None)
    largest = max(rows, key=lambda r: r.prize, default=None)
    others = [r for r in rows if r is not largest]
    return {
        "scheduled_days": len(days),
        "selected_days": len({t.day for t in tickets}),
        "regimes": dict(Counter(r.regime for r in rows)),
        "ordered": len(rows),
        "decisions": len(
            {
                (r.exposure.tax_group, tuple(sorted(r.exposure.events)))
                for r in rows
                if r.cost
            }
        ),
        "refunds": sum(r.refund for r in rows),
        "fees": round(sum(r.fee for r in rows), 2),
        "turnover": turnover,
        "tax": round(sum(p["tax"] for p in periods), 2),
        "net": net,
        "tax_periods": periods,
        "exposure": summary,
        "inference": infer(
            tickets, values, empty_weeks=empty, costs=[r.cost for r in rows]
        ),
        "without_best_period": round(net - best["net"], 2)
        if best and best["prize"]
        else net,
        "without_best_ticket": round(sum(_groups(others)[1]), 2)
        if largest and largest.prize
        else net,
        "required_at_observed_roi": _capacity(rows, net, turnover),
        "acceptance_capacity": None,
        **_history(rows, days, values),
    }


def cashflow(rows: Sequence[Receipt], days: Sequence[date]) -> dict[str, Any]:
    """Report separate and combined pool groups and retain the lower net scenario."""
    _validate(rows, days)
    primary = _report(rows, days)
    if not any(r.exposure.tax_group.startswith("pick9:") for r in rows):
        return primary
    combined = [
        replace(
            r,
            exposure=replace(
                r.exposure,
                tax_group=r.exposure.tax_group.replace("pick9:", "ttt14:", 1),
            ),
        )
        for r in rows
    ]
    other = _report(combined, days)
    choose_combined = other["net"] < primary["net"]
    return {
        **(other if choose_combined else primary),
        "pool_grouping": "combined" if choose_combined else "separate",
        "pool_alternatives": {"combined": other, "separate": primary},
    }
