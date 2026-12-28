"""OOF calibration by immutable cell and a separate known-truth simulation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import Design, Phase, Trial
from goalx_backend.modelling.calibrated import MODEL, Bucket, Cell, Estimate

_MIN_MATCHES = 100
_MIN_WEEKS = 30
_MIN_REPLICATES = 500
_MAX_SIGMA = 0.5
type Delta = tuple[float, float, float, float]


@dataclass(frozen=True)
class Observation:
    """One chosen projection, market snapshot and out-of-fold shock vector."""

    trial: Trial
    fitted_until: datetime
    group: Bucket
    policy: str
    model: str
    probability: float
    hit: bool
    delta: Delta


@dataclass(frozen=True)
class Reliability:
    """Realized frequency and cluster interval. These do not identify latent p."""

    events: int
    weeks: int
    observed: float
    predicted: float
    interval: tuple[float, float] | None
    slope: float | None
    candidate: Cell | None


@dataclass(frozen=True)
class Window:
    """Freeze before applying the version to a subsequent period."""

    design: Design
    access: Access
    origin: str
    version: str
    available: datetime
    expires: datetime


def measure(rows: Sequence[Observation], window: Window) -> Reliability:
    """No cross-cell borrowing or automatic live certification."""
    window.design.authorize(
        [r.trial for r in rows],
        window.access,
        window.origin,
        Phase.CALIBRATION,
        window.available,
    )
    first = rows[0]
    if (
        len({r.trial.key.sid for r in rows}) != len(rows)
        or window.expires <= window.available
    ):
        raise ValueError("repeated event or invalid validity interval")
    if any(
        r.group != first.group
        or r.policy != first.policy
        or r.model != MODEL
        or r.group.market != r.trial.key.market
        or not 0 < r.probability < 1
        or not r.fitted_until < r.trial.key.cut
        or not all(map(math.isfinite, r.delta))
        for r in rows
    ):
        raise ValueError("invalid or in-sample calibration observation")
    x = np.array([r.probability for r in rows])
    y = np.array([r.hit for r in rows], dtype=float)
    weeks = [r.trial.key.cut.isocalendar()[:2] for r in rows]
    dates = sorted(set(weeks))
    mean, gap = float(x.mean()), float((y - x).mean())
    obs = float(y.mean())
    if len(dates) < _MIN_WEEKS or len(rows) < _MIN_MATCHES:
        return Reliability(len(rows), len(dates), obs, mean, None, None, None)
    index = {w: i for i, w in enumerate(dates)}
    ids = [index[w] for w in weeks]
    totals = np.bincount(ids, weights=y - x)
    counts = np.bincount(ids)
    rng = np.random.default_rng(120928)
    draws = rng.integers(len(dates), size=(2000, len(dates)))
    samples = totals[draws].sum(axis=1) / counts[draws].sum(axis=1)
    lo, hi = np.quantile(samples, [0.025, 0.975])
    slope = (
        float((x - mean) @ (y - obs) / np.sum((x - mean) ** 2))
        if np.ptp(x) > 0
        else None
    )
    floor = abs(gap) + float(samples.std(ddof=1))
    candidate = Cell(
        window.version,
        MODEL,
        first.policy,
        first.group,
        window.available,
        window.expires,
        floor,
        _shocks(rows),
        validated=False,
    )
    return Reliability(
        len(rows), len(dates), obs, mean, (float(lo), float(hi)), slope, candidate
    )


def _shocks(rows: Sequence[Observation]) -> tuple[Delta, ...]:
    covariance = np.cov(np.asarray([r.delta for r in rows]), rowvar=False)
    values, basis = np.linalg.eigh(covariance)
    return tuple(
        (float(a), float(b), float(c), float(d))
        for a, b, c, d in (basis * np.sqrt(np.maximum(0, values))).T
    )


def coverage(samples: Sequence[tuple[Estimate, float]]) -> dict[str, float]:
    """Require repeated known latent probabilities. Reject observed 0/1 labels."""
    if len(samples) < _MIN_REPLICATES or any(
        not 0 < p < 1 or not 0 < e.sigma <= _MAX_SIGMA for e, p in samples
    ):
        raise ValueError("known interior probabilities required")
    return {
        "replicates": len(samples),
        "one_sigma": sum(abs(e.point - p) <= e.sigma for e, p in samples)
        / len(samples),
        "lower": sum(e.lower <= p for e, p in samples) / len(samples),
    }
