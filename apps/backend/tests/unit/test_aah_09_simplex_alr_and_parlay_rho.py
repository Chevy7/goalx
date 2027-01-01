"""Ticket 09 (Ex-A9): 2D ALR simplex nowcaster & common-mode parlay rho_stress."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.betting.parlay_optimizer import (
    ParlayLegNode,
    match_global_two_leg_parlays,
)
from goalx_backend.betting.pricing_gate import (
    CompanionPoolOption,
    CompanionPrimaryLeg,
    ParlayLegCorrelationMeta,
    SelectionCandidate,
    evaluate_two_leg_parlay,
    joint_parlay_uncertainty,
    rank_companion_legs,
    resolve_common_mode_rho_stress,
    resolve_max_pairwise_rho_stress,
)
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    PricingKernelResult,
    run_sharp_nowcaster,
)

_CUT = datetime(2026, 12, 31, 13, 0, tzinfo=UTC)


def _fair_1x2_odds(
    p_h: float, p_d: float, p_a: float, margin: float = 1.02
) -> tuple[float, float, float]:
    total = p_h + p_d + p_a
    return (
        margin / (p_h / total),
        margin / (p_d / total),
        margin / (p_a / total),
    )


def test_alr_nowcaster_simplex_and_velocity_conservation() -> None:
    """Home +5.0pp, Draw -0.8pp, Away -4.2pp conserves sum(p)=1 and sum(v)=0."""
    t_60 = _CUT - timedelta(minutes=60)
    t_45 = _CUT - timedelta(minutes=45)
    t_30 = _CUT - timedelta(minutes=30)
    t_15 = _CUT - timedelta(minutes=15)

    quotes_1x2 = (
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.450, 0.280, 0.270), t_60),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.450, 0.280, 0.270), t_60),
        Book1X2Quote("srct:1x2:474", *_fair_1x2_odds(0.450, 0.280, 0.270), t_60),
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.470, 0.277, 0.253), t_45),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.472, 0.276, 0.252), t_45),
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.488, 0.274, 0.238), t_30),
        Book1X2Quote("srct:1x2:474", *_fair_1x2_odds(0.490, 0.274, 0.236), t_30),
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.500, 0.272, 0.228), t_15),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.500, 0.272, 0.228), t_15),
        Book1X2Quote("srct:1x2:474", *_fair_1x2_odds(0.500, 0.272, 0.228), t_15),
    )

    now = run_sharp_nowcaster(quotes_1x2, cutoff=_CUT, window_minutes=60.0)
    assert now.latent_prob_1x2 is not None
    assert all(v > 0.0 for v in now.latent_prob_1x2.values())
    assert abs(sum(now.latent_prob_1x2.values()) - 1.0) < 1e-12

    vel = now.sharp_velocity_pp_per_15m
    assert vel["1x2_h"] > 0.0
    assert vel["1x2_a"] < 0.0
    assert abs(vel["1x2_h"] + vel["1x2_d"] + vel["1x2_a"]) < 1e-9
    assert now.synchronous_sharp_count == 3
    assert now.filtered_future_quotes == 0


def test_alr_nowcaster_deadband_and_future_sentinel_isolation() -> None:
    """In-deadband 1X2 ticks yield exact 0.0 velocities; future quotes have 0 effect."""
    t_45 = _CUT - timedelta(minutes=45)
    t_30 = _CUT - timedelta(minutes=30)
    t_15 = _CUT - timedelta(minutes=15)

    quiet_1x2 = (
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.4500, 0.2800, 0.2700), t_45),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.4508, 0.2796, 0.2696), t_30),
        Book1X2Quote("srct:1x2:474", *_fair_1x2_odds(0.4510, 0.2795, 0.2695), t_15),
    )
    quiet = run_sharp_nowcaster(quiet_1x2, cutoff=_CUT, window_minutes=60.0)
    assert quiet.latent_prob_1x2 is not None
    assert abs(sum(quiet.latent_prob_1x2.values()) - 1.0) < 1e-12
    assert quiet.sharp_velocity_pp_per_15m["1x2_h"] == 0.0
    assert quiet.sharp_velocity_pp_per_15m["1x2_d"] == 0.0
    assert quiet.sharp_velocity_pp_per_15m["1x2_a"] == 0.0
    assert quiet.max_abs_velocity_pp_per_15m == 0.0
    assert quiet.synchronous_sharp_count == 0

    t_future = _CUT + timedelta(seconds=1)
    polluted = run_sharp_nowcaster(
        (
            *quiet_1x2,
            Book1X2Quote(
                "srct:1x2:177", *_fair_1x2_odds(0.7500, 0.1500, 0.1000), t_future
            ),
        ),
        cutoff=_CUT,
        window_minutes=60.0,
    )
    assert polluted.filtered_future_quotes == 1
    assert polluted.latent_prob_1x2 == quiet.latent_prob_1x2
    assert polluted.sharp_velocity_pp_per_15m == quiet.sharp_velocity_pp_per_15m
    assert polluted.synchronous_sharp_count == quiet.synchronous_sharp_count


def test_alr_nowcaster_draw_inside_old_1d_deadband_still_conserves() -> None:
    """Home +5.0pp, Draw -0.15pp (inside 1D logit deadband), Away -4.85pp conserves."""
    t_60 = _CUT - timedelta(minutes=60)
    t_30 = _CUT - timedelta(minutes=30)
    t_15 = _CUT - timedelta(minutes=15)

    quotes_1x2 = (
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.4500, 0.2800, 0.2700), t_60),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.4500, 0.2800, 0.2700), t_60),
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.4780, 0.2792, 0.2428), t_30),
        Book1X2Quote("srct:1x2:177", *_fair_1x2_odds(0.5000, 0.2785, 0.2215), t_15),
        Book1X2Quote("srct:1x2:545", *_fair_1x2_odds(0.5000, 0.2785, 0.2215), t_15),
    )
    now = run_sharp_nowcaster(quotes_1x2, cutoff=_CUT, window_minutes=60.0)
    assert now.latent_prob_1x2 is not None
    assert all(v > 0.0 for v in now.latent_prob_1x2.values())
    assert abs(sum(now.latent_prob_1x2.values()) - 1.0) < 1e-12
    vel = now.sharp_velocity_pp_per_15m
    assert abs(vel["1x2_h"] + vel["1x2_d"] + vel["1x2_a"]) < 1e-9
    assert vel["1x2_d"] != 0.0


def test_resolve_common_mode_rho_stress_tiers_and_no_dilution() -> None:
    """Layered common-mode floors and max(explicit, floor) preservation."""
    epl_a = ParlayLegCorrelationMeta(
        fixture_id=101,
        competition="EPL",
        business_date="2026-12-31",
        calibration_cell_key="Cell_A",
        stadium_cluster="london",
    )
    epl_b_same_both = ParlayLegCorrelationMeta(
        fixture_id=102,
        competition="EPL",
        business_date="2026-12-31",
        calibration_cell_key="Cell_A",
        stadium_cluster="manchester",
    )
    epl_c_same_comp_date = ParlayLegCorrelationMeta(
        fixture_id=103,
        competition="EPL",
        business_date="2026-12-31",
        calibration_cell_key="Cell_B",
    )
    laliga_same_cell = ParlayLegCorrelationMeta(
        fixture_id=104,
        competition="LaLiga",
        business_date="2027-01-01",
        calibration_cell_key="Cell_A",
    )
    bundes_same_stadium = ParlayLegCorrelationMeta(
        fixture_id=105,
        competition="Bundesliga",
        business_date="2027-01-02",
        calibration_cell_key="Cell_C",
        stadium_cluster="london",
    )
    serie_a_other = ParlayLegCorrelationMeta(
        fixture_id=106,
        competition="SerieA",
        business_date="2027-01-03",
        calibration_cell_key="Cell_D",
        stadium_cluster="milan",
    )

    # Missing metadata preserves explicit rho_stress (backward compatible).
    assert resolve_common_mode_rho_stress(None, None) == 0.0
    assert resolve_common_mode_rho_stress(epl_a, None, explicit_rho_stress=0.12) == 0.12
    assert resolve_common_mode_rho_stress(None, epl_a, explicit_rho_stress=0.05) == 0.05

    # Cross-match base floor when metadata exists without elevated matches.
    assert resolve_common_mode_rho_stress(epl_a, serie_a_other) == pytest.approx(0.03)

    # Single elevated conditions -> >= 0.08.
    assert resolve_common_mode_rho_stress(epl_a, epl_c_same_comp_date) == pytest.approx(
        0.08
    )
    assert resolve_common_mode_rho_stress(epl_a, laliga_same_cell) == pytest.approx(
        0.08
    )
    assert resolve_common_mode_rho_stress(epl_a, bundes_same_stadium) == pytest.approx(
        0.08
    )

    # Multiple elevated conditions simultaneously -> supremum 0.10.
    assert resolve_common_mode_rho_stress(epl_a, epl_b_same_both) == pytest.approx(0.10)

    # Explicit higher rho_stress is NEVER diluted downward.
    assert (
        resolve_common_mode_rho_stress(epl_a, epl_b_same_both, explicit_rho_stress=0.25)
        == 0.25
    )

    # Multi-leg pairwise supremum.
    assert resolve_max_pairwise_rho_stress(
        [epl_a, serie_a_other, epl_b_same_both]
    ) == pytest.approx(0.10)
    assert (
        resolve_max_pairwise_rho_stress(
            [epl_a, serie_a_other, epl_b_same_both], explicit_rho_stress=0.25
        )
        == 0.25
    )

    # Out-of-range explicit rho_stress rejected.
    with pytest.raises(ValueError, match="rho_stress"):
        resolve_common_mode_rho_stress(epl_a, epl_b_same_both, explicit_rho_stress=1.1)
    with pytest.raises(ValueError, match="rho_stress"):
        resolve_common_mode_rho_stress(None, None, explicit_rho_stress=-0.01)


def test_common_mode_rho_stress_in_parlay_gate_companion_and_optimizer() -> None:
    """Two EPL same-day Cell_A legs get auto rho_stress >= 0.08 in all 3 entrypoints."""
    meta_a = ParlayLegCorrelationMeta(
        fixture_id=10,
        competition="EPL",
        business_date="2026-12-31",
        calibration_cell_key="Cell_A",
    )
    meta_b = ParlayLegCorrelationMeta(
        fixture_id=20,
        competition="EPL",
        business_date="2026-12-31",
        calibration_cell_key="Cell_A",
    )
    pre = _CUT - timedelta(minutes=5)
    stop = _CUT + timedelta(hours=2)

    indep_est = joint_parlay_uncertainty([0.55, 0.55], [0.02, 0.02], rho_stress=0.0)
    eff_rho = resolve_common_mode_rho_stress(meta_a, meta_b)
    assert eff_rho >= 0.08
    corr_est = joint_parlay_uncertainty([0.55, 0.55], [0.02, 0.02], rho_stress=eff_rho)
    assert corr_est.sigma_joint > indep_est.sigma_joint
    assert corr_est.p_joint_lower < indep_est.p_joint_lower

    # 1) evaluate_two_leg_parlay
    cand_a_no_meta = SelectionCandidate(
        fixture_id="10",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_point=0.55,
        sigma_p=0.02,
        decision_clock=_CUT,
        quote_observed_at=pre,
        salestop_utc=stop,
    )
    cand_b_no_meta = SelectionCandidate(
        fixture_id="20",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_point=0.55,
        sigma_p=0.02,
        decision_clock=_CUT,
        quote_observed_at=pre,
        salestop_utc=stop,
    )
    cand_a_meta = SelectionCandidate(
        fixture_id="10",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_point=0.55,
        sigma_p=0.02,
        decision_clock=_CUT,
        quote_observed_at=pre,
        salestop_utc=stop,
        correlation_meta=meta_a,
    )
    cand_b_meta = SelectionCandidate(
        fixture_id="20",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_point=0.55,
        sigma_p=0.02,
        decision_clock=_CUT,
        quote_observed_at=pre,
        salestop_utc=stop,
        correlation_meta=meta_b,
    )
    res_indep = evaluate_two_leg_parlay(cand_a_no_meta, cand_b_no_meta, stake=100.0)
    res_corr = evaluate_two_leg_parlay(cand_a_meta, cand_b_meta, stake=100.0)
    assert res_corr.admitted is True
    assert res_corr.p_joint_conservative == pytest.approx(
        round(corr_est.p_joint_lower, 6), abs=1e-6
    )
    assert res_corr.p_joint_conservative < res_indep.p_joint_conservative

    # Explicit rho_stress=0.25 preserved untouched (never lowered to 0.10).
    res_explicit = evaluate_two_leg_parlay(
        cand_a_meta, cand_b_meta, stake=100.0, rho_stress=0.25
    )
    exp_est = joint_parlay_uncertainty([0.55, 0.55], [0.02, 0.02], rho_stress=0.25)
    assert res_explicit.p_joint_conservative == pytest.approx(
        round(exp_est.p_joint_lower, 6), abs=1e-6
    )
    assert res_explicit.p_joint_conservative < res_corr.p_joint_conservative

    # 2) rank_companion_legs
    p_cons = 0.55 - 1.5 * 0.02
    ranked_indep = rank_companion_legs(
        CompanionPrimaryLeg(
            fixture_id=10,
            business_date="2026-12-31",
            market_code="had",
            selection_code="h",
            odds=2.05,
            p_conservative=p_cons,
            p_hat=0.55,
            sigma_p=0.02,
        ),
        [
            CompanionPoolOption(
                fixture_id=20,
                match_code="周四020",
                business_date="2026-12-31",
                home_team="TeamC",
                away_team="TeamD",
                kickoff_utc=stop.isoformat(),
                market_code="had",
                selection_code="h",
                odds=2.05,
                p_conservative=p_cons,
                p_hat=0.55,
                sigma_p=0.02,
            )
        ],
        stake=100.0,
    )
    ranked_corr = rank_companion_legs(
        CompanionPrimaryLeg(
            fixture_id=10,
            business_date="2026-12-31",
            market_code="had",
            selection_code="h",
            odds=2.05,
            p_conservative=p_cons,
            p_hat=0.55,
            sigma_p=0.02,
            correlation_meta=meta_a,
        ),
        [
            CompanionPoolOption(
                fixture_id=20,
                match_code="周四020",
                business_date="2026-12-31",
                home_team="TeamC",
                away_team="TeamD",
                kickoff_utc=stop.isoformat(),
                market_code="had",
                selection_code="h",
                odds=2.05,
                p_conservative=p_cons,
                p_hat=0.55,
                sigma_p=0.02,
                correlation_meta=meta_b,
            )
        ],
        stake=100.0,
    )
    assert len(ranked_indep) == 1
    assert len(ranked_corr) == 1
    assert ranked_corr[0].joint_p_conservative < ranked_indep[0].joint_p_conservative
    assert ranked_corr[0].joint_p_conservative == pytest.approx(
        round(corr_est.p_joint_lower, 6), abs=1e-6
    )

    # 3) match_global_two_leg_parlays
    node_a_no = ParlayLegNode(
        leg_ref="A",
        fixture_id=10,
        business_date="2026-12-31",
        home_team="TeamA",
        away_team="TeamB",
        kickoff_utc=stop,
        menu_batch_id="batch-1",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_hat=0.55,
        sigma_p=0.02,
    )
    node_b_no = ParlayLegNode(
        leg_ref="B",
        fixture_id=20,
        business_date="2026-12-31",
        home_team="TeamC",
        away_team="TeamD",
        kickoff_utc=stop + timedelta(hours=3),
        menu_batch_id="batch-1",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_hat=0.55,
        sigma_p=0.02,
    )
    node_a_meta = ParlayLegNode(
        leg_ref="A",
        fixture_id=10,
        business_date="2026-12-31",
        home_team="TeamA",
        away_team="TeamB",
        kickoff_utc=stop,
        menu_batch_id="batch-1",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_hat=0.55,
        sigma_p=0.02,
        correlation_meta=meta_a,
    )
    node_b_meta = ParlayLegNode(
        leg_ref="B",
        fixture_id=20,
        business_date="2026-12-31",
        home_team="TeamC",
        away_team="TeamD",
        kickoff_utc=stop + timedelta(hours=3),
        menu_batch_id="batch-1",
        market_code="had",
        selection_code="h",
        odds=2.05,
        p_hat=0.55,
        sigma_p=0.02,
        correlation_meta=meta_b,
    )
    match_indep = match_global_two_leg_parlays([node_a_no, node_b_no], stake_yuan=100)
    match_corr = match_global_two_leg_parlays(
        [node_a_meta, node_b_meta], stake_yuan=100
    )
    match_explicit = match_global_two_leg_parlays(
        [node_a_meta, node_b_meta], stake_yuan=100, rho_stress=0.25
    )
    assert len(match_indep) == 1
    assert len(match_corr) == 1
    assert len(match_explicit) == 1
    assert match_corr[0].p_joint_lower < match_indep[0].p_joint_lower
    assert match_corr[0].p_joint_lower == pytest.approx(
        round(corr_est.p_joint_lower, 6), abs=1e-6
    )
    assert match_explicit[0].p_joint_lower == pytest.approx(
        round(exp_est.p_joint_lower, 6), abs=1e-6
    )
    assert match_explicit[0].p_joint_lower < match_corr[0].p_joint_lower


def _make_asym_ht_kernel(
    *,
    cut: datetime,
    alpha_ht_home: float,
    alpha_ht_away: float,
    kappa: float = 0.09,
) -> PricingKernelResult:
    from dataclasses import replace

    from goalx_backend.modelling.pricing_kernel import (
        BookLineQuote,
        MarketQuotesBundle,
        _ah_fair_home_prob,
        _ou_fair_over_prob,
        solve_pricing_kernel,
    )
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    obs = cut - timedelta(minutes=2)
    ft_ref = ScoreMatrix.from_lambdas(1.40, 1.40)
    had = ft_ref.had()
    p_ah = _ah_fair_home_prob(ft_ref, -0.5)
    p_ou = _ou_fair_over_prob(ft_ref, 2.75)
    ht_ref = ScoreMatrix.from_lambdas(1.40 * alpha_ht_home, 1.40 * alpha_ht_away)
    p_ht_ah = _ah_fair_home_prob(ht_ref, -0.5)
    p_ht_ou = _ou_fair_over_prob(ht_ref, 1.25)
    solved = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="f-asym",
            decision_clock=cut,
            quotes_1x2=(
                Book1X2Quote(
                    "srct:1x2:177", 1 / had["h"], 1 / had["d"], 1 / had["a"], obs
                ),
            ),
            quotes_ah=(
                BookLineQuote("srct:ah:47", -0.5, 1 / p_ah, 1 / (1 - p_ah), obs),
            ),
            quotes_ou=(
                BookLineQuote("srct:ou:47", 2.75, 1 / p_ou, 1 / (1 - p_ou), obs),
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
    mat = ScoreMatrix.from_overdispersed(1.40, 1.40, rho=0.0, overdispersion=kappa)
    return replace(
        solved,
        lam_home=1.40,
        lam_away=1.40,
        rho=0.0,
        alpha_ht=0.45,
        alpha_ht_home=alpha_ht_home,
        alpha_ht_away=alpha_ht_away,
        kappa=kappa,
        matrix=mat,
    )


def test_asymmetric_half_split_adverse_diagnostic_pool_margin_and_overdispersed() -> (
    None
):
    """Ex-R3 Seam 1: 非对称半场拆分透传至 adverse/灰阶/htft6 且校准扰动保留 kappa。"""
    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.modelling import calibrated
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    now = datetime(2026, 12, 31, 13, 0, tzinfo=UTC)
    prev_at = now - timedelta(minutes=15)
    k_prev = _make_asym_ht_kernel(
        cut=prev_at, alpha_ht_home=0.54, alpha_ht_away=0.36, kappa=0.09
    )
    k_curr = _make_asym_ht_kernel(
        cut=now, alpha_ht_home=0.36, alpha_ht_away=0.54, kappa=0.09
    )
    assert k_prev.alpha_ht == k_curr.alpha_ht == 0.45
    assert k_curr.half_split == (0.36, 0.54)

    target = supply.Target(
        fid=1,
        sid="9901",
        confirmed_at=prev_at - timedelta(hours=2),
        kickoff=now + timedelta(hours=3),
        cutoff=now + timedelta(hours=1),
        teams=("Home", "Away", "英超"),
    )
    p_prev = supply.Page(
        target=target,
        market="1x2",
        requested=prev_at,
        received=prev_at,
        published=prev_at,
        digest="a" * 64,
        ref="srct/1",
        prices=(supply.Price(bookmaker="srct:1x2:177", values=(2.4, 3.3, 2.8)),),
    )
    p_curr = p_prev.model_copy(update={"requested": now, "received": now})
    play = supply.Play(
        status="Selling",
        single=True,
        parlay=True,
        change=prev_at,
        closes=None,
        line=None,
        prices={"hh": 4.10},
    )
    prior_listing = supply.Listing(
        kickoff=now + timedelta(hours=3),
        business_date="2026-12-31",
        code="周四001",
        on_sale=True,
        home="Home",
        away="Away",
        plays={"hafu": play},
    )
    ref = decision.Reference(
        pages={"1x2": p_curr},
        kernel=k_curr,
        previous=k_prev,
        previous_pages={"1x2": p_prev},
        prior_listing=prior_listing,
    )
    assert (k_prev.hafu()["hh"] - k_curr.hafu()["hh"]) > 0.07
    assert ref.adverse("hafu", "hh", play, None) is True

    diag = decision.build_diagnostic_reference(
        kernel=k_curr,
        market="hafu",
        code="hh",
        price=4.10,
        goal_line=None,
        anchor_book_count=2,
        blocking_reason_code="calibration_missing",
    )
    assert diag.consensus_prob_point == pytest.approx(
        round(k_curr.hafu()["hh"], 6), abs=1e-6
    )
    assert k_curr.pool_margin("htft6") == k_curr.hafu()
    assert k_curr.matrix.pool_margin("htft6", half_split=(0.36, 0.54)) == k_curr.hafu()

    # Overdispersed central perturbation retains kappa = 0.09 (not Poisson kappa = 0)
    bucket = calibrated.Bucket.of("ttg", 3.5, "tier1", 3.0, k_curr.market_dims)
    cell = calibrated.Cell(
        version="cal-od-v1",
        model=calibrated.MODEL,
        policy=k_curr.verdict("ttg", "0").policy_version,
        bucket=bucket,
        available=now - timedelta(days=1),
        expires=now + timedelta(days=7),
        floor=1e-6,
        shocks=((0.12, 0.12, 0.0, 0.0),),
        validated=True,
    )
    est_od = calibrated.estimate(k_curr, cell, "0", None, 0.0)
    assert est_od is not None
    lo_g = ScoreMatrix.from_overdispersed(
        1.40 * math.exp(-0.12),
        1.40 * math.exp(-0.12),
        rho=0.0,
        overdispersion=0.09,
    )
    hi_g = ScoreMatrix.from_overdispersed(
        1.40 * math.exp(0.12),
        1.40 * math.exp(0.12),
        rho=0.0,
        overdispersion=0.09,
    )
    expected_sigma_od = abs(hi_g.ttg()["0"] - lo_g.ttg()["0"]) / 2.0
    lo_pois = ScoreMatrix.from_lambdas(
        1.40 * math.exp(-0.12), 1.40 * math.exp(-0.12), rho=0.0
    )
    hi_pois = ScoreMatrix.from_lambdas(
        1.40 * math.exp(0.12), 1.40 * math.exp(0.12), rho=0.0
    )
    poisson_sigma = abs(hi_pois.ttg()["0"] - lo_pois.ttg()["0"]) / 2.0
    assert est_od.sigma == pytest.approx(expected_sigma_od, abs=1e-12)
    assert abs(est_od.sigma - poisson_sigma) > 1e-4


def _make_server_priced_entry(
    conn: object,
    fid: int,
    at: datetime,
    *,
    cell_key: str | None,
) -> object:
    import sqlite3

    from goalx_backend.betting import approval, decision
    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
    from goalx_backend.modelling.calibrated import Estimate

    assert isinstance(conn, sqlite3.Connection)
    page = approval.menu_receipt(conn, at)
    assert page is not None
    face = approval.official_face(conn, page, fid, at)
    assert face is not None
    odds = 2.25
    face.menu.markets["hhad"].prices["h"] = odds
    est = Estimate(0.48, 0.02, 0.46)
    val = Priced(
        status="priced",
        fixture_id=fid,
        market_code="hhad",
        selection_code="h",
        goal_line=-1,
        valuation_id=f"v-rho-{fid}",
        quote_version="q",
        calibration_version="cal-v1",
        policy_version="strict_change_5m",
        evidence_grade=EvidenceGrade.STRICT,
        model_version="m1-joint-v1",
        data_version="data",
        decision_cutoff_utc=at,
        quote_published_at_utc=at,
        local_received_at_utc=at,
        quote_confirmed_at_utc=at,
        reference_anchor_at_utc=at,
        effective_salestop_utc=face.stop("hhad"),
        reasons=(),
        quoted_odds=odds,
        p_hat=0.48,
        sigma_p=est.sigma,
        p_feasible_min=est.feasible,
        p_lower=est.lower,
        ev_point=odds * 0.48 - 1,
        ev_lower=odds * est.lower - 1,
        ev_upper=odds * est.upper - 1,
        single_eligible=True,
        parlay_eligible=True,
    )
    ms = int(at.timestamp() * 1000)
    proof = decision.saleable.DecisionEvidence(ms + 60000, ms, False, ms, ms, ms)
    return decision.Entry(val, face, proof, calibration_cell_key=cell_key)


def _seed_two_epl_fixtures(
    db_path: object, at: datetime, shared_cell: str
) -> list[dict[str, object]]:
    from pathlib import Path

    from goalx_backend import db as db_mod
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.models import Tier

    assert isinstance(db_path, Path)
    conn = db_mod.connect(db_path)
    db_mod.migrate(conn)
    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    teams = [
        fx_store.upsert_team(conn, n) for n in ("TeamA", "TeamB", "TeamC", "TeamD")
    ]
    fid1 = fx_store.upsert_fixture(
        conn, comp_id, "2026-10-17T15:00:00+00:00", teams[0], teams[1]
    )
    fid2 = fx_store.upsert_fixture(
        conn, comp_id, "2026-10-17T18:00:00+00:00", teams[2], teams[3]
    )
    assert (fid1, fid2) == (1, 2)
    conn.commit()
    e1 = _make_server_priced_entry(conn, 1, at, cell_key=shared_cell)
    e2 = _make_server_priced_entry(conn, 2, at, cell_key=shared_cell)
    refs = [e.value.ref().model_dump(mode="json") for e in (e1, e2)]  # type: ignore[attr-defined]
    conn.close()
    return refs


def _assert_workstation_ui_parlay_optimize_rho(
    client: object,
    base_legs: list[dict[str, object]],
    p_lower_010: float,
    p_lower_008: float,
) -> None:
    from fastapi.testclient import TestClient

    assert isinstance(client, TestClient)
    ui_legs = [
        {k: v for k, v in leg.items() if k != "calibration_cell_key"}
        for leg in base_legs
    ]
    po_ui_010 = client.post(
        "/api/v1/bets/parlay-optimize",
        json={"mode": "paper", "stake_yuan": 100, "legs": ui_legs},
    )
    assert po_ui_010.status_code == 200, po_ui_010.text
    assert po_ui_010.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
        round(p_lower_010, 6), abs=1e-6
    )

    ui_cross_comp_same_cell = [ui_legs[0], ui_legs[1] | {"competition": "德甲"}]
    po_ui_008 = client.post(
        "/api/v1/bets/parlay-optimize",
        json={"mode": "paper", "stake_yuan": 100, "legs": ui_cross_comp_same_cell},
    )
    assert po_ui_008.status_code == 200, po_ui_008.text
    assert po_ui_008.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
        round(p_lower_008, 6), abs=1e-6
    )


@pytest.mark.usefixtures("official_page")
def test_http_parlay_routes_auto_inject_common_mode_rho_stress(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-R3 Seam 2: 三大在线串关路由不传 rho_stress 即自动注入分层共模相关压力。"""
    from pathlib import Path

    from fastapi.testclient import TestClient

    from goalx_backend.betting import decision
    from goalx_backend.config import Settings
    from goalx_backend.main import create_app

    assert isinstance(tmp_path, Path)
    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    db_path = tmp_path / "rho_routes.sqlite"
    shared_cell = "cal-v1:hhad|b1|tier1|h3|d:1x2,ah,ou"
    refs = _seed_two_epl_fixtures(db_path, at, shared_cell)

    def _book(c: object, cut: datetime, ids: object = None) -> dict[object, object]:
        return {
            (1, "hhad", "h"): _make_server_priced_entry(
                c, 1, cut, cell_key=shared_cell
            ),
            (2, "hhad", "h"): _make_server_priced_entry(
                c, 2, cut, cell_key=shared_cell
            ),
        }

    monkeypatch.setattr(decision, "read_book", _book)
    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    est_indep = joint_parlay_uncertainty([0.48, 0.48], [0.02, 0.02], rho_stress=0.0)
    est_008 = joint_parlay_uncertainty([0.48, 0.48], [0.02, 0.02], rho_stress=0.08)
    est_010 = joint_parlay_uncertainty([0.48, 0.48], [0.02, 0.02], rho_stress=0.10)
    est_003 = joint_parlay_uncertainty([0.48, 0.48], [0.02, 0.02], rho_stress=0.03)
    est_025 = joint_parlay_uncertainty([0.48, 0.48], [0.02, 0.02], rho_stress=0.25)

    with TestClient(create_app(settings=settings)) as client:
        # 1. /api/v1/bets/ticket-valuation (2-leg multi-factor 0.10 vs 1-leg single)
        tv = client.post(
            "/api/v1/bets/ticket-valuation",
            json={"ticket_id": "tv-2", "legs": refs, "stake": 2},
        )
        assert tv.status_code == 200, tv.text
        tv_body = tv.json()
        assert tv_body["sigma_p"] == pytest.approx(est_010.sigma_joint, abs=1e-9)
        assert tv_body["sigma_p"] > est_indep.sigma_joint
        assert tv_body["p_lower"] == pytest.approx(est_010.p_joint_lower, abs=1e-9)

        tv_single = client.post(
            "/api/v1/bets/ticket-valuation",
            json={"ticket_id": "tv-1", "legs": refs[:1], "stake": 2},
        )
        assert tv_single.status_code == 200
        assert tv_single.json()["p_lower"] == pytest.approx(0.45, abs=1e-9)

        # 2. /api/v1/bets/companion-legs (no rho_stress parameter)
        comp = client.post(
            "/api/v1/bets/companion-legs",
            json={"primary": refs[0], "stake": 2},
        )
        assert comp.status_code == 200, comp.text
        cand = comp.json()["candidates"][0]
        assert cand["joint_p_conservative"] == pytest.approx(
            est_010.p_joint_lower, abs=1e-9
        )

        # 3. /api/v1/bets/parlay-optimize (DB competition lookup + 0.10/0.08/0.03/0.25)
        base_legs = [
            {
                "leg_ref": "L1",
                "fixture_id": 1,
                "business_date": "2026-10-17",
                "home_team": "TeamA",
                "away_team": "TeamB",
                "kickoff_utc": "2026-10-17T15:00:00Z",
                "menu_batch_id": "b1",
                "market_code": "hhad",
                "selection_code": "h",
                "goal_line": -1.0,
                "odds": 2.25,
                "p_hat": 0.48,
                "sigma_p": 0.02,
                "calibration_cell_key": shared_cell,
            },
            {
                "leg_ref": "L2",
                "fixture_id": 2,
                "business_date": "2026-10-17",
                "home_team": "TeamC",
                "away_team": "TeamD",
                "kickoff_utc": "2026-10-17T18:00:00Z",
                "menu_batch_id": "b1",
                "market_code": "hhad",
                "selection_code": "h",
                "goal_line": -1.0,
                "odds": 2.25,
                "p_hat": 0.48,
                "sigma_p": 0.02,
                "calibration_cell_key": shared_cell,
            },
        ]
        _assert_workstation_ui_parlay_optimize_rho(
            client, base_legs, est_010.p_joint_lower, est_008.p_joint_lower
        )

        # Omitted competition -> resolved from DB ("英超") + shared cell -> 0.10
        po_010 = client.post(
            "/api/v1/bets/parlay-optimize",
            json={"mode": "paper", "stake_yuan": 100, "legs": base_legs},
        )
        assert po_010.status_code == 200, po_010.text
        assert po_010.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
            round(est_010.p_joint_lower, 6), abs=1e-6
        )

        # Different cell, same DB competition + date -> 0.08
        legs_008 = [base_legs[0], base_legs[1] | {"calibration_cell_key": "other-cell"}]
        po_008 = client.post(
            "/api/v1/bets/parlay-optimize",
            json={"mode": "paper", "stake_yuan": 100, "legs": legs_008},
        )
        assert po_008.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
            round(est_008.p_joint_lower, 6), abs=1e-6
        )

        # Cross-competition ("西甲") + different cell -> 0.03
        legs_003 = [
            base_legs[0],
            base_legs[1]
            | {"competition": "西甲", "calibration_cell_key": "other-cell"},
        ]
        po_003 = client.post(
            "/api/v1/bets/parlay-optimize",
            json={"mode": "paper", "stake_yuan": 100, "legs": legs_003},
        )
        assert po_003.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
            round(est_003.p_joint_lower, 6), abs=1e-6
        )

        # Explicit higher rho_stress=0.25 -> preserved, never diluted downward
        po_025 = client.post(
            "/api/v1/bets/parlay-optimize",
            json={
                "mode": "paper",
                "stake_yuan": 100,
                "rho_stress": 0.25,
                "legs": base_legs,
            },
        )
        assert po_025.json()["matched_parlays"][0]["p_joint_lower"] == pytest.approx(
            round(est_025.p_joint_lower, 6), abs=1e-6
        )


