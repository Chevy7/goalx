"""M1 distribution experiments. These refits cannot issue a selection or a ticket."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import least_squares
from scipy.special import gammaln

from goalx_backend.modelling.identification import MAX_TOTAL, MIN_RATE, Identification
from goalx_backend.modelling.pricing_kernel import PricingKernelResult
from goalx_backend.modelling.score_matrix import (
    MATRIX_SIZE,
    ScoreMatrix,
    overdispersed_matrix_from_lambdas,
)

type Family = Literal["shared", "skellam", "sarmanov", "overdispersed"]
type Array = NDArray[np.float64]
_N = np.arange(MATRIX_SIZE)
_LOG_FACTORIAL = gammaln(_N + 1)
_DECAY = np.exp(-_N)
_SHAPE = 40.0  # fixed light NB dispersion. Do not tune on the test season.


@dataclass(frozen=True)
class Alternative:
    """Diagnostic grid and largest mismatch to a source constraint."""

    matrix: ScoreMatrix
    worst_error: float


def _poisson(rate: float) -> Array:
    if rate == 0.0:
        return (_N == 0).astype(float)
    return np.exp(_N * np.log(rate) - rate - _LOG_FACTORIAL)


def _nb(rate: float) -> Array:
    p = _SHAPE / (_SHAPE + rate)
    weights = np.exp(
        gammaln(_N + _SHAPE)
        - gammaln(_SHAPE)
        - _LOG_FACTORIAL
        + _SHAPE * np.log(p)
        + _N * np.log1p(-p)
    )
    return weights / weights.sum()


def _joint(family: Family, h: float, a: float, dependence: float) -> Array:
    if family == "sarmanov":
        # Center on the actual truncated grid. Each marginal stays exactly NB.
        x, y = _nb(h), _nb(a)
        kernel = np.outer(_DECAY - x @ _DECAY, _DECAY - y @ _DECAY)
        return np.outer(x, y) * (1 + dependence * kernel)
    if family == "skellam":
        # Independent increments imply a Skellam difference and a Poisson
        # total. The OU constraints identify the total on the same grid.
        weights = np.outer(_poisson(h), _poisson(a))
    elif family == "shared":
        common = min(h, a) * dependence
        independent = np.outer(_poisson(h - common), _poisson(a - common))
        weights = np.zeros_like(independent)
        for n, p in enumerate(_poisson(common)):
            weights[n:, n:] += p * independent[: MATRIX_SIZE - n, : MATRIX_SIZE - n]
    else:
        raise ValueError("unknown score family")
    return weights / weights.sum()


def refit(
    base: PricingKernelResult,
    family: Family,
    *,
    prior_kappa: float = 0.0,
    prior_gamma_diag: float = 0.0,
    prior_weight: float = 0.15,
) -> Alternative | None:
    """Match exactly the same observed 1X2 components and AH/OU lines as DC."""
    fit = base.identification
    if not fit or not fit.converged or not fit.constraints:
        return None
    win = np.stack([c.payouts[0].ravel() for c in fit.constraints])
    push = np.stack([c.payouts[1].ravel() for c in fit.constraints])
    prices = np.asarray([c.price for c in fit.constraints])

    if family == "overdispersed":
        return _refit_overdispersed(
            fit,
            win,
            push,
            prices,
            prior_kappa=prior_kappa,
            prior_gamma_diag=prior_gamma_diag,
            prior_weight=prior_weight,
        )

    def residual(params: Array) -> Array:
        h, a = params[:2]
        g = _joint(family, h, a, 0.0 if family == "skellam" else params[-1]).ravel()
        return win @ g / np.maximum(1.0 - push @ g, 1e-12) - prices

    lower = [MIN_RATE, MIN_RATE]
    upper = [MAX_TOTAL, MAX_TOTAL]
    start = [fit.home, fit.away]
    if family != "skellam":
        lower.append(0.0 if family == "shared" else -0.99)
        upper.append(0.99)
        start.append(0.02)
    result = least_squares(
        residual, np.clip(start, lower, upper), bounds=(lower, upper), max_nfev=60
    )
    if not result.success or not np.all(np.isfinite(result.fun)):
        return None
    h, a = result.x[:2]
    grid = _joint(family, h, a, 0.0 if family == "skellam" else result.x[-1])
    matrix = ScoreMatrix(
        tuple(tuple(float(c) for c in r) for r in grid),
        lam_home=float(h),
        lam_away=float(a),
    )
    return Alternative(matrix, float(np.abs(result.fun).max()))


def _refit_overdispersed(
    fit: Identification,
    win: Array,
    push: Array,
    prices: Array,
    *,
    prior_kappa: float,
    prior_gamma_diag: float,
    prior_weight: float,
) -> Alternative | None:
    pw = max(0.0, float(prior_weight))
    sqrt_pw = float(np.sqrt(pw))
    pk = max(0.0, float(prior_kappa))
    pg = max(0.0, float(prior_gamma_diag))
    rho_fixed = float(fit.rho)

    def _safe_grid(h: float, a: float, kappa: float, g_diag: float) -> Array:
        # Clamp rho inside the feasible DC domain for candidate (h, a)
        r_lo = max(-0.25, -0.99 / max(h, 1e-9), -0.99 / max(a, 1e-9))
        r_hi = min(0.25, 0.99 / max(h * a, 1e-9))
        r_clamped = min(r_hi, max(r_lo, rho_fixed)) if r_lo < r_hi else 0.0
        return np.asarray(
            overdispersed_matrix_from_lambdas(
                h, a, rho=r_clamped, overdispersion=kappa, gamma_diag=g_diag
            )
        )

    def residual(params: Array) -> Array:
        h, a, kappa, g_diag = (
            float(params[0]),
            float(params[1]),
            float(params[2]),
            float(params[3]),
        )
        g = _safe_grid(h, a, kappa, g_diag).ravel()
        mkt_err = win @ g / np.maximum(1.0 - push @ g, 1e-12) - prices
        if pw <= 0.0:
            return mkt_err
        reg = np.array([sqrt_pw * (kappa - pk), sqrt_pw * (g_diag - pg)])
        return np.concatenate((mkt_err, reg))

    lower = [MIN_RATE, MIN_RATE, 0.0, 0.0]
    upper = [MAX_TOTAL, MAX_TOTAL, 0.8, 0.8]
    start = [fit.home, fit.away, pk, pg]
    result = least_squares(
        residual, np.clip(start, lower, upper), bounds=(lower, upper), max_nfev=80
    )
    if not result.success or not np.all(np.isfinite(result.fun)):
        return None
    h, a, kappa, g_diag = (float(v) for v in result.x)
    grid_arr = _safe_grid(h, a, kappa, g_diag)
    g_flat = grid_arr.ravel()
    worst = float(
        np.abs(win @ g_flat / np.maximum(1.0 - push @ g_flat, 1e-12) - prices).max()
    )
    matrix = ScoreMatrix(
        tuple(tuple(float(c) for c in r) for r in grid_arr),
        lam_home=h,
        lam_away=a,
    )
    return Alternative(matrix, worst)
