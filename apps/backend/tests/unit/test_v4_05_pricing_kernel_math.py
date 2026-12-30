"""Ticket 05 (Ex-V4-4): PricingKernel log-space, KL, EB dispersion & HT wiring."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from goalx_backend.betting.decision import build_market_bundle
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import kernel_reads
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.modelling.pricing_kernel import (
    COPY_CORR_THRESHOLD,
    SHARP_AH_OU_WEIGHTS,
    SINGLE_ANCHOR_DISPERSION_PRIOR,
    SOFT_BOOKMAKER_IDS,
    Book1X2Quote,
    BookLineQuote,
    FundamentalResidualInput,
    MarketQuotesBundle,
    _ah_fair_home_prob,
    _apply_parameter_residual,
    _ConsensusLine,
    _market_kl_loss,
    _ou_fair_over_prob,
    effective_independent_count,
    empirical_bayes_dispersion,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_challenge import refit
from goalx_backend.modelling.score_matrix import (
    ScoreMatrix,
    matrix_from_lambdas,
    overdispersed_matrix_from_lambdas,
)

_DECISION = datetime(2026, 12, 30, 11, 55, tzinfo=UTC)
_FRESH = _DECISION - timedelta(minutes=5)


def _coherent_bundle(
    fixture_key: str,
    lam_h: float,
    lam_a: float,
    *,
    ah_line: float = -0.5,
    ou_line: float = 2.5,
) -> MarketQuotesBundle:
    ref = ScoreMatrix.from_lambdas(lam_h, lam_a)
    had = ref.had()
    p_ah = _ah_fair_home_prob(ref, ah_line)
    p_ou = _ou_fair_over_prob(ref, ou_line)
    return MarketQuotesBundle(
        fixture_key=fixture_key,
        decision_clock=_DECISION,
        quotes_1x2=(
            Book1X2Quote(
                "srct:1x2:177",
                1.0 / had["h"],
                1.0 / had["d"],
                1.0 / had["a"],
                _FRESH,
            ),
        ),
        quotes_ah=(
            BookLineQuote(
                "srct:ah:47", ah_line, 1.0 / p_ah, 1.0 / (1.0 - p_ah), _FRESH
            ),
        ),
        quotes_ou=(
            BookLineQuote(
                "srct:ou:47", ou_line, 1.0 / p_ou, 1.0 / (1.0 - p_ou), _FRESH
            ),
        ),
    )


def test_log_space_proportional_invariance_and_smooth_positivity() -> None:
    """Ex-V4-4(1): +0.10 log-intensity shock scales lam_H by exp(0.10) across tau."""
    shock_home = FundamentalResidualInput(delta_s=0.10, delta_tau=0.10)
    expected_factor = math.exp(0.10)

    low_b = _coherent_bundle("low", 0.80, 0.80, ah_line=-0.25, ou_line=1.5)
    high_b = _coherent_bundle("high", 1.80, 1.80, ah_line=-0.25, ou_line=3.5)
    low_base = solve_pricing_kernel(low_b)
    low_shock = solve_pricing_kernel(low_b, residual=shock_home)
    high_base = solve_pricing_kernel(high_b)
    high_shock = solve_pricing_kernel(high_b, residual=shock_home)
    assert low_base is not None
    assert low_shock is not None
    assert high_base is not None
    assert high_shock is not None

    assert low_shock.lam_home / low_base.lam_home == pytest.approx(
        expected_factor, rel=1e-4
    )
    assert high_shock.lam_home / high_base.lam_home == pytest.approx(
        expected_factor, rel=1e-4
    )
    assert low_shock.lam_away / low_base.lam_away == pytest.approx(1.0, rel=1e-4)
    assert high_shock.lam_away / high_base.lam_away == pytest.approx(1.0, rel=1e-4)

    # Low total intensity with negative residual must NOT hit a tau=0.6 clamp kink.
    lam_h1, lam_a1, *_ = _apply_parameter_residual(
        0.0, 0.65, 0.0, FundamentalResidualInput(delta_tau=-0.20)
    )
    lam_h2, lam_a2, *_ = _apply_parameter_residual(
        0.0, 0.65, 0.0, FundamentalResidualInput(delta_tau=-0.30)
    )
    assert 0.0 < lam_h2 < lam_h1
    assert 0.0 < lam_a2 < lam_a1
    assert lam_h2 / lam_h1 == pytest.approx(math.exp(-0.05), rel=1e-9)
    assert lam_a2 / lam_a1 == pytest.approx(math.exp(-0.05), rel=1e-9)
    assert lam_h2 + lam_a2 < 0.6


def test_family_normalized_kl_loss_protects_1x2_draw_and_tails() -> None:
    """Slice 2: 6 derivative AH lines cannot drown 1X2 draw; tails penalized more."""
    ref_1x2 = ScoreMatrix.from_lambdas(1.30, 1.15)
    ref_biased_ah = ScoreMatrix.from_lambdas(1.65, 0.80)
    had = ref_1x2.had()
    p_ou = _ou_fair_over_prob(ref_1x2, 2.5)
    one_ah_line = (-0.25,)
    six_ah_lines = (-0.25, -0.50, -0.75, -1.00, 0.00, 0.25)

    def _mk(lines: tuple[float, ...]) -> MarketQuotesBundle:
        ah_quotes = []
        for line in lines:
            p_h = _ah_fair_home_prob(ref_biased_ah, line)
            ah_quotes.append(
                BookLineQuote("srct:ah:47", line, 1.0 / p_h, 1.0 / (1.0 - p_h), _FRESH)
            )
        return MarketQuotesBundle(
            fixture_key="kl-norm",
            decision_clock=_DECISION,
            quotes_1x2=(
                Book1X2Quote(
                    "srct:1x2:177",
                    1.0 / had["h"],
                    1.0 / had["d"],
                    1.0 / had["a"],
                    _FRESH,
                ),
            ),
            quotes_ah=tuple(ah_quotes),
            quotes_ou=(
                BookLineQuote(
                    "srct:ou:47", 2.5, 1.0 / p_ou, 1.0 / (1.0 - p_ou), _FRESH
                ),
            ),
        )

    res_1 = solve_pricing_kernel(_mk(one_ah_line))
    res_6 = solve_pricing_kernel(_mk(six_ah_lines))
    assert res_1 is not None
    assert res_6 is not None
    assert abs(res_6.matrix.had()["d"] - res_1.matrix.had()["d"]) < 0.008

    # Identical 0.03 absolute error costs strictly more KL at low prob (~0.03)
    # than at center (~0.48), verified against independent Bernoulli KL formula.
    q_center = _ou_fair_over_prob(ScoreMatrix.from_lambdas(1.30, 1.30), 2.5)
    q_tail = _ou_fair_over_prob(ScoreMatrix.from_lambdas(0.35, 0.35), 2.5)
    assert 0.40 < q_center < 0.60
    assert 0.01 < q_tail < 0.06

    err = 0.03
    p_center, p_tail = q_center + err, q_tail + err
    loss_center = _market_kl_loss(
        0.0,
        2.60,
        0.0,
        None,
        (),
        (_ConsensusLine(2.5, p_center, "pinnacle", 0.0, 0.0, 1.0),),
    )
    loss_tail = _market_kl_loss(
        0.0,
        0.70,
        0.0,
        None,
        (),
        (_ConsensusLine(2.5, p_tail, "pinnacle", 0.0, 0.0, 1.0),),
    )
    exp_center = p_center * math.log(p_center / q_center) + (1.0 - p_center) * math.log(
        (1.0 - p_center) / (1.0 - q_center)
    )
    exp_tail = p_tail * math.log(p_tail / q_tail) + (1.0 - p_tail) * math.log(
        (1.0 - p_tail) / (1.0 - q_tail)
    )
    assert loss_center == pytest.approx(exp_center, rel=1e-9)
    assert loss_tail == pytest.approx(exp_tail, rel=1e-9)
    assert loss_tail > 3.0 * loss_center


def test_overdispersed_score_matrix_limit_and_marginal_closure() -> None:
    """Slice 3: Gamma-mixed NB + diagonal inflation degenerates smoothly to DC."""
    lam_h, lam_a, rho = 1.60, 1.25, 0.04
    base_grid = matrix_from_lambdas(lam_h, lam_a, rho=rho)
    zero_grid = overdispersed_matrix_from_lambdas(
        lam_h, lam_a, rho=rho, overdispersion=0.0, gamma_diag=0.0
    )
    assert zero_grid == base_grid

    diffs = [
        max(
            abs(
                overdispersed_matrix_from_lambdas(
                    lam_h, lam_a, rho=rho, overdispersion=k
                )[h][a]
                - base_grid[h][a]
            )
            for h in range(10)
            for a in range(10)
        )
        for k in (1e-2, 1e-4, 1e-7)
    ]
    assert diffs[0] > diffs[1] > diffs[2]
    assert diffs[2] < 1e-6

    # Overdispersion alone raises both low/high total-goal tails (0:0 and TTG>=6).
    nb_mat = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=rho, overdispersion=0.12, gamma_diag=0.0
    )
    od_mat = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=rho, overdispersion=0.12, gamma_diag=0.15
    )
    base_mat = ScoreMatrix.from_lambdas(lam_h, lam_a, rho=rho)
    assert all(cell >= 0.0 for row in od_mat.grid for cell in row)
    assert len(od_mat.grid) == 10
    assert all(len(r) == 10 for r in od_mat.grid)
    assert sum(sum(r) for r in od_mat.grid) == pytest.approx(1.0, abs=1e-12)
    assert nb_mat.cell(0, 0) > base_mat.cell(0, 0)
    tail_nb = sum(v for k, v in nb_mat.ttg().items() if int(k) >= 6)
    tail_base = sum(v for k, v in base_mat.ttg().items() if int(k) >= 6)
    assert tail_nb > tail_base
    assert od_mat.cell(2, 2) > nb_mat.cell(2, 2)
    assert od_mat.cell(3, 3) > nb_mat.cell(3, 3)
    # Pure diagonal inflation (overdispersion=0) raises 2:2 and 3:3 over DC.
    diag_mat = ScoreMatrix.from_overdispersed(
        lam_h, lam_a, rho=rho, overdispersion=0.0, gamma_diag=0.15
    )
    assert diag_mat.cell(2, 2) > base_mat.cell(2, 2)
    assert diag_mat.cell(3, 3) > base_mat.cell(3, 3)
    assert od_mat.had()["h"] == pytest.approx(
        od_mat.hhad(-1)["h"] + od_mat.hhad(-1)["d"], abs=1e-12
    )
    assert sum(od_mat.crs().values()) == pytest.approx(1.0, abs=1e-12)
    assert sum(od_mat.ttg().values()) == pytest.approx(1.0, abs=1e-12)
    assert sum(od_mat.hafu().values()) == pytest.approx(1.0, abs=1e-12)

    with pytest.raises(ValueError, match="overdispersion"):
        overdispersed_matrix_from_lambdas(lam_h, lam_a, overdispersion=-0.01)
    with pytest.raises(ValueError, match="gamma_diag"):
        overdispersed_matrix_from_lambdas(lam_h, lam_a, gamma_diag=-0.01)

    kernel = solve_pricing_kernel(_coherent_bundle("od-refit", lam_h, lam_a))
    assert kernel is not None
    alt = refit(
        kernel,
        "overdispersed",
        prior_kappa=0.05,
        prior_gamma_diag=0.04,
        prior_weight=1.0,
    )
    assert alt is not None
    assert sum(sum(r) for r in alt.matrix.grid) == pytest.approx(1.0, abs=1e-12)
    assert min(min(r) for r in alt.matrix.grid) >= 0.0
    assert alt.matrix.had()["h"] == pytest.approx(
        alt.matrix.hhad(-1)["h"] + alt.matrix.hhad(-1)["d"], abs=1e-12
    )


def test_single_book_eb_dispersion_floor_and_copycat_suppression() -> None:
    """Slice 4 (Ex-V4-4(2)): n_eff=1 imposes EB floor; copycats cannot cut sigma_p."""
    assert pytest.approx(0.985) == COPY_CORR_THRESHOLD
    assert SINGLE_ANCHOR_DISPERSION_PRIOR > 0.0

    # Hand-computed Kish n_eff checks.
    assert effective_independent_count(
        [("a", 1.0), ("b", 1.0), ("c", 1.0)]
    ) == pytest.approx(3.0, abs=1e-9)
    # Pinnacle (1.0), Crown (0.70), Sbobet (0.65): (2.35^2)/(1 + 0.49 + 0.4225).
    expected_neff = (2.35**2) / (1.0 + 0.70**2 + 0.65**2)
    assert effective_independent_count(
        [("pinnacle", 1.0), ("crown_fallback", 0.70), ("sbobet_fallback", 0.65)]
    ) == pytest.approx(expected_neff, abs=1e-9)
    assert effective_independent_count(
        [("pinnacle", 1.0), ("crown_fallback", 0.70)],
        correlations={("pinnacle", "crown_fallback"): 0.99},
    ) == pytest.approx(1.0, abs=1e-9)
    assert empirical_bayes_dispersion(1.0, 0.0) == pytest.approx(
        SINGLE_ANCHOR_DISPERSION_PRIOR, abs=1e-12
    )
    assert empirical_bayes_dispersion(3.0, 0.005**2) < SINGLE_ANCHOR_DISPERSION_PRIOR
    assert empirical_bayes_dispersion(3.0, 0.06**2) > SINGLE_ANCHOR_DISPERSION_PRIOR

    # 1 sharp book vs 3 agreeing sharp books (0.495 / 0.500 / 0.505).
    q_one = (Book1X2Quote("srct:1x2:177", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),)
    q_three_agree = (
        Book1X2Quote("srct:1x2:177", 1 / 0.495, 1 / 0.255, 1 / 0.250, _FRESH),
        Book1X2Quote("srct:1x2:545", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
        Book1X2Quote("srct:1x2:474", 1 / 0.505, 1 / 0.245, 1 / 0.250, _FRESH),
    )
    q_three_disagree = (
        Book1X2Quote("srct:1x2:177", 1 / 0.420, 1 / 0.280, 1 / 0.300, _FRESH),
        Book1X2Quote("srct:1x2:545", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
        Book1X2Quote("srct:1x2:474", 1 / 0.580, 1 / 0.220, 1 / 0.200, _FRESH),
    )
    one_res = solve_pricing_kernel(
        MarketQuotesBundle("s1", _DECISION, quotes_1x2=q_one)
    )
    agree_res = solve_pricing_kernel(
        MarketQuotesBundle("s3a", _DECISION, quotes_1x2=q_three_agree)
    )
    disagree_res = solve_pricing_kernel(
        MarketQuotesBundle("s3d", _DECISION, quotes_1x2=q_three_disagree)
    )
    assert one_res is not None
    assert agree_res is not None
    assert disagree_res is not None
    assert one_res.n_eff == pytest.approx(1.0, abs=1e-6)
    assert one_res.cross_book_dispersion == pytest.approx(
        SINGLE_ANCHOR_DISPERSION_PRIOR, abs=1e-6
    )
    assert one_res.sigma_p > agree_res.sigma_p
    assert disagree_res.cross_book_dispersion > one_res.cross_book_dispersion

    # Copying one book 5x across aliases must NOT inflate n_eff or lower sigma_p.
    q_copied = (
        Book1X2Quote("srct:1x2:177", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
        Book1X2Quote("177", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
        Book1X2Quote("pinnacle", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
        Book1X2Quote(
            "srct:1x2:177",
            1 / 0.500,
            1 / 0.250,
            1 / 0.250,
            _FRESH - timedelta(seconds=10),
        ),
        Book1X2Quote(
            "177",
            1 / 0.500,
            1 / 0.250,
            1 / 0.250,
            _FRESH - timedelta(seconds=20),
        ),
    )
    copied_res = solve_pricing_kernel(
        MarketQuotesBundle("copy5", _DECISION, quotes_1x2=q_copied)
    )
    assert copied_res is not None
    assert copied_res.n_eff == pytest.approx(1.0, abs=1e-6)
    assert copied_res.sigma_p == pytest.approx(one_res.sigma_p, abs=1e-9)

    # Correlated copycat book (rho >= 0.985) and copycat soft book cannot inflate n_eff.
    q_plus_soft = (
        *q_one,
        Book1X2Quote("srct:1x2:8", 1 / 0.500, 1 / 0.250, 1 / 0.250, _FRESH),
    )
    soft_res = solve_pricing_kernel(
        MarketQuotesBundle("copy-soft", _DECISION, quotes_1x2=q_plus_soft),
        allow_soft_fallback=True,
    )
    assert soft_res is not None
    assert soft_res.n_eff == pytest.approx(1.0, abs=1e-6)
    assert soft_res.sigma_p == pytest.approx(one_res.sigma_p, abs=1e-9)

    corr_res = solve_pricing_kernel(
        MarketQuotesBundle(
            "copy-corr",
            _DECISION,
            quotes_1x2=q_three_agree,
            correlations={
                ("pinnacle", "crown_fallback"): 0.99,
                ("pinnacle", "sbobet_fallback"): 0.99,
                ("crown_fallback", "sbobet_fallback"): 0.99,
            },
        )
    )
    assert corr_res is not None
    assert corr_res.n_eff == pytest.approx(1.0, abs=1e-6)
    assert corr_res.cross_book_dispersion == pytest.approx(
        SINGLE_ANCHOR_DISPERSION_PRIOR, abs=1e-9
    )
    assert corr_res.sigma_p > agree_res.sigma_p
    assert corr_res.sigma_p == pytest.approx(one_res.sigma_p, abs=1e-4)


def test_ht_ah_ht_ou_inversion_and_soft_anchor_leak_fix() -> None:
    """Slice 5 (Ex-V4-4(3)): HT-AH/HT-OU invert alpha_ht; soft HT never unlocks."""
    for cid in ("47", "3", "31"):
        assert f"srct:ht_ah:{cid}" in SHARP_AH_OU_WEIGHTS
        assert f"srct:ht_ou:{cid}" in SHARP_AH_OU_WEIGHTS
    assert "srct:ht_ah:8" in SOFT_BOOKMAKER_IDS
    assert "srct:ht_ou:8" in SOFT_BOOKMAKER_IDS

    lam_h, lam_a = 1.65, 1.15
    true_alpha = 1.34 / (lam_h + lam_a)
    ht_ref = ScoreMatrix.from_lambdas(lam_h * true_alpha, lam_a * true_alpha)
    p_ht_ou = _ou_fair_over_prob(ht_ref, 1.25)
    p_ht_ah = _ah_fair_home_prob(ht_ref, -0.25)
    base_ft = _coherent_bundle("ht-test", lam_h, lam_a, ah_line=-0.5, ou_line=2.75)

    def _ht_pair(
        book_prefix: str, obs: datetime
    ) -> tuple[tuple[BookLineQuote, ...], tuple[BookLineQuote, ...]]:
        return (
            (
                BookLineQuote(
                    f"srct:ht_ah:{book_prefix}",
                    -0.25,
                    1 / p_ht_ah,
                    1 / (1 - p_ht_ah),
                    obs,
                ),
            ),
            (
                BookLineQuote(
                    f"srct:ht_ou:{book_prefix}",
                    1.25,
                    1 / p_ht_ou,
                    1 / (1 - p_ht_ou),
                    obs,
                ),
            ),
        )

    ht_ah_47, ht_ou_47 = _ht_pair("47", _FRESH)
    solved = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-sharp",
            decision_clock=_DECISION,
            quotes_1x2=base_ft.quotes_1x2,
            quotes_ah=base_ft.quotes_ah,
            quotes_ou=base_ft.quotes_ou,
            quotes_ht_ah=ht_ah_47,
            quotes_ht_ou=ht_ou_47,
        )
    )
    assert solved is not None
    assert solved.ht_source == "market"
    assert "ht" in solved.market_dims
    assert solved.alpha_ht == pytest.approx(true_alpha, abs=0.005)
    assert solved.verdict("hafu", "hh").identifiable is True

    no_ht = solve_pricing_kernel(base_ft)
    assert no_ht is not None
    assert no_ht.ht_source == "prior"
    assert no_ht.verdict("hafu", "hh").identifiable is False
    assert no_ht.verdict("hafu", "hh").reason == "half_anchor_missing"

    stale_ah, stale_ou = _ht_pair("47", _DECISION - timedelta(minutes=35))
    stale_ht = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="ht-stale",
            decision_clock=_DECISION,
            quotes_1x2=base_ft.quotes_1x2,
            quotes_ah=base_ft.quotes_ah,
            quotes_ou=base_ft.quotes_ou,
            quotes_ht_ah=stale_ah,
            quotes_ht_ou=stale_ou,
        )
    )
    assert stale_ht is not None
    assert stale_ht.ht_source == "prior"
    assert stale_ht.verdict("hafu", "hh").identifiable is False

    # Soft HT quotes MUST NEVER unlock HAFU, even with allow_soft_fallback=True.
    soft_ah, soft_ou = _ht_pair("8", _FRESH)
    soft_ht_with_sharp_ft = MarketQuotesBundle(
        fixture_key="ht-soft-leak-1",
        decision_clock=_DECISION,
        quotes_1x2=base_ft.quotes_1x2,
        quotes_ah=base_ft.quotes_ah,
        quotes_ou=base_ft.quotes_ou,
        quotes_ht_ah=soft_ah,
        quotes_ht_ou=soft_ou,
    )
    for allow_soft in (False, True):
        leaked = solve_pricing_kernel(
            soft_ht_with_sharp_ft, allow_soft_fallback=allow_soft
        )
        assert leaked is not None
        assert leaked.ht_source == "prior"
        assert "ht" not in leaked.market_dims
        assert leaked.verdict("hafu", "hh").identifiable is False

    soft_all = MarketQuotesBundle(
        fixture_key="ht-soft-leak-2",
        decision_clock=_DECISION,
        quotes_1x2=(Book1X2Quote("srct:1x2:8", 1.90, 3.40, 4.10, _FRESH),),
        quotes_ht_ah=soft_ah,
        quotes_ht_ou=soft_ou,
    )
    soft_only_res = solve_pricing_kernel(soft_all, allow_soft_fallback=True)
    assert soft_only_res is not None
    assert soft_only_res.ht_source == "prior"
    assert "ht" not in soft_only_res.market_dims
    assert soft_only_res.verdict("hafu", "hh").identifiable is False


def test_ht_ah_ht_ou_duckdb_and_pages_data_wiring() -> None:
    """Slice 5: kernel_reads (DuckDB + from_pages) and build_market_bundle wire HT."""
    lam_h, lam_a = 1.65, 1.15
    true_alpha = 1.34 / (lam_h + lam_a)
    ft_ref = ScoreMatrix.from_lambdas(lam_h, lam_a)
    ht_ref = ScoreMatrix.from_lambdas(lam_h * true_alpha, lam_a * true_alpha)
    ft_had = ft_ref.had()
    ft_ah_w = _ah_fair_home_prob(ft_ref, -0.5)
    ft_ou_w = _ou_fair_over_prob(ft_ref, 2.75)
    p_ht_ah = _ah_fair_home_prob(ht_ref, -0.25)
    p_ht_ou = _ou_fair_over_prob(ht_ref, 1.25)

    dcon = duckdb.connect(":memory:")
    try:
        dcon.execute(
            """
            CREATE TABLE odds_change_event (
                sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
                published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,
                kickoff TIMESTAMPTZ, source_order INT,
                odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,
                line DOUBLE, home_water DOUBLE, away_water DOUBLE, status VARCHAR,
                published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
                identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
            );
            CREATE TABLE market_quote (
                sid VARCHAR, market VARCHAR, cid VARCHAR, bookmaker_id VARCHAR,
                observed_at TIMESTAMPTZ, open_at TIMESTAMPTZ, latest_phase VARCHAR,
                open_line DOUBLE, open_home_water DOUBLE, open_away_water DOUBLE,
                latest_line DOUBLE, latest_home_water DOUBLE, latest_away_water DOUBLE,
                close_line DOUBLE, close_home_water DOUBLE, close_away_water DOUBLE,
                published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
                identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
            );
            """
        )
        fut = _DECISION + timedelta(seconds=10)
        dcon.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('777', 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
             ?, ?, ?, NULL, NULL, NULL, '即'),
            ('777', 'srct:ah:47', 'ah', ?, ?, NULL, 1,
             NULL, NULL, NULL, 0.5, ?, ?, '即'),
            ('777', 'srct:ou:47', 'ou', ?, ?, NULL, 1,
             NULL, NULL, NULL, 2.75, ?, ?, '即'),
            ('777', 'srct:ht_ah:47', 'ht_ah', ?, ?, NULL, 1,
             NULL, NULL, NULL, 0.25, ?, ?, '即'),
            ('777', 'srct:ht_ou:47', 'ht_ou', ?, ?, NULL, 1,
             NULL, NULL, NULL, 1.25, ?, ?, '即'),
            ('777', 'srct:ht_ou:47', 'ht_ou', ?, ?, NULL, 2,
             NULL, NULL, NULL, -1.0, 0.90, 0.90, '即'),
            ('777', 'srct:ht_ou:47', 'ht_ou', ?, ?, NULL, 3,
             NULL, NULL, NULL, 0.5, 0.90, 0.90, '即')
            """,
            [
                _FRESH,
                _FRESH,
                1 / ft_had["h"],
                1 / ft_had["d"],
                1 / ft_had["a"],
                _FRESH,
                _FRESH,
                1 / ft_ah_w - 1,
                1 / (1 - ft_ah_w) - 1,
                _FRESH,
                _FRESH,
                1 / ft_ou_w - 1,
                1 / (1 - ft_ou_w) - 1,
                _FRESH,
                _FRESH,
                1 / p_ht_ah - 1,
                1 / (1 - p_ht_ah) - 1,
                _FRESH,
                _FRESH,
                1 / p_ht_ou - 1,
                1 / (1 - p_ht_ou) - 1,
                _FRESH,
                _FRESH,
                fut,
                fut,
            ],
        )
        k_in = kernel_reads.fetch_kernel_market_inputs_bulk(
            dcon, ["777"], as_of_utc=_DECISION, evidence_grade=EvidenceGrade.STRICT
        )["777"]
        assert len(k_in.quotes_ht_ah) == 1
        assert k_in.quotes_ht_ah[0].line == pytest.approx(-0.25)
        assert k_in.quotes_ht_ah[0].side_a_odds == pytest.approx(1 / p_ht_ah, rel=1e-6)
        assert len(k_in.quotes_ht_ou) == 1
        assert k_in.quotes_ht_ou[0].line == pytest.approx(1.25)
        e2e = solve_pricing_kernel(
            build_market_bundle("777", k_in, decision_clock=_DECISION)
        )
        assert e2e is not None
        assert e2e.ht_source == "market"
        assert e2e.alpha_ht == pytest.approx(true_alpha, abs=0.005)
        assert e2e.verdict("hafu", "hh").identifiable is True

        dcon.execute("DELETE FROM odds_change_event")
        dcon.execute(
            """
            INSERT INTO market_quote VALUES
            ('777', 'ht_ah', '47', 'srct:ht_ah:47', ?, ?, 'pre',
             0.25, 0.90, 0.90, 0.25, ?, ?, 0.0, 0.1, 0.1),
            ('777', 'ht_ou', '47', 'srct:ht_ou:47', ?, ?, 'pre',
             1.25, 0.90, 0.90, 1.25, ?, ?, 0.0, 0.1, 0.1)
            """,
            [
                _FRESH,
                _FRESH - timedelta(hours=1),
                1 / p_ht_ah - 1,
                1 / (1 - p_ht_ah) - 1,
                _FRESH,
                _FRESH - timedelta(hours=1),
                1 / p_ht_ou - 1,
                1 / (1 - p_ht_ou) - 1,
            ],
        )
        mq_in = kernel_reads.fetch_kernel_market_inputs_bulk(
            dcon, ["777"], as_of_utc=_DECISION, evidence_grade=EvidenceGrade.STRICT
        )["777"]
        assert mq_in.quotes_ht_ah[0].line == pytest.approx(-0.25)
        assert mq_in.quotes_ht_ou[0].line == pytest.approx(1.25)
    finally:
        dcon.close()

    target = supply.Target(
        fid=1,
        sid="777",
        confirmed_at=_FRESH - timedelta(hours=1),
        kickoff=_DECISION + timedelta(hours=2),
        cutoff=_DECISION,
    )
    pages = {
        1: {
            "ht_ah": supply.Page(
                target=target,
                market="ht_ah",
                requested=_FRESH - timedelta(seconds=2),
                received=_FRESH,
                published=_FRESH,
                digest="a" * 64,
                ref="raw:ht_ah",
                prices=(
                    supply.Price(
                        bookmaker="srct:ht_ah:47",
                        values=(0.25, 1 / p_ht_ah - 1, 1 / (1 - p_ht_ah) - 1),
                    ),
                ),
            ),
            "ht_ou": supply.Page(
                target=target,
                market="ht_ou",
                requested=_FRESH - timedelta(seconds=2),
                received=_FRESH,
                published=_FRESH,
                digest="b" * 64,
                ref="raw:ht_ou",
                prices=(
                    supply.Price(
                        bookmaker="srct:ht_ou:47",
                        values=(1.25, 1 / p_ht_ou - 1, 1 / (1 - p_ht_ou) - 1),
                    ),
                ),
            ),
        }
    }
    page_in = kernel_reads.from_pages(pages)[1]
    assert page_in.quotes_ht_ah[0].line == pytest.approx(-0.25)
    assert page_in.quotes_ht_ou[0].line == pytest.approx(1.25)
    bundle = build_market_bundle("1", page_in, decision_clock=_DECISION)
    assert len(bundle.quotes_ht_ah) == 1
    assert len(bundle.quotes_ht_ou) == 1


def test_effective_independent_count_case_insensitive_correlation_keys() -> None:
    """Mixed-case correlation keys suppress copycats matched on lowercased owners."""
    n_eff = effective_independent_count(
        [("pinnacle", 1.0), ("crown", 0.70)],
        correlations={("Pinnacle", "Crown"): 0.99},
    )
    assert n_eff == pytest.approx(1.0)
    # Reversed order also matches case-insensitively.
    n_eff_rev = effective_independent_count(
        [("pinnacle", 1.0), ("crown", 0.70)],
        correlations={("CROWN", "pInNaClE"): 0.99},
    )
    assert n_eff_rev == pytest.approx(1.0)
