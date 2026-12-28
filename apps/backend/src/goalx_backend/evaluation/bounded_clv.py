"""
Sequential probability differences, with a declared support and error budget.

Howard et al. (2021), theorem 4, https://arxiv.org/pdf/1810.08240#page=14
Apply a union of linear sub-exponential boundaries to the running conditional
mean. The predictor at i is the previous running mean, initially the midpoint.
This confidence sequence is for diagnostics, never economic promotion.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import fmean

_LAMBDAS = (0.95, 0.8, 0.5, 0.25, 0.125, 0.0625, 0.03125, 0.015625)
_PSI = tuple((-math.log1p(-x) - x) / x for x in _LAMBDAS)


@dataclass(frozen=True)
class Observation:
    """One immutable decision in a preassigned shared-result batch."""

    version: str
    batch: int
    decision: str
    delta: float


@dataclass(frozen=True)
class Estimate:
    """Stored sufficient statistics for an ordered bounded sequence."""

    n: int
    mean: float
    squared_errors: float
    radius: float

    @property
    def lower(self) -> float:
        """Lower endpoint, retaining the full untruncated uncertainty."""
        return self.mean - self.radius


def radius(
    n: int, squared_errors: float, *, alpha: float, span: float, streams: int = 1
) -> float:
    """Two-sided Bonferroni over streams and a frozen finite lambda grid."""
    if (
        n <= 0
        or not 0 < alpha < 1
        or streams < 1
        or not math.isfinite(span)
        or span <= 0
        or not 0 <= squared_errors < math.inf
    ):
        raise ValueError("invalid support or cumulative sequence")
    error = math.log(2 * streams * len(_LAMBDAS) / alpha)
    return (
        min(
            span * error / lam + psi * squared_errors / span
            for lam, psi in zip(_LAMBDAS, _PSI, strict=True)
        )
        / n
    )


def trace(
    rows: Iterable[Observation],
    *,
    version: str,
    alpha: float,
    support: tuple[float, float] = (-1.0, 1.0),
    streams: int = 1,
) -> tuple[Estimate, ...]:
    """Replay ordered batches. Abstain on gaps, changed retries or bad support."""
    lo, hi = support
    if not version or not math.isfinite(hi - lo) or not lo < hi:
        return ()
    seen: dict[str, Observation] = {}
    batches: list[list[float]] = []
    for row in rows:
        if row.version != version or not row.decision or not lo <= row.delta <= hi:
            return ()
        if row.decision in seen:
            if seen[row.decision] != row:
                return ()
            continue
        seen[row.decision] = row
        if row.batch == len(batches) + 1:
            batches.append([])
        if row.batch != len(batches) or row.batch < 1:
            return ()
        batches[-1].append(row.delta)
    result: list[Estimate] = []
    err = total = 0.0
    predicted = (lo + hi) / 2
    for n, batch in enumerate(batches, start=1):
        value = fmean(batch)
        err += (value - predicted) ** 2
        total += value
        predicted = total / n
        result.append(
            Estimate(
                n,
                predicted,
                err,
                radius(n, err, alpha=alpha, span=hi - lo, streams=streams),
            )
        )
    return tuple(result)
