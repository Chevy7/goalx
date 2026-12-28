"""
Match-disjoint capacity, dependence components and design-only power.

Counts are structural bounds. They never authorize access to outcomes.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import NormalDist

import numpy as np
from scipy.optimize import LinearConstraint, milp
from scipy.sparse import csc_matrix

type Edge = tuple[str, str]
MAX_EXACT = 16


def disjoint(edges: Iterable[Edge]) -> int:
    """
    One binary variable per undirected edge, capacity one per real fixture.

    This is a general graph, not a bipartite matching. Require a proven optimum.
    """
    pairs = sorted({(min(i, j), max(i, j)) for i, j in edges})
    if not pairs:
        return 0
    vertices: dict[str, int] = {}
    rows: list[int] = []
    for i, j in pairs:
        if i == j or not i or not j:
            raise ValueError("missing or repeated fixture in pair")
        for v in (i, j):
            rows.append(vertices.setdefault(v, len(vertices)))
    n = len(pairs)
    matrix = csc_matrix(
        (np.ones(2 * n), rows, np.arange(0, 2 * n + 1, 2)), shape=(len(vertices), n)
    )
    result = milp(
        -np.ones(n),
        integrality=1,
        constraints=LinearConstraint(matrix, 0, 1),
        options={"time_limit": 10.0, "mip_rel_gap": 0.0},
    )
    if not result.success or result.mip_gap != 0:
        raise ValueError("unresolved matching, do not report capacity")
    return round(-float(result.fun))


def effective(weights: Iterable[float]) -> float | None:
    """Concentration only. The empty strategy has no effective-week estimate."""
    w = list(weights)
    if any(i < 0 or not math.isfinite(i) for i in w):
        raise ValueError("invalid exposure")
    return sum(w) ** 2 / sum(x * x for x in w) if any(w) else None


@dataclass(frozen=True)
class Exposure:
    """One physical ticket with all known dependence keys, never a quote count."""

    day: date
    events: tuple[str, ...]
    tax_group: str
    stake: float
    campaign: str | None = None

    @property
    def week(self) -> str:
        """Beijing business day ISO week, including ISO year."""
        return self.day.strftime("%G-W%V")

    def __post_init__(self) -> None:
        """Keep missing days out of the non-empty exposure set."""
        if (
            not self.events
            or not all(self.events)
            or len(set(self.events)) != len(self.events)
            or not self.tax_group
            or self.stake <= 0
            or not math.isfinite(self.stake)
        ):
            raise ValueError("incomplete exposure")


def clusters(
    tickets: Sequence[Exposure], *, weeks_per_block: int = 1
) -> list[list[int]]:
    """Connected components of calendar blocks, shared fixtures, taxes and campaigns."""
    if weeks_per_block < 1:
        raise ValueError("invalid block size")
    parent = list(range(len(tickets)))
    seen: dict[tuple[str, str], int] = {}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, t in enumerate(tickets):
        block = (t.day.toordinal() - 1) // (7 * weeks_per_block)
        keys = [
            ("period", str(block)),
            ("tax", t.tax_group),
            *(("event", e) for e in t.events),
        ]
        if t.campaign:
            keys.append(("campaign", t.campaign))
        for key in keys:
            parent[root(i)] = root(seen.setdefault(key, i))
    out: dict[int, list[int]] = defaultdict(list)
    for i in range(len(tickets)):
        out[root(i)].append(i)
    return list(out.values())


def exposure_summary(
    tickets: Sequence[Exposure], calendar: Sequence[str]
) -> dict[str, object]:
    """Report actual exposure and sensitivity at two calendar block lengths."""
    by_week = Counter(t.week for t in tickets)
    stakes: dict[str, float] = defaultdict(float)
    for t in tickets:
        stakes[t.week] += t.stake
    if by_week.keys() - set(calendar) or len(calendar) != len(set(calendar)):
        raise ValueError("invalid denominator")
    groups = clusters(tickets)
    maximum = max((sum(tickets[i].stake for i in group) for group in groups), default=0)
    return {
        "tickets": len(tickets),
        "fixtures": len({e for t in tickets for e in t.events}),
        "days": len({t.day for t in tickets}),
        "weeks": len(by_week),
        "clusters": len(groups),
        "two_week_clusters": len(clusters(tickets, weeks_per_block=2)),
        "largest_stake_fraction": maximum / sum(stakes.values()) if tickets else None,
        "ticket_weighted_weeks": effective(by_week.values()),
        "stake_weighted_weeks": effective(stakes.values()),
        "calendar": {w: (by_week[w], stakes[w]) for w in calendar},
    }


@dataclass(frozen=True)
class Power:
    """Finite null tail and power at an explicitly assumed alternative."""

    patterns: int
    critical_cents: int | None
    size: float
    power: float
    minimum_edge: float | None


def _tails(cents: Sequence[int], edge: float) -> dict[int, float]:
    distribution: dict[int, float] = {0: 1.0}
    for prize in cents:
        p = 200 * (1 + edge) / prize
        if not 0 <= p <= 1 + 1e-12:
            raise ValueError("infeasible probability")
        p = min(p, 1.0)
        new: dict[int, float] = defaultdict(float)
        for old, mass in distribution.items():
            new[old] += mass * (1 - p)
            new[old + prize] += mass * p
        distribution = new
    return distribution


def exact_power(
    prizes: Sequence[Decimal],
    *,
    edge: float = 0.03,
    alpha: float = 0.05,
    target: float = 0.80,
) -> Power:
    """
    Nonrandomized upper test for distinct independent ¥2 tickets before costs.

    The input is a list of settled *possible* base payouts, not realized returns.
    Equal totals are indivisible. Infeasible alternatives are never clipped.
    """
    if not (
        0 < len(prizes) <= MAX_EXACT
        and 0 < alpha < target < 1
        and math.isfinite(edge)
        and edge > 0
    ):
        raise ValueError("invalid small-sample design")
    if any(
        not x.is_finite() or x <= Decimal("2") or x * 100 != int(x * 100)
        for x in prizes
    ):
        raise ValueError("require base-ticket payouts rounded to cents")
    cents = [int(x * 100) for x in prizes]
    null = _tails(cents, 0)
    size = 0.0
    critical = None
    for total in sorted(null, reverse=True):
        if size + null[total] > alpha:
            break
        size += null[total]
        critical = total

    def power_at(delta: float) -> float:
        return sum(
            mass
            for y, mass in _tails(cents, delta).items()
            if critical is not None and y >= critical
        )

    lo, hi = 0.0, min(cents) / 200 - 1
    minimum = None
    if power_at(hi) >= target:
        for _ in range(40):
            mid = (lo + hi) / 2
            if power_at(mid) >= target:
                hi = mid
            else:
                lo = mid
        minimum = hi
    return Power(2 ** len(cents), critical, size, power_at(edge), minimum)


def design_size(
    sd: float, effect: float, *, alpha: float = 0.05, power: float = 0.8
) -> int:
    """Normal approximation in units of independent clusters under one scenario."""
    if not (
        math.isfinite(sd)
        and sd > 0
        and math.isfinite(effect)
        and effect > 0
        and 0 < alpha < power < 1
    ):
        raise ValueError("invalid power assumptions")
    normal = NormalDist()
    return math.ceil(
        ((normal.inv_cdf(1 - alpha) + normal.inv_cdf(power)) * sd / effect) ** 2
    )
