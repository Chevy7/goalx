"""Frozen out-of-fold uncertainty cells and one matrix projection for all markets."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from goalx_backend.modelling.identification import Market
from goalx_backend.modelling.pricing_kernel import (
    DEFAULT_K_CONSERVATIVE,
    PricingKernelResult,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix

MODEL = "m1-joint-v1"
_ODDS_CUTS = (1.8, 2.5, 4.0, 10.0)
_HOUR_CUTS = (2, 6, 12)


@dataclass(frozen=True)
class Bucket:
    """Predeclared discretization. Never select cells by realized error."""

    market: Market
    price_band: int
    tier: str
    horizon: int
    dimensions: tuple[str, ...]

    @classmethod
    def of(
        cls,
        market: Market,
        odds: float,
        tier: str,
        hours: float,
        dimensions: tuple[str, ...],
    ) -> Bucket:
        """Build identical training and serving keys."""
        return cls(
            market,
            sum(odds >= x for x in _ODDS_CUTS),
            tier,
            sum(hours >= x for x in _HOUR_CUTS),
            tuple(sorted(dimensions)),
        )


@dataclass(frozen=True)
class Cell:
    """OOF error floor and columns of the fitted parameter covariance square root."""

    version: str
    model: str
    policy: str
    bucket: Bucket
    available: datetime
    expires: datetime
    floor: float
    shocks: tuple[tuple[float, float, float, float], ...]
    validated: bool

    def applicable(self, bucket: Bucket, policy: str, cutoff: datetime) -> bool:
        """A missing or expired certification yields diagnostic probabilities only."""
        return (
            self.validated
            and self.model == MODEL
            and bool(self.version)
            and self.policy == policy
            and self.bucket == bucket
            and self.available.utcoffset() is not None
            and self.expires.utcoffset() is not None
            and self.available < cutoff < self.expires
            and 0 <= self.floor <= 0.5  # noqa: PLR2004
            and bool(self.shocks)
            and all(math.isfinite(x) for axis in self.shocks for x in axis)
        )


def projection(
    matrix: ScoreMatrix, split: float, market: Market, line: float | None
) -> dict[str, float]:
    """Read a legal marginal without substituting one market for another."""
    if market == "hhad":
        return (
            matrix.hhad(line) if line is not None and float(line).is_integer() else {}
        )
    if market == "hafu":
        return matrix.hafu(half_split=split)
    if market == "ttg":
        return matrix.ttg()
    if market == "crs":
        return matrix.crs()
    return matrix.had()


@dataclass(frozen=True)
class Estimate:
    """One conservative envelope, also consumed directly by ticket allocation."""

    point: float
    sigma: float
    feasible: float

    @property
    def lower(self) -> float:
        """Take the conservative envelope once."""
        return max(
            0.0, min(self.feasible, self.point - DEFAULT_K_CONSERVATIVE * self.sigma)
        )

    @property
    def upper(self) -> float:
        """Display upper side of the calibrated band."""
        return min(1.0, self.point + DEFAULT_K_CONSERVATIVE * self.sigma)


def estimate(
    kernel: PricingKernelResult,
    cell: Cell,
    code: str,
    line: float | None,
    feasible_min: float,
) -> Estimate | None:
    """Propagate covariance with central perturbations of the whole score matrix."""
    market = cell.bucket.market
    p = projection(kernel.matrix, kernel.alpha_ht, market, line).get(code)
    if p is None or not 0 < p < 1 or not 0 <= feasible_min <= p:
        return None
    variance = 0.0
    for dh, da, dr, ds in cell.shocks:
        ends: list[float] = []
        for sign in (-1, 1):
            h, a = kernel.lam_home + sign * dh, kernel.lam_away + sign * da
            rho, split = kernel.rho + sign * dr, kernel.alpha_ht + sign * ds
            if (
                min(h, a) <= 0
                or not 0 < split < 1
                or min(1 - h * a * rho, 1 + h * rho, 1 + a * rho, 1 - rho) < 0
            ):
                return None
            grid = ScoreMatrix.from_lambdas(h, a, rho=rho)
            ends.append(projection(grid, split, market, line)[code])
        variance += ((ends[1] - ends[0]) / 2) ** 2
    sigma = max(math.sqrt(variance), cell.floor)
    if not 0 < sigma <= 0.5:  # noqa: PLR2004
        return None
    return Estimate(p, sigma, feasible_min)
