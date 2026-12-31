"""
Which projections of a Dixon-Coles fit are constrained by the quoted markets?

The fit is a witness, not evidence of uniqueness. For line markets we enclose
*all* solutions to per-market price inequalities on the fit domain. Search is
lazy and shared by selections. Unresolved cells widen bounds, never shrink them.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

import numpy as np

from goalx_backend.markets import CRS_EXACT_SCORES
from goalx_backend.modelling.score_matrix import MATRIX_SIZE, ScoreMatrix

MIN_RATE = 0.05
MAX_RHO = 0.25
MAX_KAPPA = 0.35
MAX_SPREAD = 4.5
MIN_TOTAL = 0.6
MAX_TOTAL = 7.0
FIT_DOMAIN = ((-MAX_SPREAD, MAX_SPREAD), (MIN_TOTAL, MAX_TOTAL), (-MAX_RHO, MAX_RHO))
# Sensitivity settings for development. No certification implied.
PROFILE = "dc-enclosure-v1"
_AGE_LIMIT_MINUTES = 30.0
_EPS = 1e-10
_MIN_RANK = 2
_H, _A = np.indices((MATRIX_SIZE, MATRIX_SIZE))
_DIFF = _H - _A
_DIFF_FLAT = _DIFF.ravel()
_CODES = np.where(_DIFF > 0, "h", np.where(_DIFF < 0, "a", "d"))
_K = np.arange(MATRIX_SIZE)
_FACTORIAL = np.array([math.factorial(i) for i in range(MATRIX_SIZE)])
_LOG_FACT = np.array([math.lgamma(i + 1) for i in range(MATRIX_SIZE)])
_LOG_FACT_2D = _LOG_FACT[:, None] + _LOG_FACT[None, :]
_TOTAL_2D = _H + _A
_DC_MASK_NEG = np.zeros((MATRIX_SIZE, MATRIX_SIZE), dtype=float)
_DC_MASK_NEG[0, 0] = -1.0
_DC_MASK_NEG[1, 1] = -1.0
_DC_MASK_POS = np.zeros((MATRIX_SIZE, MATRIX_SIZE), dtype=float)
_DC_MASK_POS[0, 1] = 1.0
_DC_MASK_POS[1, 0] = 1.0
type Market = Literal["had", "hhad", "ttg", "crs", "hafu"]


@dataclass(frozen=True)
class IdentificationPolicy:
    """Numeric policy, independent of any outcome or offered Jingcai price."""

    version: str = PROFILE
    max_age_minutes: float = _AGE_LIMIT_MINUTES
    tolerance: float = 0.012
    max_rmse: float = 0.04
    rank_tolerance: float = 1e-5
    max_condition: float = 1000.0
    max_width: float = 0.12
    tail_width: float = 0.06
    max_boxes: int = 32768

    def __post_init__(self) -> None:
        """Reject non-finite thresholds before constructing a search."""
        for n in (
            self.max_age_minutes,
            self.max_condition,
            self.tolerance,
            self.max_rmse,
            self.rank_tolerance,
            self.max_width,
            self.tail_width,
        ):
            if not math.isfinite(n) or n <= 0:
                raise ValueError("invalid identification thresholds")
        if not self.version or self.max_boxes < 0:
            raise ValueError("invalid identification profile")


@dataclass(frozen=True)
class MarketIdentifiabilityVerdict:
    """Projection-specific evidence, independent of stake and Jingcai price."""

    identifiable: bool
    reason: str
    rank: int
    condition: float | None
    p_feasible_min: float
    p_feasible_max: float
    constraints: int
    policy_version: str


@dataclass(frozen=True)
class Constraint:
    """One normalized component, per distinct market and line."""

    kind: Literal["home", "away", "ah", "ou"]
    line: float
    price: float

    @cached_property
    def payouts(self) -> tuple[np.ndarray, np.ndarray]:
        """Fraction of stake won and pushed on each ground-truth score."""
        if self.kind in {"home", "away"}:
            return (_DIFF > 0 if self.kind == "home" else _DIFF < 0).astype(
                float
            ), np.zeros_like(_DIFF)
        shift = 0.25 if round(self.line * 4) % 2 else 0.0
        margin = _DIFF + self.line if self.kind == "ah" else (_H + _A) - self.line
        parts = np.stack((margin - shift, margin + shift))
        return np.mean(parts > 0, axis=0), np.mean(parts == 0, axis=0)

    def implied(self, grid: np.ndarray) -> float:
        """Refund pushes when deriving a break-even probability."""
        won, pushed = self.payouts
        denom = 1.0 - float(np.sum(grid * pushed))
        return float(np.sum(grid * won)) / denom if denom > _EPS else math.nan


def _dc_coefficient(payoff: np.ndarray) -> float:
    return float(payoff[0, 1] + payoff[1, 0] - payoff[0, 0] - payoff[1, 1])


def _pmf(rates: np.ndarray) -> np.ndarray:
    weights = rates[:, None] ** _K / _FACTORIAL
    return weights / weights.sum(axis=1, keepdims=True)


def _mass_range(lo: np.ndarray, hi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # On [a,b] each unnormalised power is increasing. Divide by the
    # opposite endpoint sum to get an enclosure, including interior modes.
    a, b = lo[:, None] ** _K / _FACTORIAL, hi[:, None] ** _K / _FACTORIAL
    return a / b.sum(axis=1, keepdims=True), b / a.sum(axis=1, keepdims=True)


def _expectations(x: np.ndarray, payoff: np.ndarray, y: np.ndarray) -> np.ndarray:
    return np.einsum("ij,jk,ik->i", x, payoff, y)


def _log1p_over_x_arr(x: np.ndarray) -> np.ndarray:
    small = np.abs(x) < 1e-8  # noqa: PLR2004
    safe = np.where(small, 1.0, x)
    exact = np.log1p(x) / safe
    poly = 1.0 - x * (0.5 - x * (1.0 / 3.0 - 0.25 * x))
    return np.where(small, poly, exact)


def _nb_log_coeff(kappa: float) -> np.ndarray:
    max_total = 2 * (MATRIX_SIZE - 1)
    log_rising = np.zeros(max_total + 1, dtype=float)
    for k in range(1, max_total + 1):
        log_rising[k] = log_rising[k - 1] + math.log1p((k - 1) * kappa)
    return log_rising[_TOTAL_2D] - _LOG_FACT_2D


def _nb_unnorm_bounds(
    h: np.ndarray,
    a: np.ndarray,
    side: float,
    kappa: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Conservative cellwise bounds on unnormalized NB weights and DC terms."""
    h0 = h
    h1 = h + side
    a0 = a
    a1 = a + side
    s0 = h0 + a0
    s1 = h1 + a1
    log_c = _nb_log_coeff(kappa)
    log_base_min = -s1 * _log1p_over_x_arr(kappa * s1)
    log_base_max = -s0 * _log1p_over_x_arr(kappa * s0)
    log_denom_min = np.log1p(kappa * s0)
    log_denom_max = np.log1p(kappa * s1)
    log_h0 = np.log(h0)[:, None, None]
    log_h1 = np.log(h1)[:, None, None]
    log_a0 = np.log(a0)[:, None, None]
    log_a1 = np.log(a1)[:, None, None]
    w_lo = np.exp(
        log_base_min[:, None, None]
        + log_c[None, :, :]
        - log_denom_max[:, None, None] * _TOTAL_2D[None, :, :]
        + log_h0 * _H[None, :, :]
        + log_a0 * _A[None, :, :]
    )
    w_hi = np.exp(
        log_base_max[:, None, None]
        + log_c[None, :, :]
        - log_denom_min[:, None, None] * _TOTAL_2D[None, :, :]
        + log_h1 * _H[None, :, :]
        + log_a1 * _A[None, :, :]
    )
    n = len(h)
    d_lo = np.zeros((n, MATRIX_SIZE, MATRIX_SIZE), dtype=float)
    d_hi = np.zeros((n, MATRIX_SIZE, MATRIX_SIZE), dtype=float)
    # (0,0): -lam_h*lam_a*w, (1,1): -w  (non-positive)
    d_lo[:, 0, 0] = -w_hi[:, 0, 0] * h1 * a1
    d_hi[:, 0, 0] = -w_lo[:, 0, 0] * h0 * a0
    d_lo[:, 1, 1] = -w_hi[:, 1, 1]
    d_hi[:, 1, 1] = -w_lo[:, 1, 1]
    # (0,1): +lam_h*w, (1,0): +lam_a*w  (non-negative)
    d_lo[:, 0, 1] = w_lo[:, 0, 1] * h0
    d_hi[:, 0, 1] = w_hi[:, 0, 1] * h1
    d_lo[:, 1, 0] = w_lo[:, 1, 0] * a0
    d_hi[:, 1, 0] = w_hi[:, 1, 0] * a1
    return w_lo, w_hi, d_lo, d_hi


