"""
Ticket 07 / Ex-E7 verification suite:
- Quantified anti-draw "30" vs anti-draw shield
- pick9 C(14, 9) = 2,002 vectorized anti-crowding subset scorer
- After-tax NegBin log-utility actuarial wheel optimizer & joint tax invariant
- G3 = Option A auto-v2 share source admission gate
"""

from __future__ import annotations

import math
import sqlite3
from datetime import UTC, datetime

import pytest

from goalx_backend.betting import auto_strategy as au
from goalx_backend.betting import pool_strategy as ps
from goalx_backend.data.pool import (
    DIAGNOSTIC_PROXY_SHARE,
    MEASURED_SHARE_SOURCE,
    STRUCTURAL_P1_SHARE_SOURCE,
    PoolMatchView,
    PoolSelectionView,
)


def _mk_match(
    seq: int,
    probs: tuple[float, float, float],
    shares: tuple[float, float, float],
    *,
    home: str = "Home",
    away: str = "Away",
    league: str = "德甲",
    share_source: str = MEASURED_SHARE_SOURCE,
) -> PoolMatchView:
    codes = ("h", "d", "a")
    labels = ("胜", "平", "负")
    sels = [
        PoolSelectionView(
            code=c,
            label=lbl,
            prob=p,
            prob_source="joint_market",
            share=s,
            share_source=share_source,
            implied_odds=round(0.65 / s, 4) if s > 0 else None,
            ev=round(p * 0.65 / s - 1.0, 4) if s > 0 else None,
        )
        for c, lbl, p, s in zip(codes, labels, probs, shares, strict=True)
    ]
    return PoolMatchView(
        match_seq=seq,
        source_match_id=str(1000 + seq),
        league=league,
        kickoff_utc="2026-12-31T15:00:00Z",
        home_team=f"{home}{seq}",
        away_team=f"{away}{seq}",
        fixture_id=seq,
        probability_identified=True,
        probability_version="v1:test",
        selections=sels,
    )


def _ex_e7_slate() -> tuple[list[PoolMatchView], dict[int, float], dict[int, float]]:
    """
    Construct the 14-match Ex-E7 slate:
    - #1: Overhyped away giant (p_a=0.68, s_a=0.86, p/s=0.79, entry=93%)
    - #3: Bundesliga open attack (tau=3.25, H 41% / D 21% / A 38%, S 35% / 32% / 33%)
    - #7: Serie A cagey relegation (tau=1.95, H 36% / D 33% / A 31%, S 42% / 28% / 30%)
    - Remaining matches: realistic mix with several under-owned high-value games
    """
    specs: dict[
        int, tuple[tuple[float, float, float], tuple[float, float, float], str, float]
    ] = {
        1: ((0.14, 0.18, 0.68), (0.06, 0.08, 0.86), "英超", 2.9),
        2: ((0.52, 0.24, 0.24), (0.44, 0.28, 0.28), "英超", 2.7),
        3: ((0.41, 0.21, 0.38), (0.35, 0.32, 0.33), "德甲", 3.25),
        4: ((0.49, 0.25, 0.26), (0.39, 0.31, 0.30), "德甲", 3.1),
        5: ((0.46, 0.25, 0.29), (0.38, 0.30, 0.32), "西甲", 2.6),
        6: ((0.55, 0.22, 0.23), (0.43, 0.30, 0.27), "西甲", 2.8),
        7: ((0.36, 0.33, 0.31), (0.42, 0.28, 0.30), "意甲", 1.95),
        8: ((0.44, 0.26, 0.30), (0.36, 0.31, 0.33), "意甲", 2.4),
        9: ((0.58, 0.22, 0.20), (0.46, 0.27, 0.27), "法甲", 2.8),
        10: ((0.42, 0.26, 0.32), (0.33, 0.33, 0.34), "荷甲", 3.15),
        11: ((0.38, 0.27, 0.35), (0.32, 0.32, 0.36), "葡超", 2.5),
        12: ((0.50, 0.24, 0.26), (0.40, 0.30, 0.30), "英冠", 2.7),
        13: ((0.35, 0.29, 0.36), (0.34, 0.34, 0.32), "意甲", 2.2),
        14: ((0.47, 0.24, 0.29), (0.37, 0.31, 0.32), "德甲", 3.0),
    }
    views = [
        _mk_match(seq, probs, shares, league=league)
        for seq, (probs, shares, league, _tau) in sorted(specs.items())
    ]
    taus = {seq: tau for seq, (_p, _s, _lg, tau) in specs.items()}
    selection_probs = {
        1: 0.93,
        2: 0.68,
        3: 0.56,
        4: 0.61,
        5: 0.60,
        6: 0.62,
        7: 0.64,
        8: 0.58,
        9: 0.69,
        10: 0.52,
        11: 0.55,
        12: 0.63,
        13: 0.72,
        14: 0.67,
    }
    return views, taus, selection_probs


