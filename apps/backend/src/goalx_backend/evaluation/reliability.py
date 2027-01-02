"""OOF calibration by immutable cell and a separate known-truth simulation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np

from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import Design, Phase, Trial
from goalx_backend.modelling.calibrated import (
    MODEL,
    Bucket,
    Cell,
    Estimate,
    parent_buckets,
)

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
    micro_sigma: float = 0.0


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
        or isinstance(r.micro_sigma, bool)
        or not math.isfinite(r.micro_sigma)
        or r.micro_sigma < 0.0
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
        baseline_micro_sigma=_rms_micro_sigma(rows),
    )
    return Reliability(
        len(rows), len(dates), obs, mean, (float(lo), float(hi)), slope, candidate
    )


def _rms_micro_sigma(rows: Sequence[Observation]) -> float:
    if not rows:
        return 0.0
    return float(np.sqrt(np.mean(np.square([r.micro_sigma for r in rows]))))


def _shocks(rows: Sequence[Observation]) -> tuple[Delta, ...]:
    covariance = np.cov(np.asarray([r.delta for r in rows]), rowvar=False)
    values, basis = np.linalg.eigh(covariance)
    return tuple(
        (float(a), float(b), float(c), float(d))
        for a, b, c, d in (basis * np.sqrt(np.maximum(0, values))).T
    )


def _fit_cell_for_pool(  # noqa: PLR0913 - explicit hierarchical fit spec
    rows: Sequence[Observation],
    *,
    bucket: Bucket,
    source_bucket: Bucket,
    shrinkage_level: int,
    version: str,
    policy: str,
    available: datetime,
    expires: datetime,
    validated: bool,
    min_matches: int,
    min_weeks: int,
) -> Cell | None:
    unique_sids = {r.trial.key.sid for r in rows}
    weeks = [r.trial.key.cut.isocalendar()[:2] for r in rows]
    dates = sorted(set(weeks))
    if len(unique_sids) < min_matches or len(dates) < min_weeks:
        return None
    x = np.array([r.probability for r in rows], dtype=float)
    y = np.array([r.hit for r in rows], dtype=float)
    mean = float(x.mean())
    obs = float(y.mean())
    gap = float((y - x).mean())
    index = {w: i for i, w in enumerate(dates)}
    ids = [index[w] for w in weeks]
    totals = np.bincount(ids, weights=y - x)
    counts = np.bincount(ids)
    rng = np.random.default_rng(120928)
    draws = rng.integers(len(dates), size=(2000, len(dates)))
    samples = totals[draws].sum(axis=1) / counts[draws].sum(axis=1)
    slope = (
        float((x - mean) @ (y - obs) / np.sum((x - mean) ** 2))
        if np.ptp(x) > 0
        else None
    )
    floor = min(_MAX_SIGMA, abs(gap) + float(samples.std(ddof=1)))
    shocks = _shocks(rows)
    return Cell(
        version=version,
        model=MODEL,
        policy=policy,
        bucket=bucket,
        available=available,
        expires=expires,
        floor=floor,
        shocks=shocks,
        validated=validated,
        shrinkage_level=shrinkage_level,
        source_bucket=source_bucket,
        support_matches=len(unique_sids),
        support_weeks=len(dates),
        insufficient_support=False,
        calibration_slope=slope,
        calibration_intercept=gap,
        baseline_micro_sigma=_rms_micro_sigma(rows),
    )


def fit_hierarchical_cells(  # noqa: C901, PLR0912, PLR0913
    rows: Sequence[Observation],
    *,
    version: str,
    policy: str,
    available: datetime,
    expires: datetime,
    min_matches: int = _MIN_MATCHES,
    min_weeks: int = _MIN_WEEKS,
    validated: bool = False,
) -> tuple[dict[Bucket, Cell], frozenset[Bucket]]:
    """
    Fit 5D calibration cells with bottom-up parent-bucket shrinkage.

    Caller must already have authorized every row against ``Design`` & ``Access``.
    Each observed 5D bucket checks its own independent match/week support first;
    if sparse, it walks ``parent_buckets(bucket)`` bottom-up (levels 1..4) and
    records ``shrinkage_level`` and ``source_bucket``. If even the top parent
    lacks support, the bucket is placed in ``insufficient_buckets``.
    """
    if not rows:
        return {}, frozenset()
    if expires <= available:
        raise ValueError("invalid validity interval")
    pools: dict[Bucket, list[Observation]] = {}
    observed_leaves: set[Bucket] = set()
    for row in rows:
        if (
            row.model != MODEL
            or row.policy != policy
            or not (0.0 < row.probability < 1.0)
            or not (row.fitted_until < row.trial.key.cut)
            or not all(map(math.isfinite, row.delta))
            or isinstance(row.micro_sigma, bool)
            or not math.isfinite(row.micro_sigma)
            or row.micro_sigma < 0.0
        ):
            raise ValueError("invalid or in-sample calibration observation")
        observed_leaves.add(row.group)
        for key in (row.group, *parent_buckets(row.group)):
            pools.setdefault(key, []).append(row)

    fitted: dict[Bucket, Cell] = {}
    insufficient: set[Bucket] = set()
    # Fit qualified parent pools once for reuse & direct parent lookup.
    parent_cache: dict[Bucket, Cell | None] = {}
    for leaf in sorted(
        observed_leaves,
        key=lambda b: (b.market, b.price_band, b.tier, b.horizon, b.dimensions),
    ):
        resolved: Cell | None = None
        for level, cand in enumerate((leaf, *parent_buckets(leaf))):
            pool = pools.get(cand)
            if not pool:
                continue
            if cand not in parent_cache:
                parent_cache[cand] = _fit_cell_for_pool(
                    pool,
                    bucket=cand,
                    source_bucket=cand,
                    shrinkage_level=0,
                    version=version,
                    policy=policy,
                    available=available,
                    expires=expires,
                    validated=validated,
                    min_matches=min_matches,
                    min_weeks=min_weeks,
                )
            base_cell = parent_cache[cand]
            if base_cell is not None:
                resolved = replace(
                    base_cell,
                    bucket=leaf,
                    shrinkage_level=level,
                    source_bucket=cand,
                )
                break
        if resolved is not None:
            fitted[leaf] = resolved
            # Also expose qualified ancestor pools directly for unseen sparse queries.
            src = resolved.source_bucket
            if src is not None and src in parent_cache:
                anc = parent_cache[src]
                if anc is not None:
                    fitted.setdefault(src, anc)
        else:
            insufficient.add(leaf)
            top = parent_buckets(leaf)[-1]
            insufficient.add(top)
    return fitted, frozenset(insufficient)


def measure_with_shrinkage(
    rows: Sequence[Observation],
    window: Window,
    *,
    min_matches: int = _MIN_MATCHES,
    min_weeks: int = _MIN_WEEKS,
    validated: bool = False,
) -> tuple[dict[Bucket, Cell], frozenset[Bucket]]:
    """Authorize development window and fit hierarchical 5D cells."""
    window.design.authorize(
        [r.trial for r in rows],
        window.access,
        window.origin,
        Phase.CALIBRATION,
        window.available,
    )
    if not rows:
        return {}, frozenset()
    return fit_hierarchical_cells(
        rows,
        version=window.version,
        policy=rows[0].policy,
        available=window.available,
        expires=window.expires,
        min_matches=min_matches,
        min_weeks=min_weeks,
        validated=validated,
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