@dataclass(frozen=True)
class _Cells:
    h: np.ndarray
    a: np.ndarray
    side: float
    low: np.ndarray
    high: np.ndarray
    overdispersion: float = 0.0

    def bounds(self, mask: np.ndarray) -> tuple[float, float]:
        if self.overdispersion > 0.0:
            w_lo, w_hi, d_lo, d_hi = _nb_unnorm_bounds(
                self.h, self.a, self.side, self.overdispersion
            )
            r0 = self.low[:, None, None]
            r1 = self.high[:, None, None]
            rc00 = r0 * d_lo
            rc01 = r0 * d_hi
            rc10 = r1 * d_lo
            rc11 = r1 * d_hi
            dc_min = np.minimum(np.minimum(rc00, rc01), np.minimum(rc10, rc11))
            dc_max = np.maximum(np.maximum(rc00, rc01), np.maximum(rc10, rc11))
            u_lo = np.maximum(0.0, w_lo + dc_min)
            u_hi = np.maximum(0.0, w_hi + dc_max)
            comp = 1.0 - mask
            num_lo = np.einsum("ijk,jk->i", u_lo, mask)
            num_hi = np.einsum("ijk,jk->i", u_hi, mask)
            comp_lo = np.einsum("ijk,jk->i", u_lo, comp)
            comp_hi = np.einsum("ijk,jk->i", u_hi, comp)
            denom_lo = np.maximum(num_lo + comp_hi, _EPS)
            denom_hi = np.maximum(num_hi + comp_lo, _EPS)
            return (
                max(0.0, float((num_lo / denom_lo).min()) - _EPS),
                min(1.0, float((num_hi / denom_hi).max()) + _EPS),
            )
        # The four low-score corrections are a single scalar u times
        # (-1,+1,+1,-1). No DC normalization uncertainty remains.
        h0, h1 = _mass_range(self.h, self.h + self.side)
        a0, a1 = _mass_range(self.a, self.a + self.side)
        c = _dc_coefficient(mask)
        lower = _expectations(h0, mask, a0) + np.minimum(self.low * c, self.high * c)
        upper = _expectations(h1, mask, a1) + np.maximum(self.low * c, self.high * c)
        return max(0.0, float(lower.min()) - _EPS), min(1.0, float(upper.max()) + _EPS)

    def hafu_bounds(self, code: str, split: float) -> tuple[float, float]:
        # Same auxiliary half split as ScoreMatrix.hafu. Concentrate to
        # independent half-time score DIFF rather than an N^4 grid per cell.
        def half(alpha: float) -> tuple[np.ndarray, np.ndarray]:
            hs = _mass_range(self.h * alpha, (self.h + self.side) * alpha)
            aa = _mass_range(self.a * alpha, (self.a + self.side) * alpha)
            masks = np.eye(2 * MATRIX_SIZE - 1)[_DIFF_FLAT + MATRIX_SIZE - 1]

            def dist(h: np.ndarray, a: np.ndarray) -> np.ndarray:
                return np.einsum(
                    "ij,ik,jkl->il", h, a, masks.reshape(MATRIX_SIZE, MATRIX_SIZE, -1)
                )

            return dist(hs[0], aa[0]), dist(hs[1], aa[1])

        first, second = half(split), half(1.0 - split)
        diff = np.arange(1 - MATRIX_SIZE, MATRIX_SIZE)

        def result(x: np.ndarray) -> np.ndarray:
            return np.where(x > 0, "h", np.where(x < 0, "a", "d"))

        mask = (result(diff[:, None]) == code[0]) & (
            result(diff[:, None] + diff) == code[1]
        )
        low = _expectations(first[0], mask, second[0])
        high = _expectations(first[1], mask, second[1])
        return max(0.0, float(low.min()) - _EPS), min(1.0, float(high.max()) + _EPS)


