"""Ticket 08 (Ex-A8): ScoreMatrix.hafu() IPF closure, asymmetric HT & decoupled NB."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    BookLineQuote,
    MarketQuotesBundle,
    _ah_fair_home_prob,
    _kl_bernoulli,
    _ou_fair_over_prob,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_challenge import (
    DeepHandicapSample,
    compare_deep_handicap_dispersion,
)
from goalx_backend.modelling.score_matrix import (
    HALF_SPLIT,
    ScoreMatrix,
    overdispersed_matrix_from_lambdas,
)


@pytest.mark.parametrize(
    ("lam_h", "lam_a", "rho", "kappa_pace", "gamma_diag", "half_split"),
    [
        (1.65, 1.15, -0.11, 0.09, 0.0, 0.43),
        (1.65, 1.15, 0.08, 0.0, 0.0, HALF_SPLIT),
        (2.40, 0.80, -0.08, 0.12, 0.15, (0.48, 0.38)),
        (0.75, 0.65, 0.15, 0.05, 0.20, (0.40, 0.50)),
        (3.10, 0.45, -0.12, 0.20, 0.05, 0.45),
        (1.20, 2.30, 0.04, 0.10, 0.10, (0.37, 0.52)),
        (0.15, 0.12, 0.0, 0.0, 0.0, 0.45),
    ],
)
def test_hafu_ipf_ft_marginal_closure_and_htft6(
    lam_h: float,
    lam_a: float,
    rho: float,
    kappa_pace: float,
    gamma_diag: float,
    half_split: float | tuple[float, float],
) -> None:
    """Slice 1 (Ex-A8.1): hafu() and htft6 close exactly onto matrix.had()."""
    mat = ScoreMatrix.from_overdispersed(
        lam_h,
        lam_a,
        rho=rho,
        overdispersion=kappa_pace,
        gamma_diag=gamma_diag,
    )
    had = mat.had()
    hafu = mat.hafu(half_split=half_split)
    assert len(hafu) == 9
    assert all(math.isfinite(v) and v >= 0.0 for v in hafu.values())
    assert sum(hafu.values()) == pytest.approx(1.0, abs=1e-12)
    for ft in ("h", "d", "a"):
        ft_sum = sum(hafu[f"{ht}{ft}"] for ht in ("h", "d", "a"))
        assert abs(ft_sum - had[ft]) < 1e-9, (
            f"ft={ft} mismatch: hafu={ft_sum}, had={had[ft]}"
        )
    # pool_margin("htft6") inherits exact closure automatically
    htft6 = mat.pool_margin("htft6")
    for ft in ("h", "d", "a"):
        ft_sum = sum(htft6[f"{ht}{ft}"] for ht in ("h", "d", "a"))
        assert abs(ft_sum - had[ft]) < 1e-9


def test_hafu_zero_mass_column_and_invalid_split() -> None:
    """Zero-mass target FT columns close cleanly; invalid splits raise ValueError."""
    zero_draw_grid = tuple(
        tuple(0.5 if (h, a) in {(2, 0), (0, 2)} else 0.0 for a in range(10))
        for h in range(10)
    )
    mat = ScoreMatrix(zero_draw_grid, lam_home=1.5, lam_away=1.5)
    hafu = mat.hafu(half_split=(0.45, 0.45))
    assert hafu["hd"] == 0.0
    assert hafu["dd"] == 0.0
    assert hafu["ad"] == 0.0
    assert sum(hafu[f"{ht}h"] for ht in ("h", "d", "a")) == pytest.approx(
        0.5, abs=1e-12
    )
    assert sum(hafu[f"{ht}a"] for ht in ("h", "d", "a")) == pytest.approx(
        0.5, abs=1e-12
    )
    for bad in (0.0, 1.0, -0.1, float("nan"), (0.4, 1.0), (0.4,)):
        with pytest.raises(ValueError, match="half_split"):
            mat.hafu(half_split=bad)  # type: ignore[arg-type]


def test_decoupled_overdispersion_bit_identical_and_deep_handicap_effect() -> None:
    """Slice 2 (Ex-A8.2): kappa_ind=0 bit-identical; kappa_ind>0 thickens blowouts."""
    lam_h, lam_a, rho = 2.60, 0.65, -0.05

    # Bit-identical regression when independent_overdispersion == 0.0
    for kp, gd in ((0.0, 0.0), (0.10, 0.0), (0.08, 0.12)):
        legacy = overdispersed_matrix_from_lambdas(
            lam_h, lam_a, rho=rho, overdispersion=kp, gamma_diag=gd
        )
        explicit_zero = overdispersed_matrix_from_lambdas(
            lam_h,
            lam_a,
            rho=rho,
            overdispersion=kp,
            independent_overdispersion=0.0,
            gamma_diag=gd,
        )
        assert explicit_zero == legacy

    # Validation
    for bad in (-0.01, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="independent_overdispersion"):
            overdispersed_matrix_from_lambdas(
                lam_h, lam_a, independent_overdispersion=bad
            )

    # Deep-handicap contrast: (0.10, 0.0) shared pace vs (0.0, 0.10) independent NB
    shared = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=0.0, overdispersion=0.10, independent_overdispersion=0.0
    )
    indep = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=0.0, overdispersion=0.0, independent_overdispersion=0.10
    )
    base = ScoreMatrix.from_lambdas(lam_h, lam_a, rho=0.0)
    assert sum(sum(r) for r in indep.grid) == pytest.approx(1.0, abs=1e-12)
    assert all(c >= 0.0 for r in indep.grid for c in r)

    # Blowout home win tail (margin >= 4) is thicker under independent NB than base
    # AND avoids inflating 2:2 / 3:3 high-draw covariance compared to shared Gamma pace
    blowout_indep = sum(
        indep.cell(h, a) for h in range(10) for a in range(10) if h - a >= 4
    )
    blowout_shared = sum(
        shared.cell(h, a) for h in range(10) for a in range(10) if h - a >= 4
    )
    blowout_base = sum(
        base.cell(h, a) for h in range(10) for a in range(10) if h - a >= 4
    )
    assert blowout_indep > blowout_base
    assert blowout_indep > blowout_shared
    # Independent NB eliminates positive H-A covariance and lowers 3:3/4:4/draw
    # inflation relative to shared Gamma pace mixing.
    assert indep.cell(3, 3) < shared.cell(3, 3)
    assert indep.cell(4, 4) < shared.cell(4, 4)
    assert indep.had()["d"] < shared.had()["d"]

    def _cov(mat: ScoreMatrix) -> float:
        n = len(mat.grid)
        eh = sum(h * mat.cell(h, a) for h in range(n) for a in range(n))
        ea = sum(a * mat.cell(h, a) for h in range(n) for a in range(n))
        return sum(
            (h - eh) * (a - ea) * mat.cell(h, a) for h in range(n) for a in range(n)
        )

    assert abs(_cov(indep)) < 1e-12
    assert _cov(shared) > 0.10
    # Balanced match: shared Gamma pace inflates 2:2 directly vs independent NB.
    bal_shared = ScoreMatrix.from_overdispersed(
        1.5, 1.5, overdispersion=0.10, independent_overdispersion=0.0
    )
    bal_indep = ScoreMatrix.from_overdispersed(
        1.5, 1.5, overdispersion=0.0, independent_overdispersion=0.10
    )
    assert bal_indep.cell(2, 2) < bal_shared.cell(2, 2)
    assert bal_indep.cell(3, 3) < bal_shared.cell(3, 3)

    # Combined (kappa_pace > 0, kappa_ind > 0) quadrature invariants & limits
    both = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=rho, overdispersion=0.10, independent_overdispersion=0.08
    )
    assert sum(sum(r) for r in both.grid) == pytest.approx(1.0, abs=1e-12)
    assert all(c >= 0.0 for r in both.grid for c in r)
    had = both.had()
    hafu = both.hafu(half_split=(0.47, 0.39))
    for ft in ("h", "d", "a"):
        assert abs(sum(hafu[f"{ht}{ft}"] for ht in ("h", "d", "a")) - had[ft]) < 1e-9

    # Quadrature converges smoothly to exact closed-form limits
    near_shared = overdispersed_matrix_from_lambdas(
        1.8, 1.2, rho=0.02, overdispersion=0.12, independent_overdispersion=1e-9
    )
    exact_shared = overdispersed_matrix_from_lambdas(
        1.8, 1.2, rho=0.02, overdispersion=0.12, independent_overdispersion=0.0
    )
    assert (
        max(
            abs(near_shared[h][a] - exact_shared[h][a])
            for h in range(10)
            for a in range(10)
        )
        < 1e-7
    )

    near_indep = overdispersed_matrix_from_lambdas(
        1.8, 1.2, rho=0.02, overdispersion=1e-9, independent_overdispersion=0.12
    )
    exact_indep = overdispersed_matrix_from_lambdas(
        1.8, 1.2, rho=0.02, overdispersion=0.0, independent_overdispersion=0.12
    )
    assert (
        max(
            abs(near_indep[h][a] - exact_indep[h][a])
            for h in range(10)
            for a in range(10)
        )
        < 1e-7
    )


def test_asymmetric_ht_split_inversion_and_missing_ht_lock() -> None:
    """Slice 3 (Ex-A8 boundary): 2D HT-AH+HT-OU recovers (alpha_h, alpha_a)."""
    cut = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    obs = cut - timedelta(minutes=5)
    lam_h, lam_a = 1.80, 1.20
    ft_ref = ScoreMatrix.from_lambdas(lam_h, lam_a)
    had = ft_ref.had()
    p_ah_ft = _ah_fair_home_prob(ft_ref, -0.5)
    p_ou_ft = _ou_fair_over_prob(ft_ref, 2.75)

    true_ah, true_aa = 0.52, 0.38
    ht_ref = ScoreMatrix.from_lambdas(lam_h * true_ah, lam_a * true_aa)
    p_ht_ah = _ah_fair_home_prob(ht_ref, -0.5)
    p_ht_ou = _ou_fair_over_prob(ht_ref, 1.25)

    q_1x2 = (
        Book1X2Quote("srct:1x2:177", 1 / had["h"], 1 / had["d"], 1 / had["a"], obs),
    )
    q_ah = (BookLineQuote("srct:ah:47", -0.5, 1 / p_ah_ft, 1 / (1 - p_ah_ft), obs),)
    q_ou = (BookLineQuote("srct:ou:47", 2.75, 1 / p_ou_ft, 1 / (1 - p_ou_ft), obs),)
    q_ht_ah = (
        BookLineQuote("srct:ht_ah:47", -0.5, 1 / p_ht_ah, 1 / (1 - p_ht_ah), obs),
    )
    q_ht_ou = (
        BookLineQuote("srct:ht_ou:47", 1.25, 1 / p_ht_ou, 1 / (1 - p_ht_ou), obs),
    )

    solved = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-asym",
            decision_clock=cut,
            quotes_1x2=q_1x2,
            quotes_ah=q_ah,
            quotes_ou=q_ou,
            quotes_ht_ah=q_ht_ah,
            quotes_ht_ou=q_ht_ou,
        )
    )
    assert solved is not None
    assert solved.ht_source == "market"
    assert 0.35 <= solved.alpha_ht_home <= 0.55
    assert 0.35 <= solved.alpha_ht_away <= 0.55
    assert abs(solved.alpha_ht_home - solved.alpha_ht_away) > 0.05
    assert solved.alpha_ht_home == pytest.approx(true_ah, abs=0.015)
    assert solved.alpha_ht_away == pytest.approx(true_aa, abs=0.015)

    # Compare 2D fit loss vs best symmetric 1D alpha_ht loss
    def _ht_loss(ah: float, aa: float) -> float:
        m = ScoreMatrix.from_lambdas(solved.lam_home * ah, solved.lam_away * aa)
        return _kl_bernoulli(p_ht_ah, _ah_fair_home_prob(m, -0.5)) + _kl_bernoulli(
            p_ht_ou, _ou_fair_over_prob(m, 1.25)
        )

    loss_2d = _ht_loss(solved.alpha_ht_home, solved.alpha_ht_away)
    loss_1d_min = min(_ht_loss(a / 100.0, a / 100.0) for a in range(35, 56))
    assert loss_2d < loss_1d_min
    assert loss_2d < 1e-6

    # hafu() & calibrated.projection() use the asymmetric pair and close onto had()
    hafu = solved.hafu()
    proj = calibrated.projection(
        solved.matrix,
        (solved.alpha_ht_home, solved.alpha_ht_away),
        "hafu",
        None,
    )
    assert hafu == proj
    for ft in ("h", "d", "a"):
        assert (
            abs(
                sum(hafu[f"{ht}{ft}"] for ht in ("h", "d", "a"))
                - solved.matrix.had()[ft]
            )
            < 1e-9
        )

    # Single 1D HT market collapses cleanly to scalar alpha_ht_home == alpha_ht_away
    ht_ou_only = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-1d",
            decision_clock=cut,
            quotes_1x2=q_1x2,
            quotes_ah=q_ah,
            quotes_ou=q_ou,
            quotes_ht_ou=q_ht_ou,
        )
    )
    assert ht_ou_only is not None
    assert ht_ou_only.ht_source == "market"
    assert ht_ou_only.alpha_ht_home == ht_ou_only.alpha_ht_away == ht_ou_only.alpha_ht

    # Missing HT falls back to prior and keeps HAFU unidentifiable
    no_ht = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-none",
            decision_clock=cut,
            quotes_1x2=q_1x2,
            quotes_ah=q_ah,
            quotes_ou=q_ou,
            prior_alpha_ht=0.44,
        )
    )
    assert no_ht is not None
    assert no_ht.ht_source == "prior"
    assert no_ht.alpha_ht == no_ht.alpha_ht_home == no_ht.alpha_ht_away == 0.44
    assert no_ht.verdict("hafu", "hh").identifiable is False


def test_calibrated_estimate_propagates_asymmetric_ht_split() -> None:
    """calibrated.estimate() uses asymmetric (alpha_ht_home, alpha_ht_away)."""
    cut = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    obs = cut - timedelta(minutes=5)
    lam_h, lam_a = 1.80, 1.20
    ft_ref = ScoreMatrix.from_lambdas(lam_h, lam_a)
    had = ft_ref.had()
    ht_ref = ScoreMatrix.from_lambdas(lam_h * 0.52, lam_a * 0.38)
    p_ht_ah = _ah_fair_home_prob(ht_ref, -0.5)
    p_ht_ou = _ou_fair_over_prob(ht_ref, 1.25)
    solved = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-cal",
            decision_clock=cut,
            quotes_1x2=(
                Book1X2Quote(
                    "srct:1x2:177", 1 / had["h"], 1 / had["d"], 1 / had["a"], obs
                ),
            ),
            quotes_ah=(
                BookLineQuote(
                    "srct:ah:47",
                    -0.5,
                    1 / _ah_fair_home_prob(ft_ref, -0.5),
                    1 / (1 - _ah_fair_home_prob(ft_ref, -0.5)),
                    obs,
                ),
            ),
            quotes_ou=(
                BookLineQuote(
                    "srct:ou:47",
                    2.75,
                    1 / _ou_fair_over_prob(ft_ref, 2.75),
                    1 / (1 - _ou_fair_over_prob(ft_ref, 2.75)),
                    obs,
                ),
            ),
            quotes_ht_ah=(
                BookLineQuote(
                    "srct:ht_ah:47", -0.5, 1 / p_ht_ah, 1 / (1 - p_ht_ah), obs
                ),
            ),
            quotes_ht_ou=(
                BookLineQuote(
                    "srct:ht_ou:47", 1.25, 1 / p_ht_ou, 1 / (1 - p_ht_ou), obs
                ),
            ),
        )
    )
    assert solved is not None
    cell = calibrated.Cell(
        version="v1",
        model=calibrated.MODEL,
        policy="p1",
        bucket=calibrated.Bucket("hafu", 0, "pinnacle", 0, ()),
        available=cut - timedelta(days=1),
        expires=cut + timedelta(days=1),
        floor=0.005,
        shocks=((0.02, -0.01, 0.0, 0.01),),
        validated=True,
    )
    est = calibrated.estimate(solved, cell, "hh", None, 0.0)
    assert est is not None
    assert est.point == pytest.approx(solved.hafu()["hh"], abs=1e-12)
    assert est.sigma >= 0.005


def test_paired_deep_handicap_dispersion_oof_helper() -> None:
    """Slice 4: paired OOF log-loss helper filters |s|>1.0 and detects NB fit."""
    deep_true = ScoreMatrix.from_overdispersed(
        2.60, 0.65, rho=0.0, overdispersion=0.04, independent_overdispersion=0.14
    ).hhad(-2.0)
    samples = [
        # Shallow sample must be skipped (|1.4 - 1.1| = 0.3 <= 1.0)
        DeepHandicapSample(
            lam_home=1.40, lam_away=1.10, rho=0.0, goal_line=-1.0, outcome="d"
        ),
        # Deep sample right on boundary (|2.0 - 1.0| = 1.0 <= 1.0) must be skipped
        DeepHandicapSample(
            lam_home=2.00, lam_away=1.00, rho=0.0, goal_line=-1.0, outcome="h"
        ),
        # Deep sample weighted by exact blowout-heavy outcome proportions
        *(
            [DeepHandicapSample(2.60, 0.65, 0.0, -2.0, "h")]
            * round(deep_true["h"] * 100)
            + [DeepHandicapSample(2.60, 0.65, 0.0, -2.0, "d")]
            * round(deep_true["d"] * 100)
            + [DeepHandicapSample(2.60, 0.65, 0.0, -2.0, "a")]
            * round(deep_true["a"] * 100)
        ),
    ]
    res = compare_deep_handicap_dispersion(samples, kappa_pace=0.04, kappa_ind=0.14)
    assert res.skipped_shallow_count == 2
    assert res.sample_count == len(samples) - 2
    assert res.mean_delta_log_loss == pytest.approx(
        res.candidate_log_loss - res.baseline_log_loss, abs=1e-12
    )
    assert res.mean_delta_log_loss < 0.0
    assert res.paired_std_error is not None
    assert res.paired_std_error >= 0.0

    # Validation edge cases
    with pytest.raises(ValueError, match="no deep handicap"):
        compare_deep_handicap_dispersion(samples[:2], kappa_pace=0.04, kappa_ind=0.10)
    with pytest.raises(ValueError, match="integer"):
        compare_deep_handicap_dispersion(
            [DeepHandicapSample(2.60, 0.65, 0.0, -1.5, "h")],
            kappa_pace=0.04,
            kappa_ind=0.10,
        )
    with pytest.raises(ValueError, match="kappa"):
        compare_deep_handicap_dispersion(samples[2:4], kappa_pace=-0.01, kappa_ind=0.10)
    with pytest.raises(ValueError, match="kappa"):
        compare_deep_handicap_dispersion(samples[2:4], kappa_pace=0.04, kappa_ind=-0.10)
