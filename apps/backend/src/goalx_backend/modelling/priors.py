"""
Frozen pre-G3 empirical-Bayes ``RhoPrior`` and ``KappaPrior`` registry (v4 Ex-C8).

All prior point estimates are frozen strictly before the sealed G3 holdout
confirmation window (``2026-07-01T00:00:00+00:00``) so production thin-line
and high-total fixtures receive non-zero ``(rho_0, kappa_0)`` regularization
without touching holdout data.
"""

from __future__ import annotations

from datetime import UTC, datetime

from goalx_backend.modelling.pricing_kernel import KappaPrior, RhoPrior

PRIOR_VERSION = "pre-g3-eb-v1"
DEFAULT_PRIOR_AVAILABLE_AT = datetime(2026, 7, 1, 0, 0, 0, tzinfo=UTC)

#: Total-goals expectation bands ``(lo_inclusive, hi_exclusive)``.
TAU_BANDS: tuple[tuple[float, float], ...] = (
    (0.0, 2.3),
    (2.3, 3.1),
    (3.1, 4.0),
    (4.0, 12.0),
)

# Frozen pre-G3 EB table: competition -> (rho_low, rho_mid, rho_high, rho_vhigh)
_LEAGUE_RHO_PRIORS: dict[str, tuple[float, float, float, float]] = {
    "英超": (-0.06, -0.05, -0.04, -0.03),
    "西甲": (-0.08, -0.06, -0.05, -0.03),
    "德甲": (-0.05, -0.04, -0.03, -0.02),
    "意甲": (-0.08, -0.07, -0.05, -0.03),
    "法甲": (-0.08, -0.06, -0.05, -0.03),
    "荷甲": (-0.04, -0.03, -0.02, -0.015),
    "葡超": (-0.07, -0.06, -0.04, -0.025),
    "日职": (-0.06, -0.05, -0.04, -0.025),
    "韩职": (-0.07, -0.06, -0.04, -0.025),
}
_DEFAULT_RHO_PRIOR = (-0.06, -0.05, -0.04, -0.025)

# Frozen pre-G3 Gamma-pace overdispersion kappa priors by total-goals band.
_LEAGUE_KAPPA_PRIORS: dict[str, tuple[float, float, float, float]] = {
    "英超": (0.018, 0.022, 0.030, 0.042),
    "西甲": (0.016, 0.020, 0.028, 0.040),
    "德甲": (0.022, 0.028, 0.036, 0.048),
    "意甲": (0.016, 0.020, 0.026, 0.038),
    "法甲": (0.018, 0.022, 0.030, 0.042),
    "荷甲": (0.024, 0.030, 0.040, 0.052),
    "葡超": (0.018, 0.024, 0.032, 0.044),
    "日职": (0.018, 0.022, 0.030, 0.040),
    "韩职": (0.018, 0.022, 0.028, 0.038),
}
_DEFAULT_KAPPA_PRIOR = (0.018, 0.022, 0.030, 0.042)


def _band_index(total: float) -> tuple[int, float, float]:
    clamped = max(0.0, min(11.99, float(total)))
    for idx, (lo, hi) in enumerate(TAU_BANDS):
        if lo <= clamped < hi:
            return idx, lo, hi
    return len(TAU_BANDS) - 1, TAU_BANDS[-1][0], TAU_BANDS[-1][1]


def get_rho_prior(
    league: str | None,
    total_goals: float,
    *,
    cutoff: datetime,
) -> RhoPrior | None:
    """Return frozen pre-G3 ``RhoPrior`` schedule for ``(league, total_goals)``."""
    cut_utc = cutoff.astimezone(UTC) if cutoff.tzinfo is not None else cutoff
    if cut_utc.tzinfo is None or cut_utc < DEFAULT_PRIOR_AVAILABLE_AT:
        return None
    key = (league or "").strip() or "default"
    idx, _, _ = _band_index(total_goals)
    vals = _LEAGUE_RHO_PRIORS.get(key, _DEFAULT_RHO_PRIOR)
    bands = tuple((lo, hi, vals[i]) for i, (lo, hi) in enumerate(TAU_BANDS))
    return RhoPrior(
        league=key,
        min_total=TAU_BANDS[0][0],
        max_total=TAU_BANDS[-1][1],
        rho=vals[idx],
        available_at=DEFAULT_PRIOR_AVAILABLE_AT,
        version=PRIOR_VERSION,
        bands=bands,
    )


def get_kappa_prior(
    league: str | None,
    total_goals: float,
    *,
    cutoff: datetime,
) -> KappaPrior | None:
    """Return frozen pre-G3 ``KappaPrior`` schedule for ``(league, total_goals)``."""
    cut_utc = cutoff.astimezone(UTC) if cutoff.tzinfo is not None else cutoff
    if cut_utc.tzinfo is None or cut_utc < DEFAULT_PRIOR_AVAILABLE_AT:
        return None
    key = (league or "").strip() or "default"
    idx, _, _ = _band_index(total_goals)
    vals = _LEAGUE_KAPPA_PRIORS.get(key, _DEFAULT_KAPPA_PRIOR)
    bands = tuple((lo, hi, vals[i]) for i, (lo, hi) in enumerate(TAU_BANDS))
    return KappaPrior(
        league=key,
        min_total=TAU_BANDS[0][0],
        max_total=TAU_BANDS[-1][1],
        kappa=vals[idx],
        available_at=DEFAULT_PRIOR_AVAILABLE_AT,
        version=PRIOR_VERSION,
        bands=bands,
    )


def resolve_priors(
    league: str | None,
    total_goals: float,
    *,
    cutoff: datetime,
) -> tuple[str, RhoPrior | None, KappaPrior | None]:
    """Resolve effective ``(league_key, RhoPrior, KappaPrior)`` for kernel solve."""
    key = (league or "").strip() or "default"
    rho_p = get_rho_prior(key, total_goals, cutoff=cutoff)
    kappa_p = get_kappa_prior(key, total_goals, cutoff=cutoff)
    return key, rho_p, kappa_p