def _prune(
    h: np.ndarray,
    a: np.ndarray,
    side: float,
    quotes: tuple[Constraint, ...],
    tol: float,
) -> _Cells:
    h0, h1 = _pmf(h), _pmf(h + side)
    a0, a1 = _pmf(a), _pmf(a + side)
    # u = rho * P(H=1) * P(A=1). Keep a superset even at a DC boundary.
    upper = MAX_RHO * h1[:, 1] * a1[:, 1] * np.exp(2 * side)
    lower = -upper
    keep = (
        (h + a <= MAX_TOTAL + _EPS)
        & (h + a + 2 * side >= MIN_TOTAL - _EPS)
        & (np.abs(h - a) <= MAX_SPREAD + side + _EPS)
    )
    for quote in quotes:
        wins, pushes = quote.payouts
        # win + price * push is monotone in each score. Truncated Poisson
        # has monotone likelihood ratio, so the extreme corners suffice.
        for sign in (1, -1):
            price = max(0.0, min(1.0, quote.price - sign * tol))
            payout = wins + price * pushes
            get_max = sign == 1
            x = h1 if get_max != (quote.kind == "away") else h0
            y = a1 if get_max == (quote.kind in {"away", "ou"}) else a0
            c = sign * _dc_coefficient(payout)
            rhs = sign * (price - _expectations(x, payout, y)) - _EPS
            if c > _EPS:
                lower = np.maximum(lower, rhs / c)
            elif c < -_EPS:
                upper = np.minimum(upper, rhs / c)
            else:
                keep &= rhs <= _EPS
    keep &= lower <= upper + _EPS
    return _Cells(h[keep], a[keep], side, lower[keep], upper[keep])


