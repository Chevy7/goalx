"""Ticket 09 (Ex-A9): 2D ALR simplex nowcaster & common-mode parlay rho_stress."""

from __future__ import annotations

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
