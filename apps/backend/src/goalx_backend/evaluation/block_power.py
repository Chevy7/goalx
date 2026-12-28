"""
Frozen cluster ratio estimator. Resample entire tax groups, campaigns and weeks.

Each supplied value is already the group's contribution after settlement and
friction. Repeating a block replicates the complete settled group in a new
period. The location-shift power curve is conditional on this mix of payoffs.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from numpy.typing import NDArray

from goalx_backend.evaluation.exposure import Exposure, clusters

MIN_CLUSTERS = 30
TARGET = 0.03
_REQUIRED = 0.8
_DRAWS = 4000
_TAIL = 0.025
_SEED = 120928
type Array = NDArray[np.float64]


def _draw(values: Array, rng: np.random.Generator) -> tuple[Array, Array]:
    totals = []
    n = len(values)
    for i in range(0, _DRAWS, 64):
        idx = rng.integers(0, n, size=(min(64, _DRAWS - i), n))
        totals.append(values[idx].sum(axis=1))
    cash, total = np.vstack(totals).T
    valid = total > 0
    return cash[valid], cash[valid] / total[valid]


def _interval(x: Array) -> tuple[float, float]:
    return float(np.quantile(x, _TAIL)), float(np.quantile(x, 1 - _TAIL))


def infer(
    rows: Sequence[Exposure],
    values: Sequence[float],
    *,
    empty_weeks: int = 0,
    effect: float = TARGET,
    weeks_per_block: int = 1,
    costs: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Return the observed ratio and conditional power. Empty blocks add no evidence."""
    if (
        len(rows) != len(values)
        or empty_weeks < 0
        or not all(map(math.isfinite, values))
        or not math.isfinite(effect)
        or effect <= 0
    ):
        raise ValueError("incomplete cluster input")
    stakes = costs if costs is not None else [t.stake for t in rows]
    if len(stakes) != len(rows) or any(x < 0 or not math.isfinite(x) for x in stakes):
        raise ValueError("invalid denominators")
    blocks = clusters(rows, weeks_per_block=weeks_per_block)
    active = sum(any(stakes[i] > 0 for i in b) for b in blocks)
    total = sum(stakes)
    point = sum(values) / total if total else None
    report: dict[str, Any] = {
        "estimate": point,
        "clusters": active,
        "interval": None,
        "cash_interval": None,
        "power": None,
        "mde": None,
        "size": None,
        "additional_clusters": None,
    }
    if active < MIN_CLUSTERS or point is None:
        return report
    groups = [(sum(values[i] for i in b), sum(stakes[i] for i in b)) for b in blocks]
    data = np.asarray(groups + [(0.0, 0.0)] * empty_weeks, dtype=float)
    rng = np.random.default_rng(_SEED)
    cash, ratio = _draw(data, rng)
    if np.ptp(ratio) < np.finfo(float).eps:
        return report
    # Different draws for critical value and simulation of null and shifted effects.
    _, sim = _draw(data, rng)
    errors = sim - point
    critical = float(-np.quantile(ratio - point, _TAIL))
    mde = max(0.0, critical - float(np.quantile(errors, 1 - _REQUIRED)))
    report.update(
        interval=_interval(ratio),
        cash_interval=_interval(cash),
        size=float(np.mean(errors > critical)),
        power=float(np.mean(errors + effect > critical)),
        mde=mde,
        additional_clusters=max(0, math.ceil(active * ((mde / effect) ** 2 - 1))),
        power_curve={
            str(e): float(np.mean(errors + e > critical))
            for e in (0.0, 0.01, effect, 0.05, 0.1)
        },
        draws=len(sim),
        effect=effect,
    )
    return report