def _write_test_cal_artifact(cal_path: object, at: datetime) -> None:
    from pathlib import Path

    from goalx_backend.modelling import calibrated

    assert isinstance(cal_path, Path)
    bucket = calibrated.Bucket("hhad", 1, "tier1", 3, ("1x2", "ah", "ou"))
    cell = calibrated.Cell(
        version="cal-v1",
        model=calibrated.MODEL,
        policy="m1-joint-v1:strict_change_5m:v7",
        bucket=bucket,
        available=at - timedelta(days=30),
        expires=at + timedelta(days=30),
        floor=0.015,
        shocks=((0.02, -0.01, 0.0, 0.0),),
        validated=True,
        support_matches=500,
        support_weeks=40,
    )
    art = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version="m1-joint-v1:strict_change_5m:v7",
        train_window_bounds=(
            (at - timedelta(days=120)).isoformat(),
            (at - timedelta(days=31)).isoformat(),
        ),
        touch_registration_id="touch-test-01",
        available=at - timedelta(days=30),
        expires=at + timedelta(days=30),
        cells={bucket: cell},
    )
    calibrated.write_calibration_artifact(cal_path, art)


def _seed_hhad_quotes_and_sale(db_path: object, at: datetime) -> None:
    from pathlib import Path

    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data.fixtures import (
        ObservationInput,
        SaleStatusInput,
        SnapshotInput,
    )
    from goalx_backend.db import connect

    assert isinstance(db_path, Path)
    at_iso = (at - timedelta(seconds=5)).isoformat(timespec="seconds")
    conn = connect(db_path)
    try:
        obs_id = fx_store.record_quote_observation(
            conn,
            ObservationInput(
                source="sporttery",
                observed_at=at_iso,
                source_updated_at=at_iso,
                raw_sha256="c" * 64,
                parse_version="test-v1",
            ),
        )
        for fid in (1, 2):
            fx_store.append_sale_status(
                conn,
                SaleStatusInput(
                    fixture_id=fid,
                    market_code="hhad",
                    sale_state="on_sale",
                    single_eligible=True,
                    observed_at=at_iso,
                    source_updated_at=at_iso,
                    observation_id=obs_id,
                ),
            )
            fx_store.insert_odds_snapshot(
                conn,
                SnapshotInput(
                    fixture_id=fid,
                    source="sporttery",
                    market_code="hhad",
                    selection_code="h",
                    odds=2.25,
                    captured_at=at_iso,
                    observed_at=at_iso,
                    source_updated_at=at_iso,
                    observation_id=obs_id,
                    meta={"goal_line": "-1"},
                ),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.usefixtures("official_page")
def test_create_bet_create_slip_and_auto_probe_forward_loaded_calibration(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /bets, POST /bet-slips, and auto-v2 forward loaded_calibration."""
    from pathlib import Path

    from fastapi.testclient import TestClient

    from goalx_backend.betting import auto_strategy as au
    from goalx_backend.betting import decision, probes
    from goalx_backend.config import Settings
    from goalx_backend.db import connect
    from goalx_backend.main import create_app
    from goalx_backend.modelling import calibrated

    assert isinstance(tmp_path, Path)
    at = datetime.now(UTC)
    db_path = tmp_path / "slip_cal.sqlite"
    shared_cell = "cal-v1:hhad|b1|tier1|h3|d:1x2,ah,ou"
    refs = _seed_two_epl_fixtures(db_path, at, shared_cell)
    _seed_hhad_quotes_and_sale(db_path, at)

    cal_path = tmp_path / "cal_artifact.json"
    _write_test_cal_artifact(cal_path, at)
    loaded_cal = calibrated.load_calibration_artifact(
        cal_path, expected_model=calibrated.MODEL
    )
    seen_loaded: list[bool] = []

    def _book_requiring_cal(
        c: object,
        cut: datetime,
        ids: object = None,
        *,
        loaded_calibration: object = None,
    ) -> dict[object, object]:
        seen_loaded.append(loaded_calibration is not None)
        if loaded_calibration is None:
            return {}
        return {
            (1, "hhad", "h"): _make_server_priced_entry(
                c, 1, cut, cell_key=shared_cell
            ),
            (2, "hhad", "h"): _make_server_priced_entry(
                c, 2, cut, cell_key=shared_cell
            ),
        }

    monkeypatch.setattr(decision, "read_book", _book_requiring_cal)
    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        calibration_artifact_path=cal_path,
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings=settings)) as client:
        create_resp = client.post(
            "/api/v1/bets",
            json={
                "mode": "paper",
                "stake": 2.0,
                "legs": [
                    {
                        "fixture_id": r["fixture_id"],
                        "market_code": r["market_code"],
                        "selection_code": r["selection_code"],
                        "goal_line": r["goal_line"],
                        "locked_odds": r["quoted_odds"],
                        "valuation_id": r["valuation_id"],
                    }
                    for r in refs
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        bet_id = create_resp.json()["id"]

        slip_resp = client.post(
            "/api/v1/bet-slips",
            json={"bet_ids": [bet_id]},
        )
        assert slip_resp.status_code == 201, slip_resp.text

    conn = connect(db_path)
    try:
        replay = probes.replay_calibration_probe(
            conn, anchor_at=at, loaded_calibration=loaded_cal
        )
        assert replay.candidates == 2
        outcome = au.place_single(
            conn,
            replay.picks[0],
            stake=2.0,
            request_id="auto-v2:test:cal:1:hhad",
            run_iso=at.isoformat(timespec="seconds"),
            reads=None,
            strategy_version="auto-v2",
            edge_source="calibration_probe",
            loaded_calibration=loaded_cal,
        )
        assert outcome == "placed"
    finally:
        conn.close()
    assert seen_loaded == [True, True, True, True]