# ---- Slice 1: Quantified Anti-Draw "30" ----


def test_ex_e7_anti_draw_split_30_vs_shield() -> None:
    bundesliga = ps.classify_anti_draw_split(
        {"h": 0.41, "d": 0.21, "a": 0.38},
        {"h": 0.35, "d": 0.32, "a": 0.33},
        match_seq=3,
        expected_total_goals=3.25,
    )
    assert bundesliga.verdict == "anti_draw_split_30"
    assert bundesliga.recommended_double_codes == ("h", "a")
    assert bundesliga.recommended_digit_code == "30"
    assert bundesliga.r_d == pytest.approx(0.21 / 0.32, abs=1e-4)
    assert bundesliga.draw_overbuy_pp == pytest.approx(0.11, abs=1e-4)

    serie_a = ps.classify_anti_draw_split(
        {"h": 0.36, "d": 0.33, "a": 0.31},
        {"h": 0.42, "d": 0.28, "a": 0.30},
        match_seq=7,
        expected_total_goals=1.95,
    )
    assert serie_a.verdict == "anti_draw_shield"
    assert serie_a.recommended_double_codes is not None
    assert "d" in serie_a.recommended_double_codes
    assert serie_a.r_d == pytest.approx(0.33 / 0.28, abs=1e-4)

    # Boundary: no expected_total_goals -> shield uses p_d >= 0.31 and r_d >= 1.05
    shield_no_tau = ps.classify_anti_draw_split(
        {"h": 0.35, "d": 0.31, "a": 0.34},
        {"h": 0.38, "d": 0.28, "a": 0.34},
        match_seq=9,
        expected_total_goals=None,
    )
    assert shield_no_tau.verdict == "anti_draw_shield"

    # Boundary: p_d slightly above 0.26 does not trigger split 30
    neutral = ps.classify_anti_draw_split(
        {"h": 0.38, "d": 0.27, "a": 0.35},
        {"h": 0.35, "d": 0.32, "a": 0.33},
        match_seq=10,
        expected_total_goals=2.6,
    )
    assert neutral.verdict == "neutral"
    assert neutral.recommended_digit_code is None

    # Ghost favorite flag on Ex-E7 #1
    ghost = ps.classify_anti_draw_split(
        {"h": 0.14, "d": 0.18, "a": 0.68},
        {"h": 0.06, "d": 0.08, "a": 0.86},
        match_seq=1,
        selection_prob=0.93,
    )
    assert ghost.is_ghost_favorite is True


# ---- Slice 2: pick9 C(14,9) = 2,002 Anti-Crowding Scorer ----