def _prune_nb(
    h: np.ndarray,
    a: np.ndarray,
    side: float,
    quotes: tuple[Constraint, ...],
    tol: float,
    kappa: float,
) -> _Cells:
    """Conservative pruning of rate boxes for fixed NB overdispersion ``kappa``."""
    keep = (
        (h + a <= MAX_TOTAL + _EPS)
        & (h + a + 2 * side >= MIN_TOTAL - _EPS)
        & (np.abs(h - a) <= MAX_SPREAD + side + _EPS)
    )
    h = h[keep]
    a = a[keep]
    if not len(h):
        return _Cells(h, a, side, np.empty(0), np.empty(0), overdispersion=kappa)
    w_lo, w_hi, d_lo, d_hi = _nb_unnorm_bounds(h, a, side, kappa)
    # Superset of valid DC rho values across the box [h, h+side] x [a, a+side].
    r_lo = np.maximum(
        -MAX_RHO,
        np.maximum(-0.99 / np.maximum(h, _EPS), -0.99 / np.maximum(a, _EPS)),
    )
    r_hi = np.minimum(MAX_RHO, 0.99 / np.maximum(h * a, _EPS))
    alive = r_lo <= r_hi + _EPS
    for quote in quotes:
        wins, pushes = quote.payouts
        for sign in (1, -1):
            price = max(0.0, min(1.0, quote.price - sign * tol))
            q_mat = sign * (price - (wins + price * pushes))
            q_pos = np.maximum(q_mat, 0.0)
            q_neg = np.minimum(q_mat, 0.0)
            base_lo = np.einsum("ijk,jk->i", w_lo, q_pos) + np.einsum(
                "ijk,jk->i", w_hi, q_neg
            )
            c_lo = np.einsum("ijk,jk->i", d_lo, q_pos) + np.einsum(
                "ijk,jk->i", d_hi, q_neg
            )
            c_hi = np.einsum("ijk,jk->i", d_hi, q_pos) + np.einsum(
                "ijk,jk->i", d_lo, q_neg
            )
            min_rc = np.minimum(
                np.minimum(r_lo * c_lo, r_lo * c_hi),
                np.minimum(r_hi * c_lo, r_hi * c_hi),
            )
            alive &= base_lo + min_rc <= _EPS
            pos_base = base_lo > _EPS
            # Strictly positive c: rho * c_hi <= -base_lo -> rho <= -base_lo/c_hi
            pos_c = pos_base & (c_lo > _EPS)
            r_hi = np.where(
                pos_c, np.minimum(r_hi, -base_lo / np.maximum(c_hi, _EPS)), r_hi
            )
            # Strictly negative c: rho * c_lo <= -base_lo -> rho >= -base_lo/c_lo
            neg_c = pos_base & (c_hi < -_EPS)
            r_lo = np.where(
                neg_c, np.maximum(r_lo, -base_lo / np.minimum(c_lo, -_EPS)), r_lo
            )
            alive &= r_lo <= r_hi + _EPS
    return _Cells(h[alive], a[alive], side, r_lo[alive], r_hi[alive], kappa)


