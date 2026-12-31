"""Ticket 02 (Ex-E2): 4-param overdispersed PricingKernel & Sharp Nowcaster tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.modelling.pricing_kernel import (
    MAX_KAPPA,
    Book1X2Quote,
    BookLineQuote,
    FundamentalResidualInput,
    KappaPrior,
    MarketQuotesBundle,
    SharpNowcastResult,
    _ah_fair_home_prob,
    _ou_fair_over_prob,
    run_sharp_nowcaster,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix

_CUT = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
_PRE = _CUT - timedelta(minutes=5)


def test_kappa_prior_fail_closed_validation_and_single_line_fallback() -> None:
    """Slice 1: KappaPrior mirrors RhoPrior; single-line never free-fits kappa."""
    assert pytest.approx(0.35) == MAX_KAPPA
    prior = KappaPrior(
        league="BL1",
        min_total=2.0,
        max_total=4.0,
        kappa=0.14,
        available_at=_CUT - timedelta(days=1),
        version="kappa-dev-v1",
    )
    assert prior.at("BL1", 2.8, _CUT) == pytest.approx(0.14)

    # Fail-closed boundaries
    for bad in (
        replace(prior, version=""),
        replace(prior, league=""),
        replace(prior, available_at=_CUT + timedelta(seconds=1)),
        replace(prior, kappa=-0.01),
        replace(prior, kappa=MAX_KAPPA + 0.01),
        replace(prior, kappa=float("nan")),
    ):
        with pytest.raises(ValueError, match="kappa prior"):
            bad.at("BL1", 2.8, _CUT)
    with pytest.raises(ValueError, match="kappa prior"):
        prior.at("EPL", 2.8, _CUT)
    with pytest.raises(ValueError, match="kappa prior"):
        prior.at("BL1", 4.0, _CUT)  # upper bound is exclusive

    # Single 1X2 quote (no multi-line OU/AH) must NOT free-fit kappa
    ref = ScoreMatrix.from_lambdas(1.5, 1.2)
    had = ref.had()
    q_1x2 = (
        Book1X2Quote(
            "srct:1x2:177", 1.0 / had["h"], 1.0 / had["d"], 1.0 / had["a"], _PRE
        ),
    )
    no_prior = solve_pricing_kernel(
        MarketQuotesBundle("single-no-prior", _CUT, league="BL1", quotes_1x2=q_1x2)
    )
    assert no_prior is not None
    assert no_prior.kappa == 0.0
    assert no_prior.kappa_source == "prior"
    assert no_prior.kappa_prior_version is None

    with_prior = solve_pricing_kernel(
        MarketQuotesBundle(
            "single-with-prior",
            _CUT,
            league="BL1",
            quotes_1x2=q_1x2,
            kappa_prior=prior,
        )
    )
    assert with_prior is not None
    assert with_prior.kappa == pytest.approx(0.14, abs=1e-6)
    assert with_prior.kappa_source == "prior"
    assert with_prior.kappa_prior_version == "kappa-dev-v1"
    expected_mat = ScoreMatrix.from_overdispersed(
        with_prior.lam_home,
        with_prior.lam_away,
        rho=with_prior.rho,
        overdispersion=0.14,
    )
    for h in range(10):
        for a in range(10):
            assert with_prior.matrix.grid[h][a] == pytest.approx(
                expected_mat.grid[h][a], abs=1e-5
            )
    assert sum(sum(r) for r in with_prior.matrix.grid) == pytest.approx(1.0, abs=1e-12)


def _overdispersed_bundesliga_bundle(
    *,
    lam_h: float = 1.9,
    lam_a: float = 1.6,
    rho: float = 0.02,
    kappa: float = 0.18,
    ou_lines: tuple[float, ...] = (2.5, 3.0, 3.5),
    ah_lines: tuple[float, ...] = (-0.5, -1.0),
) -> tuple[MarketQuotesBundle, ScoreMatrix]:
    truth = ScoreMatrix.from_overdispersed(lam_h, lam_a, rho=rho, overdispersion=kappa)
    had = truth.had()
    q_1x2 = (
        Book1X2Quote(
            "srct:1x2:177",
            1.0 / had["h"],
            1.0 / had["d"],
            1.0 / had["a"],
            _PRE,
        ),
    )
    q_ou = tuple(
        BookLineQuote(
            "srct:ou:47",
            line,
            1.0 / _ou_fair_over_prob(truth, line),
            1.0 / (1.0 - _ou_fair_over_prob(truth, line)),
            _PRE,
        )
        for line in ou_lines
    )
    q_ah = tuple(
        BookLineQuote(
            "srct:ah:47",
            line,
            1.0 / _ah_fair_home_prob(truth, line),
            1.0 / (1.0 - _ah_fair_home_prob(truth, line)),
            _PRE,
        )
        for line in ah_lines
    )
    return (
        MarketQuotesBundle(
            "bl1-open",
            _CUT,
            league="BL1",
            quotes_1x2=q_1x2,
            quotes_ou=q_ou,
            quotes_ah=q_ah,
        ),
        truth,
    )


def test_four_param_overdispersed_fit_and_single_canonical_matrix() -> None:
    """Slice 2 (Ex-E2.1): multi-line open match recovers kappa > 0 and lowers RMSE."""
    bundle, truth = _overdispersed_bundesliga_bundle()
    res = solve_pricing_kernel(bundle)
    assert res is not None
    assert res.kappa_source == "market"
    assert res.kappa > 0.05
    assert res.kappa == pytest.approx(0.18, abs=0.06)

    # Compare against fixed Poisson baseline (kappa = 0.0)
    fixed_zero = solve_pricing_kernel(
        replace(
            bundle,
            kappa_prior=KappaPrior("BL1", 0.0, 7.0, 0.0, _CUT - timedelta(days=1), "z"),
        )
    )
    assert fixed_zero is not None
    # Verify single canonical 10x10 matrix invariants (ADR-0006)
    grid = res.matrix.grid
    assert len(grid) == 10
    assert all(len(row) == 10 for row in grid)
    assert all(cell >= 0.0 for row in grid for cell in row)
    assert sum(sum(row) for row in grid) == pytest.approx(1.0, abs=1e-12)
    assert sum(res.matrix.had().values()) == pytest.approx(1.0, abs=1e-12)
    assert sum(res.matrix.hhad(-1.0).values()) == pytest.approx(1.0, abs=1e-12)
    assert sum(res.matrix.ttg().values()) == pytest.approx(1.0, abs=1e-12)
    assert sum(res.matrix.crs().values()) == pytest.approx(1.0, abs=1e-12)
    assert res.matrix.had()["h"] == pytest.approx(
        res.matrix.hhad(-1.0)["h"] + res.matrix.hhad(-1.0)["d"], abs=1e-12
    )
    # Better fit RMSE than pure Poisson on truly overdispersed quotes
    assert res.fit_rmse <= fixed_zero.fit_rmse + 1e-6
    assert res.fit_rmse < 0.005

    # Log-intensity residual applied before emitting single canonical NB matrix
    shock = FundamentalResidualInput(delta_s=0.10, delta_tau=0.08)
    res_shock = solve_pricing_kernel(bundle, residual=shock)
    assert res_shock is not None
    assert res_shock.kappa == pytest.approx(res.kappa, abs=1e-6)
    expected_shock = ScoreMatrix.from_overdispersed(
        res_shock.lam_home,
        res_shock.lam_away,
        rho=res_shock.rho,
        overdispersion=res_shock.kappa,
    )
    for h in range(10):
        for a in range(10):
            assert res_shock.matrix.grid[h][a] == pytest.approx(
                expected_shock.grid[h][a], abs=1e-5
            )

    # Identifiability verdict uses 4D Jacobian and encloses truth
    v_had = res.verdict("had", "h")
    assert v_had.rank == 4
    assert v_had.condition is not None
    assert v_had.condition <= bundle.identification_policy.max_condition
    for code, true_p in truth.hhad(-1.0).items():
        verdict = res.verdict("hhad", code, -1.0)
        assert verdict.p_feasible_min <= true_p <= verdict.p_feasible_max

    # Ill-conditioned 2 AH lines (-0.5, -1.5) must fall back to prior kappa
    ill_bundle, _ = _overdispersed_bundesliga_bundle(ou_lines=(), ah_lines=(-0.5, -1.5))
    ill_res = solve_pricing_kernel(ill_bundle)
    assert ill_res is not None
    assert ill_res.kappa_source == "prior"
    assert ill_res.kappa == 0.0

    # Prior-injected single-line overdispersed fixture also encloses truth
    single_bundle, single_truth = _overdispersed_bundesliga_bundle(
        ou_lines=(2.5,), ah_lines=(-1.0,)
    )
    prior_k = KappaPrior("BL1", 0.0, 7.0, 0.18, _CUT - timedelta(days=1), "k-dev")
    prior_res = solve_pricing_kernel(replace(single_bundle, kappa_prior=prior_k))
    assert prior_res is not None
    assert prior_res.kappa_source == "prior"
    assert prior_res.kappa == pytest.approx(0.18, abs=1e-6)
    v_prior_hhad = prior_res.verdict("hhad", "d", -1.0)
    assert v_prior_hhad.rank == 3
    assert v_prior_hhad.identifiable, v_prior_hhad
    assert (
        v_prior_hhad.p_feasible_min
        <= single_truth.hhad(-1.0)["d"]
        <= v_prior_hhad.p_feasible_max
    )


def _fair_line_odds(prob_a: float, vig: float = 0.025) -> tuple[float, float]:
    half = vig / 2.0
    return (1.0 / (prob_a + half), 1.0 / ((1.0 - prob_a) + half))


def test_sharp_nowcaster_sync_jump_future_filter_and_soft_isolation() -> None:
    """Slice 3 (Ex-E2.2): 3-sharp synchronous move, zero look-ahead, soft excluded."""
    t_30 = _CUT - timedelta(minutes=30)
    t_22 = _CUT - timedelta(minutes=22)
    t_18 = _CUT - timedelta(minutes=18)
    t_15 = _CUT - timedelta(minutes=15)

    ah_base = _fair_line_odds(0.500)
    ah_crown_end = _fair_line_odds(0.532)
    ah_sbo_end = _fair_line_odds(0.529)
    ah_pin_end = _fair_line_odds(0.518)
    ah_quotes = (
        BookLineQuote("srct:ah:3", -0.5, *ah_base, t_30),
        BookLineQuote("srct:ah:31", -0.5, *ah_base, t_30 + timedelta(seconds=10)),
        BookLineQuote("srct:ah:47", -0.5, *ah_base, t_30 + timedelta(seconds=20)),
        BookLineQuote("srct:ah:3", -0.5, *ah_crown_end, t_22),
        BookLineQuote("srct:ah:31", -0.5, *ah_sbo_end, t_18),
        BookLineQuote("srct:ah:47", -0.5, *ah_pin_end, t_15),
    )

    # Also test 1X2 Shin de-vig & OU Power de-vig
    q_1x2 = (
        Book1X2Quote("srct:1x2:177", 2.00, 3.40, 3.80, t_30),
        Book1X2Quote("srct:1x2:545", 1.98, 3.42, 3.85, t_22),
        Book1X2Quote("srct:1x2:177", 1.88, 3.50, 4.15, t_15),
    )
    ou_quotes = (
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.490), t_30),
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.515), t_15),
    )

    now = run_sharp_nowcaster(
        q_1x2, ah_quotes, ou_quotes, cutoff=_CUT, window_minutes=60.0
    )
    assert isinstance(now, SharpNowcastResult)
    assert now.synchronous_sharp_count == 3
    assert set(now.active_sharp_families) == {
        "pinnacle",
        "crown_fallback",
        "sbobet_fallback",
    }
    assert now.filtered_future_quotes == 0
    assert now.latent_ah_prob is not None
    assert now.latent_ou_prob is not None
    assert now.latent_prob_1x2 is not None
    assert sum(now.latent_prob_1x2.values()) == pytest.approx(1.0, abs=1e-9)
    static_mean_ah = (0.500 * 3 + 0.532 + 0.529 + 0.518) / 6.0
    assert now.latent_ah_prob > static_mean_ah
    assert now.sharp_velocity_pp_per_15m["ah"] > 2.0
    assert now.max_abs_velocity_pp_per_15m > 2.0

    # Adding soft bookmaker (Bet365 cid8), unknown bookmaker, out-of-window quote,
    # and future sentinel quotes must NOT alter latent estimates or sync count.
    t_future = _CUT + timedelta(seconds=1)
    t_old = _CUT - timedelta(minutes=65)
    polluted_ah = (
        *ah_quotes,
        BookLineQuote("srct:ah:8", -0.5, *_fair_line_odds(0.800), t_15),
        BookLineQuote("unknown_book", -0.5, *_fair_line_odds(0.150), t_15),
        BookLineQuote("srct:ah:47", -0.5, *_fair_line_odds(0.200), t_old),
        BookLineQuote("srct:ah:47", -0.5, *_fair_line_odds(0.900), t_future),
    )
    polluted_1x2 = (
        *q_1x2,
        Book1X2Quote("srct:1x2:8", 1.15, 7.00, 15.00, t_15),
        Book1X2Quote("srct:1x2:177", 5.00, 3.80, 1.60, t_future),
    )
    polluted_ou = (
        *ou_quotes,
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.900), t_future),
    )
    with_noise = run_sharp_nowcaster(
        polluted_1x2, polluted_ah, polluted_ou, cutoff=_CUT, window_minutes=60.0
    )
    assert with_noise.filtered_future_quotes == 3
    assert with_noise.latent_ah_prob == now.latent_ah_prob
    assert with_noise.latent_ou_prob == now.latent_ou_prob
    assert with_noise.latent_prob_1x2 == now.latent_prob_1x2
    assert with_noise.sharp_velocity_pp_per_15m == now.sharp_velocity_pp_per_15m
    assert with_noise.max_abs_velocity_pp_per_15m == now.max_abs_velocity_pp_per_15m
    assert with_noise.synchronous_sharp_count == now.synchronous_sharp_count
    assert with_noise.active_sharp_families == now.active_sharp_families


def test_sharp_nowcaster_soft_only_deadband_and_kernel_wiring() -> None:
    """Soft-only, deadband micro-ticks, and solve_pricing_kernel salestop wiring."""
    t_30 = _CUT - timedelta(minutes=30)
    t_22 = _CUT - timedelta(minutes=22)
    t_18 = _CUT - timedelta(minutes=18)
    t_15 = _CUT - timedelta(minutes=15)

    # Soft-only input yields empty sharp state
    soft_only = run_sharp_nowcaster(
        (Book1X2Quote("srct:1x2:8", 1.90, 3.40, 4.10, t_15),),
        (BookLineQuote("srct:ah:8", -0.5, *_fair_line_odds(0.55), t_15),),
        cutoff=_CUT,
    )
    assert soft_only.latent_prob_1x2 is None
    assert soft_only.latent_ah_prob is None
    assert soft_only.latent_ou_prob is None
    assert soft_only.synchronous_sharp_count == 0
    assert soft_only.active_sharp_families == ()
    assert soft_only.max_abs_velocity_pp_per_15m == 0.0

    # Micro-ticks strictly inside friction deadband (~0.15pp) produce zero velocity
    deadband_ah = (
        BookLineQuote("srct:ah:47", -0.5, *_fair_line_odds(0.5000), t_30),
        BookLineQuote("srct:ah:3", -0.5, *_fair_line_odds(0.5010), t_22),
        BookLineQuote("srct:ah:31", -0.5, *_fair_line_odds(0.5015), t_15),
    )
    quiet = run_sharp_nowcaster((), deadband_ah, cutoff=_CUT)
    assert quiet.synchronous_sharp_count == 0
    assert quiet.max_abs_velocity_pp_per_15m == pytest.approx(0.0, abs=1e-9)

    # Wired inside solve_pricing_kernel, respecting salestop_utc cutoff
    ah_base = _fair_line_odds(0.500)
    ah_quotes = (
        BookLineQuote("srct:ah:3", -0.5, *ah_base, t_30),
        BookLineQuote("srct:ah:31", -0.5, *ah_base, t_30 + timedelta(seconds=10)),
        BookLineQuote("srct:ah:47", -0.5, *ah_base, t_30 + timedelta(seconds=20)),
        BookLineQuote("srct:ah:3", -0.5, *_fair_line_odds(0.532), t_22),
        BookLineQuote("srct:ah:31", -0.5, *_fair_line_odds(0.529), t_18),
        BookLineQuote("srct:ah:47", -0.5, *_fair_line_odds(0.518), t_15),
    )
    q_1x2 = (
        Book1X2Quote("srct:1x2:177", 2.00, 3.40, 3.80, t_30),
        Book1X2Quote("srct:1x2:545", 1.98, 3.42, 3.85, t_22),
        Book1X2Quote("srct:1x2:177", 1.88, 3.50, 4.15, t_15),
    )
    ou_quotes = (
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.490), t_30),
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.515), t_15),
    )
    salestop = _CUT - timedelta(minutes=10)
    post_stop_quote = BookLineQuote(
        "srct:ah:47", -0.5, *_fair_line_odds(0.850), _CUT - timedelta(minutes=2)
    )
    ref = run_sharp_nowcaster(q_1x2, ah_quotes, ou_quotes, cutoff=salestop)
    bundle = MarketQuotesBundle(
        "nowcast-wire",
        decision_clock=_CUT,
        salestop_utc=salestop,
        quotes_1x2=q_1x2,
        quotes_ah=(*ah_quotes, post_stop_quote),
        quotes_ou=ou_quotes,
    )
    solved = solve_pricing_kernel(bundle)
    assert solved is not None
    assert solved.nowcast is not None
    assert solved.nowcast.synchronous_sharp_count == 3
    assert solved.nowcast.filtered_future_quotes == 1
    assert solved.nowcast.latent_ah_prob == ref.latent_ah_prob


def test_sharp_nowcaster_stationary_cross_book_spread_is_not_synchronous() -> None:
    """Two sharp families each emitting 1 stationary quote >0.5pp apart != sync move."""
    t_30 = _CUT - timedelta(minutes=30)
    t_15 = _CUT - timedelta(minutes=15)
    # Pinnacle quotes 0.50 once; Crown quotes 0.53 once (3pp static spread, no move).
    ah_static = (
        BookLineQuote("srct:ah:47", -0.5, *_fair_line_odds(0.500), t_30),
        BookLineQuote("srct:ah:3", -0.5, *_fair_line_odds(0.530), t_15),
    )
    q_1x2_static = (
        Book1X2Quote("srct:1x2:177", 2.00, 3.40, 3.80, t_30),
        Book1X2Quote("srct:1x2:545", 1.86, 3.50, 4.20, t_15),
    )
    ou_static = (
        BookLineQuote("srct:ou:47", 2.5, *_fair_line_odds(0.490), t_30),
        BookLineQuote("srct:ou:3", 2.5, *_fair_line_odds(0.525), t_15),
    )
    now = run_sharp_nowcaster(
        q_1x2_static, ah_static, ou_static, cutoff=_CUT, window_minutes=60.0
    )
    assert now.synchronous_sharp_count == 0
    assert set(now.active_sharp_families) == {"pinnacle", "crown_fallback"}