def test_ex_e7_pick9_2002_scorer_drops_ghost_favorite_and_offers_upset() -> None:
    views, _taus, selection_probs = _ex_e7_slate()
    result = ps.rank_pick9_subsets_2002(
        views,
        selection_probs=selection_probs,
    )
    assert result.evaluated_subsets == 2002
    assert 1 in result.ghost_favorite_seqs
    assert len(result.steady_match_seqs) == 9
    assert 1 not in result.steady_match_seqs
    # Optional upset skeleton attacks ghost #1's cold side (h: 0.14/0.06=2.33 > 1.25)
    assert result.offensive_skeleton is not None
    assert result.offensive_skeleton.upset_match_seq == 1
    assert result.offensive_skeleton.upset_code == "h"
    assert result.offensive_skeleton.upset_value_ratio > 1.25
    assert 1 in result.offensive_skeleton.match_seqs
    assert result.offensive_skeleton.picks["1"] == "h"
    assert result.elapsed_ms < 250.0  # generous CI bound; local numpy takes < 5 ms


# ---- Slice 3: Joint Tax Invariant & Actuarial Wheel Optimizer ----


def test_joint_tax_invariant_multi_ticket_simultaneous_hit() -> None:
    """
    Two pick9 tickets covering DIFFERENT 9-match skeletons can BOTH win
    simultaneously on the same 14-match outcome. Each ticket alone earns
    ~¥6,000 (< ¥10,000 tax-free cliff), but TOGETHER they gross ~¥12,000
    and MUST pay 20% tax on the full combined ¥12,000 (not ¥0 tax!).
    """
    # Construct deterministic near-certain slate where outcome = all "h"
    # so both tickets win together with very high probability and known pool shares.
    views = [
        _mk_match(seq, (0.99, 0.005, 0.005), (0.80, 0.10, 0.10)) for seq in range(1, 15)
    ]
    # Pick9 ticket A: matches 1..9 all "h"; ticket B: matches 2..10 all "h"
    ticket_a = dict.fromkeys(range(1, 10), "h")
    ticket_b = dict.fromkeys(range(2, 11), "h")
    # Choose sales_amount so 1 winning unit grosses ~¥6,000 pre-tax:
    # fund_1 = 0.64 * sales; expected winners ≈ (sales/2) * 0.8^9
    # unit_payout ≈ 0.64 * 2 / 0.8^9 ≈ ¥9.53 -> scale via rollover to ~¥6,000/unit
    sales = 10_000.0
    lam = (sales / 2.0) * (0.80**9)
    target_fund = 6_000.0 * (1.0 + lam)
    params = ps.PoolActuarialParams(
        sales_amount=sales,
        rollover_in=max(0.0, target_fund - 0.64 * sales),
        overdispersion_alpha=0.0,
    )

    joint = ps.evaluate_wheel_joint_actuarial(
        [ticket_a, ticket_b],
        views,
        game="pick9",
        params=params,
        bankroll_reference=100_000.0,
        existing_group_gross=0.0,
    )
    # Single ticket alone averages ~¥6,000 (< ¥10,000 -> ~0 tax),
    # whereas combined ~¥12,000 (> ¥10,000 -> ~20% tax ≈ ¥2,400!).
    solo_a = ps.evaluate_wheel_joint_actuarial(
        [ticket_a],
        views,
        game="pick9",
        params=params,
        bankroll_reference=100_000.0,
        existing_group_gross=0.0,
    )
    assert solo_a.expected_pre_tax_return == pytest.approx(5_400.0, rel=0.15)
    assert solo_a.expected_tax_withheld == pytest.approx(0.0, abs=150.0)
    assert joint.expected_pre_tax_return == pytest.approx(
        2.0 * solo_a.expected_pre_tax_return, rel=0.05
    )
    # CRITICAL: Joint tax must be substantial (~20% of ~¥11k–¥12k), NOT ~2 * solo tax!
    assert joint.expected_tax_withheld > 0.15 * joint.expected_pre_tax_return
    assert joint.expected_after_tax_return == pytest.approx(
        joint.expected_pre_tax_return - joint.expected_tax_withheld, rel=1e-6
    )