def _target(market: Market, code: str, line: float | None) -> np.ndarray | None:
    if market in {"had", "hhad"} and code in ("h", "d", "a"):
        if market == "hhad" and (line is None or not float(line).is_integer()):
            return None
        diff = _DIFF + (line or 0.0)
        return {"h": diff > 0, "d": diff == 0, "a": diff < 0}[code].astype(float)
    if market == "ttg" and code in tuple(map(str, range(8))):
        return (np.minimum(_H + _A, 7) == int(code)).astype(float)
    if market == "crs":
        exact = np.zeros_like(_DIFF, dtype=bool)
        for h, a in CRS_EXACT_SCORES:
            exact[h, a] = True
            if code == f"{h}:{a}":
                return np.logical_and(np.equal(_H, h), np.equal(_A, a)).astype(float)
        if code in {"h_other", "d_other", "a_other"}:
            return ((code[0] == _CODES) & ~exact).astype(float)
    return None


def _finite_diff_row(
    fn: Callable[[np.ndarray], np.ndarray],
    x: np.ndarray,
    idx: int,
    delta: float,
    bounds: tuple[float, float] | None,
    p0: np.ndarray,
) -> np.ndarray:
    step = np.zeros_like(x)
    step[idx] = delta
    if bounds is not None and x[idx] - delta < bounds[0]:
        return (fn(x + step) - p0) / delta
    if bounds is not None and x[idx] + delta > bounds[1]:
        return (p0 - fn(x - step)) / delta
    return (fn(x + step) - fn(x - step)) / (2 * delta)


