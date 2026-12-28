"""Ex-Q2. Identical scores, different payoffs and independent constraint rank."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.modelling import calibrated
from goalx_backend.modelling.identification import Constraint, IdentificationPolicy
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    BookLineQuote,
    FundamentalResidualInput,
    MarketQuotesBundle,
    PricingKernelResult,
    RhoPrior,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix

T = datetime(2026, 12, 26, 13, 55, tzinfo=UTC)
RECENT = T - timedelta(minutes=5)
OU = BookLineQuote("47", 2.5, 1.95, 1.95, RECENT)
AH = replace(OU, line=-0.5)
BASE = MarketQuotesBundle("one", T, quotes_ou=(OU,))


def _fit(b: MarketQuotesBundle) -> PricingKernelResult:
    k = solve_pricing_kernel(b)
    assert k is not None
    return k


def _coherent() -> MarketQuotesBundle:
    ref = ScoreMatrix.from_lambdas(1.8, 0.9)
    had = ref.had()
    plus_one = ref.hhad(-1)
    p_ah = plus_one["h"] / (1.0 - plus_one["d"])
    p_ou = sum(v for n, v in ref.ttg().items() if int(n) > 2)
    return replace(
        BASE,
        quotes_1x2=(
            Book1X2Quote("177", 1 / had["h"], 1 / had["d"], 1 / had["a"], RECENT),
        ),
        quotes_ou=(replace(OU, side_a_odds=1 / p_ou, side_b_odds=1 / (1 - p_ou)),),
        quotes_ah=(
            replace(AH, line=-1.0, side_a_odds=1 / p_ah, side_b_odds=1 / (1 - p_ah)),
        ),
    )


def test_totals_symmetry_and_duplicated_channels_are_no_direction() -> None:
    home = ScoreMatrix.from_lambdas(2.0, 0.7)
    away = ScoreMatrix.from_lambdas(0.7, 2.0)
    assert home.ttg() == pytest.approx(away.ttg())
    assert home.had()["a"] == pytest.approx(away.had()["h"])
    repeated = replace(
        BASE,
        quotes_ou=(OU,) * 10
        + (
            replace(OU, bookmaker_id="pinnacle"),
            replace(OU, bookmaker_id="propline:pinnacle", side_a_odds=1.1),
        ),
    )
    for k in (_fit(BASE), _fit(repeated)):
        assert k.verdict("had", "a").rank == 1
        assert k.verdict("had", "a").constraints == 1
        assert not any(k.verdict("had", code).identifiable for code in ("h", "d", "a"))
        assert not k.verdict("hhad", "d", -1).identifiable
        assert not k.verdict("crs", "0:1").identifiable
        assert not k.verdict("hafu", "da").identifiable
    line_only = _fit(replace(BASE, quotes_ah=(AH,), quotes_ou=()))
    assert not line_only.verdict("ttg", "3").identifiable
    assert not line_only.verdict("crs", "1:0").identifiable
    assert not line_only.verdict("hhad", "d", -1).identifiable


def test_stale_side_lines_weather_and_prior_cannot_create_information() -> None:
    full = _coherent()
    ref = _fit(full)
    stale = replace(AH, observed_at=T - timedelta(hours=6, minutes=55))
    with_stale = _fit(replace(full, quotes_ah=(*full.quotes_ah, stale)))
    assert with_stale.matrix.grid == ref.matrix.grid
    rainy = solve_pricing_kernel(
        full, residual=FundamentalResidualInput(delta_tau=-0.15, source="weather")
    )
    assert rainy is not None
    assert rainy.tau == ref.tau
    prior = RhoPrior("L", 0, 7, -0.12, T, "fixture-1")
    shrunk = _fit(replace(BASE, league="L", prior=prior))
    assert shrunk.rho == pytest.approx(-0.12, abs=0.001)
    assert not shrunk.verdict("had", "h").identifiable
    with pytest.raises(ValueError, match="wrong league"):
        _fit(
            replace(
                BASE,
                league="L",
                prior=replace(prior, available_at=T + timedelta(seconds=1)),
            )
        )


def test_enclosed_true_prices_conflict_and_exhausted_search() -> None:
    full = _coherent()
    k = _fit(full)
    actual = ScoreMatrix.from_lambdas(1.8, 0.9)
    assert k.verdict("had", "h").rank == 3
    for code, p in actual.hhad(-1).items():
        v = k.verdict("hhad", code, -1)
        assert v.identifiable, v
        assert v.p_feasible_min <= p <= v.p_feasible_max
    assert k.verdict("hafu", "ha").reason == "half_anchor_missing"
    assert not k.verdict("hhad", "h", -0.75).identifiable
    assert k.verdict("had", "a").p_feasible_min <= actual.had()["a"]
    no_budget = _fit(
        replace(full, identification_policy=IdentificationPolicy(max_boxes=0))
    )
    assert no_budget.verdict("hhad", "d", -1).reason == "search_unresolved"
    bad = _fit(
        replace(full, quotes_ah=(replace(AH, side_a_odds=8.0, side_b_odds=1.1),))
    )
    assert bad.verdict("had", "h").reason == "cross_market_conflict"
    assert sum(map(sum, bad.matrix.grid)) == pytest.approx(1.0, abs=1e-9)


def test_integer_push_is_not_hhad_draw_or_quarter_line_profit() -> None:
    assert ScoreMatrix.from_lambdas(1.8, 0.9).hhad(-1.0)["d"] > 0
    win, push = Constraint("ah", -1.0, 0.5).payouts
    assert (win[1, 0], push[1, 0]) == (0.0, 1.0)
    win, push = Constraint("ah", -0.75, 0.5).payouts
    assert (win[1, 0], push[1, 0]) == (0.5, 0.5)


def test_five_marginals_one_covariance_and_closed_calibration_clock() -> None:
    kernel = _fit(_coherent())
    for market, code, line in (
        ("had", "h", None),
        ("hhad", "h", -1),
        ("ttg", "2", None),
        ("crs", "1:0", None),
        ("hafu", "ha", None),
    ):
        key = calibrated.Bucket.of(market, 2.25, "sharp", 1, ("ou", "ah"))
        cell = calibrated.Cell(
            "synthetic-v1",
            calibrated.MODEL,
            "strict",
            key,
            RECENT,
            T + timedelta(hours=1),
            0.003,
            (
                (0.01, 0.0, 0.0, 0.0),
                (0.0, 0.01, 0.0, 0.0),
                (0.0, 0.0, 0.001, 0.0),
                (0.0, 0.0, 0.0, 0.01),
            ),
            True,
        )
        assert cell.applicable(key, "strict", T)
        assert not cell.applicable(key, "strict", cell.available)
        assert not cell.applicable(key, "strict", cell.expires)
        assert not cell.applicable(key, "other", T)
        assert not replace(cell, validated=False).applicable(key, "strict", T)
        assert not cell.applicable(replace(key, tier="soft"), "strict", T)
        p = calibrated.projection(kernel.matrix, kernel.alpha_ht, market, line)[code]
        est = calibrated.estimate(kernel, cell, code, line, p * 0.99)
        assert est
        assert est.point == p
        assert est.sigma >= cell.floor
        assert est.lower == max(0, min(p * 0.99, p - 1.5 * est.sigma))
        assert (
            calibrated.estimate(
                kernel, replace(cell, shocks=((12.0, 0.0, 0.0, 0.0),)), code, line, p
            )
            is None
        )


def test_market_distributions_reprice_complete_matrix_without_certifying() -> None:
    from goalx_backend.modelling.score_challenge import refit

    result = _fit(_coherent())
    assert result.identification
    for model in ("skellam", "shared", "sarmanov"):
        fitted = refit(result, model)
        assert fitted
        grid = fitted.matrix
        assert sum(sum(r) for r in grid.grid) == pytest.approx(1.0)
        assert min(min(r) for r in grid.grid) >= 0.0
        assert grid.had()["h"] == pytest.approx(grid.hhad(-1)["h"] + grid.hhad(-1)["d"])
        assert abs(grid.had()["h"] - result.matrix.had()["h"]) < 0.025
    assert refit(replace(result, identification=None), "shared") is None