def test_ex_e7_wheel_b64_beats_compound_slip_and_honest_negative_ev() -> None:
    views, _taus, selection_probs = _ex_e7_slate()
    # Active rollover period (+EV opportunity)
    active_params = ps.PoolActuarialParams(
        sales_amount=10_000_000.0,
        rollover_in=15_000_000.0,
        overdispersion_alpha=0.15,
    )
    plan = ps.optimize_pool_actuarial_wheel(
        views,
        game="pick9",
        params=active_params,
        budget_yuan=64.0,
        min_hamming_distance=2,
        hotpot_min_pre_tax_multiple=20.0,
        bankroll_reference=10_000.0,
        selection_probs=selection_probs,
        seed=20261231,
    )
    assert plan.budget_yuan == 64.0
    assert plan.total_stake <= 64.0
    assert plan.total_units <= 32
    assert plan.total_units > 0
    assert plan.total_stake == pytest.approx(plan.total_units * 2.0)
    assert plan.min_pairwise_hamming >= 2
    assert plan.hotpot_filtered_count >= 0
    assert plan.positive_ev is True
    assert plan.advisory_only_warning is None
    # Beats equivalent 32-combo concentrated compound slip on after-tax log-utility
    assert plan.expected_log_utility > plan.baseline_compound_log_utility

    # Determinism check
    plan_repeat = ps.optimize_pool_actuarial_wheel(
        views,
        game="pick9",
        params=active_params,
        budget_yuan=64.0,
        min_hamming_distance=2,
        hotpot_min_pre_tax_multiple=20.0,
        bankroll_reference=10_000.0,
        selection_probs=selection_probs,
        seed=20261231,
    )
    assert [t.picks for t in plan.tickets] == [t.picks for t in plan_repeat.tickets]

    # Negative-EV period (R_in = 0, efficient crowd shares p == s, normal 64% pool)
    efficient_views = [
        _mk_match(seq, (0.45, 0.28, 0.27), (0.45, 0.28, 0.27), league="英超")
        for seq in range(1, 15)
    ]
    dormant_params = ps.PoolActuarialParams(
        sales_amount=40_000_000.0,
        rollover_in=0.0,
        overdispersion_alpha=0.15,
    )
    neg_plan = ps.optimize_pool_actuarial_wheel(
        efficient_views,
        game="pick9",
        params=dormant_params,
        budget_yuan=64.0,
        min_hamming_distance=2,
        hotpot_min_pre_tax_multiple=5.0,
        bankroll_reference=10_000.0,
        seed=20261231,
    )
    assert neg_plan.positive_ev is False
    assert neg_plan.roi <= 0.0
    assert neg_plan.advisory_only_warning == "本期税后负期望（仅限探针/观望）"


def test_wheel_rejects_odd_or_too_small_budget() -> None:
    views, _, _ = _ex_e7_slate()
    params = ps.PoolActuarialParams(sales_amount=10_000_000.0, rollover_in=0.0)
    with pytest.raises(ValueError, match="偶数"):
        ps.optimize_pool_actuarial_wheel(
            views, game="pick9", params=params, budget_yuan=65.0
        )
    with pytest.raises(ValueError, match=">= 2"):
        ps.optimize_pool_actuarial_wheel(
            views, game="pick9", params=params, budget_yuan=0.0
        )


def test_ttt14_wheel_joint_tier1_and_tier2_tax_aggregation() -> None:
    """ttt14 wheel aggregates simultaneous Tier 1 + Tier 2 gross before tax cliff."""
    views = [
        _mk_match(seq, (0.70, 0.20, 0.10), (0.60, 0.22, 0.18)) for seq in range(1, 15)
    ]
    t1 = dict.fromkeys(range(1, 15), "h")
    t2 = {seq: ("h" if seq != 1 else "d") for seq in range(1, 15)}
    params = ps.PoolActuarialParams(
        sales_amount=2_000_000.0,
        rollover_in=5_000_000.0,
        overdispersion_alpha=0.1,
    )
    res = ps.evaluate_wheel_joint_actuarial(
        [t1, t2],
        views,
        game="ttt14",
        params=params,
        bankroll_reference=50_000.0,
    )
    assert res.total_units == 2
    assert res.expected_pre_tax_return > 0.0
    assert res.expected_after_tax_return == pytest.approx(
        res.expected_pre_tax_return - res.expected_tax_withheld, rel=1e-6
    )
    assert math.isfinite(res.expected_log_utility)