@dataclass(frozen=True)
class Identification:
    """One shared set of quote constraints per fixture and decision."""

    constraints: tuple[Constraint, ...]
    home: float
    away: float
    rho: float
    split: float | None
    rmse: float
    age: float
    converged: bool
    policy: IdentificationPolicy
    overdispersion: float = 0.0
    free_overdispersion: bool = False

    def _nb_jacobian_singular(self) -> np.ndarray:
        def nb_prices(x: np.ndarray) -> np.ndarray:
            kappa_val = float(x[3]) if self.free_overdispersion else self.overdispersion
            grid = np.asarray(
                ScoreMatrix.from_overdispersed(
                    float(x[0]),
                    float(x[1]),
                    rho=float(x[2]),
                    overdispersion=max(0.0, kappa_val),
                ).grid
            )
            return np.array([q.implied(grid) for q in self.constraints])

        x = (
            np.array((self.home, self.away, self.rho, self.overdispersion))
            if self.free_overdispersion
            else np.array((self.home, self.away, self.rho))
        )
        delta = 1e-6
        p0 = nb_prices(x)
        param_bounds: list[tuple[float, float] | None] = [
            None,
            None,
            (-MAX_RHO, MAX_RHO),
        ]
        if self.free_overdispersion:
            param_bounds.append((0.0, MAX_KAPPA))
        rows = [
            _finite_diff_row(nb_prices, x, idx, delta, bnd, p0)
            for idx, bnd in enumerate(param_bounds)
        ]
        return np.linalg.svd(np.array(rows), compute_uv=False)

    @cached_property
    def jacobian(self) -> tuple[int, float | None]:
        """Independent fair prices only. No third WDL probability or prior."""
        try:
            if self.overdispersion == 0.0 and not self.free_overdispersion:

                def prices(x: np.ndarray) -> np.ndarray:
                    grid = np.asarray(
                        ScoreMatrix.from_lambdas(x[0], x[1], rho=x[2]).grid
                    )
                    return np.array([q.implied(grid) for q in self.constraints])

                x = np.array((self.home, self.away, self.rho))
                delta = 1e-6
                j = np.array(
                    [
                        (prices(x + d) - prices(x - d)) / (2 * delta)
                        for d in np.eye(3) * delta
                    ]
                )
                singular = np.linalg.svd(j, compute_uv=False)
            else:
                singular = self._nb_jacobian_singular()
        except (ValueError, np.linalg.LinAlgError):
            return 0, None
        significant = singular[singular > self.policy.rank_tolerance]
        if not len(significant):
            return 0, None
        return len(significant), float(significant[0] / significant[-1])

    @cached_property
    def _errors(self) -> tuple[float, ...]:
        if self.overdispersion > 0.0:
            grid = np.asarray(
                ScoreMatrix.from_overdispersed(
                    self.home,
                    self.away,
                    rho=self.rho,
                    overdispersion=self.overdispersion,
                ).grid
            )
        else:
            grid = np.asarray(
                ScoreMatrix.from_lambdas(self.home, self.away, rho=self.rho).grid
            )
        return tuple(abs(q.price - q.implied(grid)) for q in self.constraints)

    @cached_property
    def _cells(self) -> _Cells | None:
        # 10 dyadic refinements to a rate resolution below 0.007.
        h = a = np.array([MIN_RATE])
        side = MAX_TOTAL - 2 * MIN_RATE
        remaining = self.policy.max_boxes
        cells = None
        for _ in range(10):
            remaining -= 4 * len(h)
            if remaining < 0:
                return None
            side /= 2
            hs = np.tile(h, 4) + np.repeat([0.0, 0.0, side, side], len(h))
            as_ = np.tile(a, 4) + np.repeat([0.0, side, 0.0, side], len(a))
            if self.overdispersion > 0.0:
                cells = _prune_nb(
                    hs,
                    as_,
                    side,
                    self.constraints,
                    self.policy.tolerance,
                    self.overdispersion,
                )
            else:
                cells = _prune(
                    hs,
                    as_,
                    side,
                    self.constraints,
                    self.policy.tolerance,
                )
            h, a = cells.h, cells.a
            if not len(h):
                return None
        return cells

    @cached_property
    def _failure(self) -> str | None:
        if not self.converged or not self.constraints:
            return "fit_unresolved"
        if self.age > self.policy.max_age_minutes:
            return "stale_constraint"
        if not math.isfinite(self.rmse) or self.rmse > self.policy.max_rmse:
            return "cross_market_conflict"
        if not all(
            math.isfinite(err) and err <= self.policy.tolerance for err in self._errors
        ):
            return "no_feasible_witness"
        rank, condition = self.jacobian
        if (
            rank < _MIN_RANK
            or condition is None
            or condition > self.policy.max_condition
        ):
            return "unidentifiable_for_market"
        return None

    def check(  # noqa: C901, PLR0911 - explicit abstention reasons
        self, market: Market, code: str, line: float | None = None
    ) -> MarketIdentifiabilityVerdict:
        """Conservative extrema, conditioned on the specified independent quote set."""
        rank, condition = self.jacobian

        def verdict(
            reason: str, low: float = 0.0, high: float = 1.0
        ) -> MarketIdentifiabilityVerdict:
            return MarketIdentifiabilityVerdict(
                reason == "identified",
                reason,
                rank,
                condition,
                low,
                high,
                len(self.constraints),
                self.policy.version,
            )

        if self._failure:
            return verdict(self._failure)
        prices = {q.kind: q.price for q in self.constraints}
        eu = "home" in prices and "away" in prices
        direction = eu or "ah" in prices
        totals = "ou" in prices
        if (not direction and market != "ttg") or (
            not totals and (not eu or market not in {"had", "hhad"})
        ):
            return verdict("unidentifiable_for_market")
        if (market == "hhad") != (line is not None):
            return verdict("invalid_line")
        mask = _target(market, code, line)
        if market == "hafu":
            if (
                self.split is None
                or len(code) != len("hd")
                or not set(code) <= {"h", "d", "a"}
            ):
                return verdict("half_anchor_missing")
        elif mask is None:
            return verdict("unsupported_selection")
        if market == "had" and eu:
            # H and A are direct constraints. D follows by closure.
            p = {
                "h": prices["home"],
                "a": prices["away"],
                "d": 1.0 - prices["home"] - prices["away"],
            }[code]
            radius = self.policy.tolerance * (2 if code == "d" else 1)
            low, high = max(0.0, p - radius), min(1.0, p + radius)
        elif self._cells is None:
            return verdict("search_unresolved")
        elif mask is not None:
            low, high = self._cells.bounds(mask)
        elif self.split is not None:
            low, high = self._cells.hafu_bounds(code, self.split)
        else:
            return verdict("half_anchor_missing")
        width = (
            self.policy.tail_width
            if market in {"crs", "hafu"}
            else self.policy.max_width
        )
        if not (0 <= low <= high <= 1):
            return verdict("search_unresolved")
        return verdict(
            "identified" if high - low <= width else "wide_interval", low, high
        )
