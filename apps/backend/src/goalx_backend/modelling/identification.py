"""
Which projections of a Dixon-Coles fit are constrained by the quoted markets?

The fit is a witness, not evidence of uniqueness. For line markets we enclose
*all* solutions to per-market price inequalities on the fit domain. Search is
lazy and shared by selections. Unresolved cells widen bounds, never shrink them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

import numpy as np

from goalx_backend.markets import CRS_EXACT_SCORES
from goalx_backend.modelling.score_matrix import MATRIX_SIZE, ScoreMatrix

MIN_RATE = 0.05
MAX_RHO = 0.25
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


@dataclass(frozen=True)
class _Cells:
    h: np.ndarray
    a: np.ndarray
    side: float
    low: np.ndarray
    high: np.ndarray

    def bounds(self, mask: np.ndarray) -> tuple[float, float]:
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

    @cached_property
    def jacobian(self) -> tuple[int, float | None]:
        """Independent fair prices only. No third WDL probability or prior."""

        def prices(x: np.ndarray) -> np.ndarray:
            grid = np.asarray(ScoreMatrix.from_lambdas(x[0], x[1], rho=x[2]).grid)
            return np.array([q.implied(grid) for q in self.constraints])

        x = np.array((self.home, self.away, self.rho))
        delta = 1e-6
        try:
            j = np.array(
                [
                    (prices(x + d) - prices(x - d)) / (2 * delta)
                    for d in np.eye(3) * delta
                ]
            )
            singular = np.linalg.svd(j, compute_uv=False)
        except (ValueError, np.linalg.LinAlgError):
            return 0, None
        significant = singular[singular > self.policy.rank_tolerance]
        if not len(significant):
            return 0, None
        return len(significant), float(significant[0] / significant[-1])

    @cached_property
    def _errors(self) -> tuple[float, ...]:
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
            cells = _prune(
                np.tile(h, 4) + np.repeat([0.0, 0.0, side, side], len(h)),
                np.tile(a, 4) + np.repeat([0.0, side, 0.0, side], len(a)),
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