# ---- Slice 4: G3 = Option A Share Source Gate ----


def test_g3_option_a_auto_pool_share_source_gate() -> None:
    assert au.is_auto_pool_share_source_admitted(MEASURED_SHARE_SOURCE) is True
    assert (
        au.is_auto_pool_share_source_admitted(MEASURED_SHARE_SOURCE, e47_passed=False)
        is True
    )
    assert (
        au.is_auto_pool_share_source_admitted(
            STRUCTURAL_P1_SHARE_SOURCE, e47_passed=False
        )
        is False
    )
    assert (
        au.is_auto_pool_share_source_admitted(
            STRUCTURAL_P1_SHARE_SOURCE, e47_passed=True
        )
        is True
    )
    assert au.is_auto_pool_share_source_admitted(DIAGNOSTIC_PROXY_SHARE) is False
    assert (
        au.is_auto_pool_share_source_admitted(DIAGNOSTIC_PROXY_SHARE, e47_passed=True)
        is False
    )
    assert au.is_auto_pool_share_source_admitted("none", e47_passed=True) is False


def test_pool_picks_blocks_diagnostic_proxy_share(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with an approved plan, diagnostic_proxy_share is blocked in auto-v2."""
    from goalx_backend.data import pool as pool_store

    now_dt = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    deadline_iso = "2026-12-31T13:00:00+00:00"
    proxy_views = [
        _mk_match(
            seq,
            (0.50, 0.25, 0.25),
            (0.50, 0.25, 0.25),
            share_source=DIAGNOSTIC_PROXY_SHARE,
        )
        for seq in range(1, 15)
    ]
    plan = au.PoolPlan(
        period_id=99,
        market="pick9",
        decision=datetime(2026, 12, 31, 9, 0, tzinfo=UTC),
        expires=datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
        campaign_version="c1",
        share_version="s1",
        payout_version="p1",
        net_lower=0.05,
        picks=tuple((seq, "h", "v1:test") for seq in range(1, 10)),
    )
    monkeypatch.setattr(au, "_APPROVED_POOL_PLANS", (plan,))
    monkeypatch.setattr(pool_store, "pool_period_deadline", lambda _c, _p: deadline_iso)
    monkeypatch.setattr(ps, "market_views", lambda _c, _p, _now: proxy_views)

    assert au._pool_picks(db, 99, "pick9", now_dt.isoformat()) == {}

    # Switching to measured shares unblocks the exact same approved plan
    measured_views = [
        _mk_match(
            seq,
            (0.50, 0.25, 0.25),
            (0.50, 0.25, 0.25),
            share_source=MEASURED_SHARE_SOURCE,
        )
        for seq in range(1, 15)
    ]
    monkeypatch.setattr(ps, "market_views", lambda _c, _p, _now: measured_views)
    assert len(au._pool_picks(db, 99, "pick9", now_dt.isoformat())) == 9


# ---- Seam 2: POST /api/v1/pool/optimize-wheel HTTP contract ----


def test_optimize_wheel_api_route_and_validation(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend.api import deps
    from goalx_backend.api import pool as pool_api
    from goalx_backend.data import pool as pool_store
    from goalx_backend.main import create_app

    views, _taus, _sel_probs = _ex_e7_slate()
    monkeypatch.setattr(pool_store, "pool_period_id", lambda _c, _m, _no: 77)
    monkeypatch.setattr(pool_store, "pool_period_deadline", lambda _c, _pid: None)
    monkeypatch.setattr(pool_store, "pool_state_for_period", lambda *_a, **_kw: None)
    monkeypatch.setattr(pool_api, "market_views", lambda _c, _pid, _now: views)

    app = create_app()
    app.dependency_overrides[deps.get_db] = lambda: db
    app.dependency_overrides[deps.get_readonly_db] = lambda: db
    client = TestClient(app)

    # 422 when missing estimated_sales_amount
    r_missing = client.post(
        "/api/v1/pool/optimize-wheel",
        json={"period_no": "26190", "market_code": "pick9", "budget_yuan": 64},
    )
    assert r_missing.status_code == 422

    # 422 on odd RMB budget
    r_odd = client.post(
        "/api/v1/pool/optimize-wheel",
        json={
            "period_no": "26190",
            "market_code": "pick9",
            "budget_yuan": 65,
            "estimated_sales_amount": 10_000_000,
        },
    )
    assert r_odd.status_code == 422

    # 200 OK full payload
    r_ok = client.post(
        "/api/v1/pool/optimize-wheel",
        json={
            "period_no": "26190",
            "market_code": "pick9",
            "budget_yuan": 64,
            "min_hamming_distance": 2,
            "hotpot_min_pre_tax_multiple": 15.0,
            "estimated_sales_amount": 10_000_000,
            "rollover_in": 15_000_000,
            "overdispersion_alpha": 0.15,
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["period_no"] == "26190"
    assert body["market_code"] == "pick9"
    assert len(body["annotations"]) == 14
    by_seq = {a["match_seq"]: a for a in body["annotations"]}
    assert by_seq[3]["verdict"] == "anti_draw_split_30"
    assert by_seq[3]["recommended_digit_code"] == "30"
    assert by_seq[1]["is_ghost_favorite"] is True
    assert body["pick9_skeleton"]["evaluated_subsets"] == 2002
    assert 1 not in body["pick9_skeleton"]["steady_match_seqs"]
    assert body["wheel"]["total_stake"] <= 64.0
    assert body["wheel"]["min_pairwise_hamming"] >= 2
    assert body["wheel"]["positive_ev"] is True


def test_integrate_pair_peaked_condensation_preserves_spikes_vs_exact() -> None:
    """k==2 condensation for len=60 peaked distributions must never drop spikes."""
    # Exact spike of mass 0.50 at ¥12,000 sits at odd index 1 (dropped by stride).
    pts_a = [
        (0.50, 12_000.0) if i == 1 else (0.50 / 59.0, 100.0 + float(i))
        for i in range(60)
    ]
    pts_b = [
        (0.45, 9_500.0) if i == 3 else (0.55 / 59.0, 200.0 + float(i))
        for i in range(60)
    ]
    # Exact ground-truth product
    ex_pre = ex_tax = ex_net = 0.0
    for wa, ga in pts_a:
        for wb, gb in pts_b:
            w = wa * wb
            g = ga + gb
            tax = 0.20 * g if g > 10_000.0 else 0.0
            ex_pre += w * g
            ex_tax += w * tax
            ex_net += w * (g - tax)

    got_pre, got_tax, got_net, _got_lu = ps._integrate_points_with_log_u(
        [pts_a, pts_b], 0.0, 4.0, 10_000.0
    )
    assert got_pre == pytest.approx(ex_pre, rel=1e-3)
    assert got_tax == pytest.approx(ex_tax, rel=1e-3)
    assert got_net == pytest.approx(ex_net, rel=1e-3)


def test_integrate_triple_independent_near_tax_cliff_vs_exact() -> None:
    """k>=3 integration near ¥10,000 cliff reflects independence, not comonotonic."""
    # Each entry: 70% at ¥2,000, 30% at ¥4,000.
    # Independent: P(all 3 high = ¥12,000 > ¥10k) = 0.3^3 = 0.027 -> E[tax] = 64.8.
    # Comonotonic pairing produces P(¥12,000) = 0.30 -> E[tax] = 720 (11x bias!).
    dist = [(0.70, 2_000.0), (0.30, 4_000.0)]
    ex_pre = ex_tax = ex_net = 0.0
    for w1, g1 in dist:
        for w2, g2 in dist:
            for w3, g3 in dist:
                w = w1 * w2 * w3
                g = g1 + g2 + g3
                tax = 0.20 * g if g > 10_000.0 else 0.0
                ex_pre += w * g
                ex_tax += w * tax
                ex_net += w * (g - tax)

    got_pre, got_tax, got_net, _got_lu = ps._integrate_points_with_log_u(
        [dist, dist, dist], 0.0, 6.0, 10_000.0
    )
    assert got_pre == pytest.approx(ex_pre, rel=0.05)
    assert got_tax == pytest.approx(ex_tax, abs=25.0)
    assert got_net == pytest.approx(ex_net, rel=0.05)


def test_wheel_optimizer_penalizes_colliding_t2_tax_cliff_vs_additive_greedy() -> None:
    """Joint SA/greedy wheel scoring must beat or match additive greedy under tax."""
    # Match slate crafted so two Hamming-2 tickets can collide on a T2+T2 state
    # whose combined gross crosses the ¥10,000 cliff, whereas spreading picks avoids it.
    views = [
        _mk_match(seq, (0.62, 0.22, 0.16), (0.54, 0.24, 0.22)) for seq in range(1, 15)
    ]
    params = ps.PoolActuarialParams(
        sales_amount=800_000.0,
        rollover_in=400_000.0,
        overdispersion_alpha=0.1,
    )
    plan = ps.optimize_pool_actuarial_wheel(
        views,
        game="ttt14",
        params=params,
        budget_yuan=8.0,
        min_hamming_distance=2,
        hotpot_min_pre_tax_multiple=1.0,
        bankroll_reference=10_000.0,
        existing_group_gross=8_000.0,
        seed=20261231,
    )
    # Construct pure additive greedy baseline on the same surviving pool
    seqs = sorted(v.match_seq for v in views)
    probs, shares, _ = ps._extract_match_dists(views, seqs)
    f1b, f1x, _, _ = ps._pool_funds("ttt14", params)
    m_total = params.sales_amount / ps.STAKE_PER_UNIT
    zero_lu = ps._log_utility(0.0, 8.0, 10_000.0)
    raw = ps._generate_candidate_tickets(seqs, probs, shares, {}, max_pool=256)
    scored: list[tuple[dict[int, str], float]] = []
    for cand in raw:
        p_w = math.prod(probs[s][cand[s]] for s in seqs)
        s1 = math.prod(shares[s][cand[s]] for s in seqs)
        pts = ps._negbin_dist_points(
            m_total * s1, 1, f1b, params.base_cap, f1x, params.bonus_1_cap, 0.1
        )
        upre, _tx, _nt, clu = ps._integrate_points_with_log_u(
            [pts], 8_000.0, 8.0, 10_000.0
        )
        if upre >= 2.0:
            scored.append((cand, p_w * (clu - zero_lu)))
    scored.sort(key=lambda item: item[1], reverse=True)
    greedy_tickets: list[dict[int, str]] = []
    for cand, _ in scored:
        if len(greedy_tickets) >= 4:
            break
        if all(
            ps._ticket_hamming_distance(cand, gt, seqs) >= 2 for gt in greedy_tickets
        ):
            greedy_tickets.append(cand)
    greedy_eval = ps.evaluate_wheel_joint_actuarial(
        greedy_tickets,
        views,
        game="ttt14",
        params=params,
        bankroll_reference=10_000.0,
        existing_group_gross=8_000.0,
        seed=20261231,
    )
    assert plan.total_units >= 1
    assert plan.expected_log_utility >= greedy_eval.expected_log_utility - 1e-10
