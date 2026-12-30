"""Ticket 10 (Ex-V4-9): Traditional pool (ttt14/pick9) actuarial & PIT tests.

Vertical slices verified against independent PMF / brute-force / MC ground truth.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.models import MatchCodeInput


def _seed_single_match_period(
    db: sqlite3.Connection,
    *,
    period_no: str = "26301",
    sales_deadline: str = "2026-12-30T14:00:00+00:00",
    jc_odds: tuple[float, float, float] = (2.0, 3.2, 3.8),
    odds_observed_at: str = "2026-12-30T08:00:00+00:00",
) -> int:
    comp = fx_store.upsert_competition(db, "英超")
    home = fx_store.upsert_team(db, f"主队{period_no}")
    away = fx_store.upsert_team(db, f"客队{period_no}")
    fid = fx_store.upsert_fixture(db, comp, "2026-12-30T19:45:00+00:00", home, away)
    sid = f"209{period_no}"
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date="2026-12-30",
            code="周三001",
            source_match_id=sid,
        ),
    )
    for sel, odds in zip(("h", "d", "a"), jc_odds, strict=True):
        db.execute(
            "INSERT INTO odds_snapshots (fixture_id, market_code,"
            " selection_code, source, odds, captured_at, observed_at, created_at)"
            " VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, 'x')",
            (fid, sel, odds, odds_observed_at, odds_observed_at),
        )
    pid = pool_store.upsert_pool_period(db, "ttt14", period_no, sales_deadline)
    pool_store.replace_pool_matches(
        db,
        pid,
        [
            pool_store.PoolMatchInput(
                match_seq=1,
                source_match_id=sid,
                league="英超",
                kickoff_utc="2026-12-30T16:00:00+00:00",
                home_team=f"主队{period_no}",
                away_team=f"客队{period_no}",
                euro_odds=(2.05, 3.35, 3.70),
            )
        ],
    )
    return pid


def test_latest_shares_for_period_enforces_pit_cutoff(db: sqlite3.Connection) -> None:
    """Slice 1: latest_shares_for_period masks snapshots captured after cutoff_utc."""
    pid = _seed_single_match_period(db, period_no="26301")
    # Early snapshot at 12:00Z (expressed as +08:00 = 20:00 CST)
    pool_store.insert_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.50, "1": 0.30, "0": 0.20}
            )
        ],
        origin="estimated",
        source="early_snap",
        captured_at="2026-12-30T20:00:00+08:00",
    )
    # Post-SaleStop snapshot at 14:05Z (must be masked at 14:00Z cutoff)
    pool_store.insert_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.80, "1": 0.15, "0": 0.05}
            )
        ],
        origin="estimated",
        source="late_snap",
        captured_at="2026-12-30T14:05:00+00:00",
    )

    at_cutoff = pool_store.latest_shares_for_period(
        db, pid, cutoff_utc="2026-12-30T14:00:00+00:00"
    )
    assert at_cutoff == {1: {"3": 0.50, "1": 0.30, "0": 0.20}}

    before_all = pool_store.latest_shares_for_period(
        db, pid, cutoff_utc="2026-12-30T11:59:59+00:00"
    )
    assert before_all == {}


def test_pool_state_for_period_masks_post_draw_rows_for_presale(
    db: sqlite3.Connection,
) -> None:
    """Slice 1: post-draw pool_states are masked at pre-sale cutoff."""
    # Case A: published_at strictly after SaleStop
    pid_a = _seed_single_match_period(db, period_no="26302")
    pool_store.upsert_pool_state(
        db,
        pid_a,
        sales_amount=40_000_000.0,
        rollover_in=12_000_000.0,  # post-draw pool_after leaked into rollover_in!
        prize_tiers={"sfc": {"tiers": []}},
        published_at="2026-12-31T02:00:00+00:00",
        source="zucai_official",
    )
    assert (
        pool_store.pool_state_for_period(
            db, pid_a, cutoff_utc="2026-12-30T14:00:00+00:00"
        )
        is None
    )
    assert (
        pool_store.pool_state_for_period(
            db, pid_a, cutoff_utc="2026-12-31T02:00:00+00:00"
        )
        is not None
    )

    # Case B: day-precision published_date on same or later CST date -> masked pre-sale
    pid_b = _seed_single_match_period(db, period_no="26303")
    pool_store.upsert_pool_state(
        db,
        pid_b,
        sales_amount=38_000_000.0,
        rollover_in=5_000_000.0,
        prize_tiers=None,
        published_at=None,
        published_date="2026-12-30",
        source="zucai_official",
    )
    assert (
        pool_store.pool_state_for_period(
            db, pid_b, cutoff_utc="2026-12-30T14:00:00+00:00"
        )
        is None
    )
    # Strictly earlier Beijing day (2026-12-29) IS visible on 2026-12-30
    assert (
        pool_store.pool_state_for_period(
            db, pid_b, cutoff_utc="2026-12-31T00:00:00+00:00"
        )
        is not None
    )

    # Case C: un-timestamped row (both published_at/date NULL) -> masked pre-sale
    pid_c = _seed_single_match_period(db, period_no="26304")
    pool_store.upsert_pool_state(
        db,
        pid_c,
        sales_amount=30_000_000.0,
        rollover_in=0.0,
        prize_tiers=None,
        published_at=None,
        published_date=None,
        source="unknown",
    )
    assert (
        pool_store.pool_state_for_period(
            db, pid_c, cutoff_utc="2026-12-30T14:00:00+00:00"
        )
        is None
    )
    # Without cutoff_utc (post-draw inspection), row stays accessible
    assert pool_store.pool_state_for_period(db, pid_c) is not None


def test_match_views_marks_proxy_share_as_diagnostic_with_uncertainty(
    db: sqlite3.Connection,
) -> None:
    """Slice 1: de-vigged Jingcai proxy shares are explicitly diagnostic_proxy_share."""
    pid = _seed_single_match_period(db, period_no="26305")
    # Insert a post-SaleStop measured share — must be ignored when viewing past deadline
    pool_store.insert_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.90, "1": 0.05, "0": 0.05}
            )
        ],
        origin="estimated",
        source="post_deadline",
        captured_at="2026-12-30T15:00:00+00:00",
    )
    views = pool_store.match_views(db, pid, "2026-12-30T16:00:00+00:00")
    assert len(views) == 1
    assert all(s.share_source == "diagnostic_proxy_share" for s in views[0].selections)
    assert all(
        s.share_uncertainty is not None and s.share_uncertainty > 0.0
        for s in views[0].selections
    )
    assert all(
        s.share_low is not None
        and s.share_high is not None
        and 0.0 < s.share_low <= (s.share or 0.0) <= s.share_high <= 1.0
        for s in views[0].selections
    )


def _make_14_match_views(
    *,
    probs: list[tuple[float, float, float]] | None = None,
    shares: list[tuple[float, float, float]] | None = None,
    share_source: str = "measured",
) -> list[pool_store.PoolMatchView]:
    out: list[pool_store.PoolMatchView] = []
    for i in range(14):
        p = probs[i] if probs is not None else (0.50, 0.28, 0.22)
        s = shares[i] if shares is not None else (0.48, 0.28, 0.24)
        out.append(
            pool_store.PoolMatchView(
                match_seq=i + 1,
                league="测试",
                kickoff_utc="2026-12-30T16:00:00+00:00",
                home_team=f"主{i + 1}",
                away_team=f"客{i + 1}",
                selections=[
                    pool_store.PoolSelectionView(
                        code=code,
                        label=label,
                        prob=p[idx],
                        prob_source="joint_market",
                        share=s[idx],
                        share_source=share_source,
                        share_uncertainty=0.15
                        if share_source == "diagnostic_proxy_share"
                        else None,
                    )
                    for idx, (code, label) in enumerate(
                        (("h", "胜"), ("d", "平"), ("a", "负"))
                    )
                ],
            )
        )
    return out


def _indep_poisson_expectation(
    lam: float,
    n_self: int,
    fund: float,
    cap: float,
) -> float:
    """Independent manual Poisson PMF summation for anti-tautology verification."""
    if lam == 0.0:
        return n_self * min(cap, fund / n_self)
    lo = max(0, int(lam - 10.0 * math.sqrt(lam)))
    hi = max(80, int(lam + 10.0 * math.sqrt(lam)))
    total_w = 0.0
    total_v = 0.0
    for k in range(lo, hi + 1):
        lp = -lam + k * math.log(lam) - math.lgamma(k + 1)
        w = math.exp(lp)
        total_w += w
        total_v += w * n_self * min(cap, fund / (n_self + k))
    return total_v / total_w


def test_ex_v4_9_rollover_and_bonus_jump_ev() -> None:
    """Ex-V4-9: rollover=¥35M + bonus=¥10M jumps EV above 0 at Sales=¥40M."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        evaluate_pool_slip_actuarial,
    )

    views = _make_14_match_views(
        probs=[(0.48, 0.28, 0.24)] * 14,
        shares=[(0.48, 0.28, 0.24)] * 14,
    )
    picks = {i: ["h"] for i in range(1, 15)}

    zero = evaluate_pool_slip_actuarial(
        picks,
        views,
        game="ttt14",
        params=PoolActuarialParams(
            sales_amount=40_000_000.0,
            rollover_in=0.0,
            bonus_1=0.0,
            bonus_2=0.0,
        ),
    )
    boosted = evaluate_pool_slip_actuarial(
        picks,
        views,
        game="ttt14",
        params=PoolActuarialParams(
            sales_amount=40_000_000.0,
            rollover_in=35_000_000.0,
            bonus_1=10_000_000.0,
            bonus_2=0.0,
        ),
    )

    # Zero rollover is deeply negative EV (takeout + 20% tax)
    assert zero.expected_after_tax_return < 2.0
    assert zero.roi < -0.2
    # High rollover + bonus jumps strictly above zero rollover
    assert boosted.tier1_expected_payout > zero.tier1_expected_payout
    assert boosted.expected_pre_tax_return > zero.expected_pre_tax_return
    assert boosted.expected_after_tax_return > zero.expected_after_tax_return
    assert boosted.roi > zero.roi
    # 2nd tier fund is unaffected by bonus_1 and rollover_in
    assert boosted.tier2_expected_payout == pytest.approx(
        zero.tier2_expected_payout, rel=1e-9
    )
    # Fund_1 = 0.448*40M + 35M + 10M = 62.92M, Fund_2 = 0.192*40M = 7.68M
    assert boosted.fund_1_base == pytest.approx(0.448 * 40_000_000.0 + 35_000_000.0)
    assert boosted.fund_1_bonus == pytest.approx(10_000_000.0)
    assert boosted.fund_2_base == pytest.approx(0.192 * 40_000_000.0)
    assert boosted.valuation_model == "actuarial"


def test_ex_v4_9_poisson_dilution_vs_5m_cap_matches_independent_pmf() -> None:
    """Ex-V4-9: hot combo dilutes sharply; cold caps at ¥5,000,000/unit base."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        expected_diluted_tier_payout,
    )

    sales = 40_000_000.0
    m_total = sales / 2.0
    fund_1 = 0.448 * sales + 35_000_000.0  # 52,920,000
    cap = 5_000_000.0

    # Hot combo: s_1 = 0.50^14 ≈ 6.1035e-5 -> lam ≈ 1,220.7 others
    lam_hot = m_total * (0.50**14)
    got_hot = expected_diluted_tier_payout(
        lam_others=lam_hot,
        n_self=1,
        fund_base=fund_1,
        cap_base=cap,
    )
    ref_hot = _indep_poisson_expectation(lam_hot, 1, fund_1, cap)
    assert got_hot == pytest.approx(ref_hot, rel=1e-6)
    assert got_hot < 50_000.0  # sharply diluted

    # Extreme cold combo: lam = 0.0 -> capped strictly at ¥5,000,000 base
    got_cold_zero = expected_diluted_tier_payout(
        lam_others=0.0,
        n_self=1,
        fund_base=fund_1,
        cap_base=cap,
    )
    assert got_cold_zero == pytest.approx(cap, rel=1e-12)

    # Cold combo with small lam = 1.5 -> compare to independent PMF sum
    got_cold = expected_diluted_tier_payout(
        lam_others=1.5,
        n_self=1,
        fund_base=fund_1,
        cap_base=cap,
    )
    ref_cold = _indep_poisson_expectation(1.5, 1, fund_1, cap)
    assert got_cold == pytest.approx(ref_cold, rel=1e-6)
    assert got_cold <= cap

    # Separate bonus cap: base capped at ¥5M, bonus capped at ¥2M -> max ¥7M/unit
    got_with_bonus = expected_diluted_tier_payout(
        lam_others=0.0,
        n_self=1,
        fund_base=fund_1,
        cap_base=cap,
        fund_bonus=10_000_000.0,
        cap_bonus=2_000_000.0,
    )
    assert got_with_bonus == pytest.approx(7_000_000.0, rel=1e-12)

    # NegBin overdispersion vs independent NegBin PMF
    alpha = 0.25  # r = 4
    lam_nb = 12.0
    r = 1.0 / alpha
    p_nb = r / (r + lam_nb)
    ref_nb = 0.0
    w_sum = 0.0
    for k in range(0, 200):
        lp = (
            math.lgamma(k + r)
            - math.lgamma(r)
            - math.lgamma(k + 1)
            + r * math.log(p_nb)
            + k * math.log(1.0 - p_nb)
        )
        w = math.exp(lp)
        w_sum += w
        ref_nb += w * min(cap, fund_1 / (1 + k))
    ref_nb /= w_sum
    got_nb = expected_diluted_tier_payout(
        lam_others=lam_nb,
        n_self=1,
        fund_base=fund_1,
        cap_base=cap,
        overdispersion_alpha=alpha,
    )
    assert got_nb == pytest.approx(ref_nb, rel=1e-5)

    # Zero-rollover sanity on Params validation
    with pytest.raises(ValueError, match="sales_amount"):
        PoolActuarialParams(sales_amount=0.0)


def test_ex_v4_9_ttt14_exact_second_tier_and_duplex_decomposition() -> None:
    """Ex-V4-9: ttt14 exact 28-state single & duplex 2nd-tier self-dilution."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        evaluate_pool_slip_actuarial,
    )

    # Asymmetric probabilities/shares so s_2 and 1-miss states are non-trivial
    probs = [(0.60, 0.25, 0.15) if i < 7 else (0.40, 0.35, 0.25) for i in range(14)]
    shares = [(0.55, 0.28, 0.17) if i < 7 else (0.38, 0.34, 0.28) for i in range(14)]
    views = _make_14_match_views(probs=probs, shares=shares)
    params = PoolActuarialParams(sales_amount=20_000_000.0, rollover_in=0.0)
    m_total = params.sales_amount / 2.0
    fund_1 = 0.448 * params.sales_amount
    fund_2 = 0.192 * params.sales_amount

    # Single ticket: all 'h'
    picks_single = {i: ["h"] for i in range(1, 15)}
    res_single = evaluate_pool_slip_actuarial(
        picks_single, views, game="ttt14", params=params
    )
    assert res_single.tier1_states_evaluated == 1
    assert res_single.tier2_states_evaluated == 28  # 14 * 2 exact 1-miss states

    # Independent verification of 1st-tier and 2nd-tier expected pre-tax payout
    p_s1 = math.prod(p[0] for p in probs)
    s_s1 = math.prod(s[0] for s in shares)
    s_s2_ref = s_s1 * sum((1.0 - s[0]) / s[0] for s in shares)
    exp_t1_ref = p_s1 * _indep_poisson_expectation(
        m_total * s_s1, 1, fund_1, 5_000_000.0
    )
    exp_t2_ref = 0.0
    for k in range(14):
        for alt_idx in (1, 2):
            p_w = math.prod(probs[j][alt_idx if j == k else 0] for j in range(14))
            s_w1 = math.prod(shares[j][alt_idx if j == k else 0] for j in range(14))
            s_w2 = s_w1 * sum(
                (1.0 - shares[j][alt_idx if j == k else 0])
                / shares[j][alt_idx if j == k else 0]
                for j in range(14)
            )
            exp_t2_ref += p_w * _indep_poisson_expectation(
                m_total * s_w2, 1, fund_2, 5_000_000.0
            )
    assert res_single.tier1_expected_payout == pytest.approx(exp_t1_ref, rel=1e-5)
    assert res_single.tier2_expected_payout == pytest.approx(exp_t2_ref, rel=1e-5)
    # Check exact s_2 share ratio helper sanity (non-zero)
    assert s_s2_ref > s_s1

    # Duplex ticket: doubles on matches 1 & 2 (|A_1|=2, |A_2|=2, others 1 -> 4 combos)
    picks_duplex = {i: (["h", "d"] if i in (1, 2) else ["h"]) for i in range(1, 15)}
    res_duplex = evaluate_pool_slip_actuarial(
        picks_duplex, views, game="ttt14", params=params
    )
    assert res_duplex.combination_count == 4
    assert res_duplex.stake == 8.0
    # 4 first-tier states; 1-miss states = 2*(1) + 2*(1) + 12*(4*2) = 2+2+96 = 100
    assert res_duplex.tier1_states_evaluated == 4
    assert res_duplex.tier2_states_evaluated == 100
    # Exact 2nd-tier prob = sum_k [prod_{j!=k} P(A_j) * (1 - P(A_k))]
    p_ak = [
        probs[i][0] + probs[i][1] if i in (0, 1) else probs[i][0] for i in range(14)
    ]
    p_t1_duplex = math.prod(p_ak)
    p_t2_duplex = sum(
        (1.0 - p_ak[k]) * math.prod(p_ak[j] for j in range(14) if j != k)
        for k in range(14)
    )
    assert res_duplex.tier1_hit_prob == pytest.approx(p_t1_duplex, rel=1e-6)
    assert res_duplex.tier2_only_hit_prob == pytest.approx(p_t2_duplex, rel=1e-6)
    assert res_duplex.tier2_expected_payout > res_single.tier2_expected_payout


def test_ex_v4_9_pick9_no_second_tier_and_self_dilution_monotonicity() -> None:
    """Ex-V4-9: pick9 has zero 2nd tier; higher multiple lowers payout/unit."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        evaluate_pool_slip_actuarial,
    )

    views = _make_14_match_views(
        probs=[(0.45, 0.30, 0.25)] * 14,
        shares=[(0.40, 0.30, 0.30)] * 14,
    )
    picks_9 = {i: ["h"] for i in range(1, 10)}
    params = PoolActuarialParams(sales_amount=10_000_000.0, rollover_in=2_000_000.0)

    r1 = evaluate_pool_slip_actuarial(
        picks_9, views, game="pick9", params=params, multiple=1
    )
    r10 = evaluate_pool_slip_actuarial(
        picks_9, views, game="pick9", params=params, multiple=10
    )
    r100 = evaluate_pool_slip_actuarial(
        picks_9, views, game="pick9", params=params, multiple=100
    )

    # pick9 has single 1st tier (0.64*Sales + rollover), NO 2nd tier
    assert r1.fund_1_base == pytest.approx(0.64 * 10_000_000.0 + 2_000_000.0)
    assert r1.fund_2_base == 0.0
    assert r1.tier2_expected_payout == 0.0
    assert r1.tier2_states_evaluated == 0

    # Strict self-dilution monotonicity: payout/unit strictly decreases with m
    per_unit_1 = r1.expected_pre_tax_return / 1
    per_unit_10 = r10.expected_pre_tax_return / 10
    per_unit_100 = r100.expected_pre_tax_return / 100
    assert per_unit_1 > per_unit_10 > per_unit_100


def test_ex_v4_9_tax_group_20pct_cliff_and_quantiles() -> None:
    """Ex-V4-9: same (game, period_no) tax group withholds 20% iff G(w) > ¥10,000."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        evaluate_pool_slip_actuarial,
    )

    # Moderate pool where 1st-tier gross payout is ~¥6,000 without existing prize,
    # and ~¥11,000 WITH existing_group_gross = ¥5,000 -> crosses ¥10,000 cliff!
    views = _make_14_match_views(
        probs=[(0.50, 0.25, 0.25)] * 14,
        shares=[(0.50, 0.25, 0.25)] * 14,
    )
    picks_9 = {i: ["h"] for i in range(1, 10)}
    # M = 5_000_000, s = 0.5^9 -> lam = 9765.625, Fund = 6.4M -> unit ≈ ¥655
    # With multiple=10 -> gross ≈ ¥6,553 (<= 10,000, zero tax!)
    # With existing_group_gross=5,000 -> combined ≈ ¥11,553 (20% tax on group!)
    params = PoolActuarialParams(sales_amount=10_000_000.0, rollover_in=0.0)
    clean = evaluate_pool_slip_actuarial(
        picks_9,
        views,
        game="pick9",
        params=params,
        multiple=10,
        existing_group_gross=0.0,
    )
    with_existing = evaluate_pool_slip_actuarial(
        picks_9,
        views,
        game="pick9",
        params=params,
        multiple=10,
        existing_group_gross=5_000.0,
    )

    # Without existing gross: payout < ¥10,000 -> virtually zero tax withheld
    assert clean.expected_tax_withheld == pytest.approx(0.0, abs=1e-3)
    assert clean.expected_after_tax_return == pytest.approx(
        clean.expected_pre_tax_return, rel=1e-5
    )
    # With ¥5,000 existing gross: incremental after-tax return drops sharply
    assert with_existing.expected_tax_withheld > 0.0
    assert with_existing.expected_after_tax_return < clean.expected_after_tax_return
    # Downside quantiles present and monotonic
    q = clean.downside_quantiles
    assert q["p05"] <= q["p25"] <= q["p50"] <= q["p75"] <= q["p95"]


def test_ex_v4_9_proxy_share_sensitivity_and_importance_sampling() -> None:
    """Ex-V4-9: proxy share propagates tag & band; >5000 combos uses IS."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        evaluate_pool_slip_actuarial,
    )

    views_proxy = _make_14_match_views(
        probs=[(0.48, 0.28, 0.24)] * 14,
        shares=[(0.48, 0.28, 0.24)] * 14,
        share_source="diagnostic_proxy_share",
    )
    params = PoolActuarialParams(sales_amount=40_000_000.0, rollover_in=35_000_000.0)
    picks = {i: ["h"] for i in range(1, 15)}

    res = evaluate_pool_slip_actuarial(picks, views_proxy, game="ttt14", params=params)
    assert res.share_source == "diagnostic_proxy_share"
    assert res.ev_sensitivity_low is not None
    assert res.ev_sensitivity_high is not None
    assert res.ev_sensitivity_low <= res.roi <= res.ev_sensitivity_high

    # Compound ticket with 3^8 = 6,561 > 5,000 combos -> deterministic IS
    picks_huge = {i: (["h", "d", "a"] if i <= 8 else ["h"]) for i in range(1, 15)}
    res_is_1 = evaluate_pool_slip_actuarial(
        picks_huge, views_proxy, game="ttt14", params=params
    )
    res_is_2 = evaluate_pool_slip_actuarial(
        picks_huge, views_proxy, game="ttt14", params=params
    )
    assert res_is_1.combination_count == 3**8
    assert res_is_1.estimation_method == "importance_sampling"
    # Deterministic seed gives identical results
    assert res_is_1.expected_after_tax_return == res_is_2.expected_after_tax_return
    assert res_is_1.tier1_hit_prob == pytest.approx(0.48**6, rel=1e-2)


def test_ex_v4_9_upgraded_ticket_view_and_target_plan_with_pool_params() -> None:
    """Ex-V4-9: ticket_view/cold_variants/target_plan work with pool_params."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        cold_variants,
        target_plan,
        ticket_view,
    )

    views = _make_14_match_views(
        probs=[(0.48, 0.28, 0.24)] * 14,
        shares=[(0.52, 0.20, 0.28)] * 14,  # 'd' is cold (<0.25) with p/s = 1.4 > 0.923
        share_source="diagnostic_proxy_share",
    )
    params_high = PoolActuarialParams(
        sales_amount=40_000_000.0, rollover_in=35_000_000.0, bonus_1=10_000_000.0
    )
    picks_14 = dict.fromkeys(range(1, 15), "h")

    tv = ticket_view(picks_14, views, game="ttt14", pool_params=params_high)
    assert tv.valuation_model == "actuarial"
    assert tv.share_source == "diagnostic_proxy_share"
    assert tv.actuarial is not None
    assert tv.ev == pytest.approx(tv.actuarial.roi, abs=1e-3)

    base, variants = cold_variants(
        views, picks_14, coldness=2, game="ttt14", pool_params=params_high
    )
    assert base.valuation_model == "actuarial"
    assert len(variants) == 2
    assert variants[0].ev is not None
    assert base.ev is not None
    assert variants[0].ev > base.ev

    plan_ticket, per_unit, units, reached, note = target_plan(
        views,
        target_amount=50_000.0,
        risk="balanced",
        pool_params=params_high,
    )
    assert plan_ticket.valuation_model == "actuarial"
    assert per_unit is not None
    assert per_unit > 0
    assert units >= 1
    assert isinstance(reached, bool)
    assert "精算" in note or "稀释" in note


def test_pool_award_offer_uses_poisson_dilution_cap_and_tax() -> None:
    """Slice 3: Offer.select applies Poisson dilution, ¥5M cap, 2nd tier & 20% tax."""
    from goalx_backend.evaluation.pool_award import Offer

    now = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
    # Huge cold pool where old naive math ignores ¥5M cap and 20% tax:
    # With probability=0.0005, rivals=0, pool=100M, unit=1:
    #   Uncapped pre-tax EV = 0.0005 * 100M - 2 = 49,998 (WRONG)
    #   Capped (5M) & 20% taxed (4M) -> EV = 0.0005 * 4M - 2 = 1,998 -> legal bid
    # With probability=4.5e-7, rivals=0, pool=100M, unit=1:
    #   Uncapped pre-tax = 45 > 2 (FALSE POSITIVE without cap & tax!)
    #   Capped (5M) & 20% taxed (4M) -> 4.5e-7 * 4M = 1.80 <= 2.0 (MUST REJECT!)
    offer_should_reject = Offer(
        "ttt14",
        "26310",
        "camp-1",
        now - timedelta(hours=1),
        now,
        tuple(str(i) for i in range(14)),
        probability=4.5e-7,
        public_share=1e-9,
        forecast_sales=40_000_000,
        forecast_pool=100_000_000,
        share_source="diagnostic_proxy_share",
        unit_cap=5_000_000.0,
    )
    assert offer_should_reject.select(units=1) is None

    # Adding 2nd-tier equity pushes borderline offer strictly positive
    offer_with_t2 = Offer(
        "ttt14",
        "26311",
        "camp-1",
        now - timedelta(hours=1),
        now,
        tuple(str(i) for i in range(14)),
        probability=4.5e-7,
        public_share=1e-9,
        forecast_sales=40_000_000,
        forecast_pool=100_000_000,
        second_tier_fund=7_680_000.0,
        second_tier_prob=0.001,
        second_tier_share=0.00005,
        unit_cap=5_000_000.0,
    )
    assert offer_with_t2.select(units=1) is not None


def test_pricing_confirmation_pool_period_uses_cap_and_poisson_dilution() -> None:
    """Slice 3: _evaluate_pool_period enforces ¥5M cap and Poisson dilution."""
    from datetime import date

    from goalx_backend.evaluation.pricing_confirmation import (
        HistoricalPoolPeriod,
        _evaluate_pool_period,
    )

    # Tiny share combo with huge pool (rollover=¥80M, sales=¥40M -> total pool=¥106M):
    # With true_prob = 4.5e-7, share = 1e-12:
    #   Without cap & tax: E = 4.5e-7 * 106M - 2 = +45.7 -> would wrongly BUY!
    #   With ¥5M cap & 20% tax: E = 4.5e-7 * 4M - 2 = -0.20 <= 0 -> MUST NOT BUY!
    period = HistoricalPoolPeriod(
        period_id="26320",
        game="ttt14",
        business_date=date(2026, 12, 30),
        total_pool_sales_yuan=40_000_000.0,
        rollover_yuan=80_000_000.0,
        bonus_yuan=0.0,
        true_probs=(4.5e-7,),
        public_shares=(1e-12,),
        budget_yuan=100.0,
        stake_per_combo=2.0,
    )
    row, bet = _evaluate_pool_period(period)
    assert row["status"] == "active"
    assert row["selected_combos"] == []
    assert bet is None


def test_api_pool_evaluate_slip_and_pit_block(tmp_path: object) -> None:
    """Slice 4: API /evaluate-slip runs compound model and masks post-draw."""
    from pathlib import Path

    from fastapi.testclient import TestClient

    from goalx_backend.config import Settings
    from goalx_backend.db import connect, migrate
    from goalx_backend.main import create_app

    root = Path(str(tmp_path))
    db_path = root / "pool_api.sqlite"
    conn = connect(db_path)
    migrate(conn)
    pid = pool_store.upsert_pool_period(
        conn, "ttt14", "26350", "2099-12-30T14:00:00+00:00"
    )
    matches = [
        pool_store.PoolMatchInput(
            match_seq=i,
            source_match_id=f"2099{i:02d}",
            league="英超",
            kickoff_utc="2099-12-30T16:00:00+00:00",
            home_team=f"主{i}",
            away_team=f"客{i}",
            euro_odds=(2.0, 3.2, 3.8),
        )
        for i in range(1, 15)
    ]
    pool_store.replace_pool_matches(conn, pid, matches)
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=i, shares={"3": 0.48, "1": 0.28, "0": 0.24}
            )
            for i in range(1, 15)
        ],
        origin="estimated",
        source="snap",
        captured_at="2026-12-30T01:00:00+00:00",
    )
    # Post-draw pool state (published in 2099-12-31, strictly in the future!)
    pool_store.upsert_pool_state(
        conn,
        pid,
        sales_amount=40_000_000.0,
        rollover_in=50_000_000.0,
        prize_tiers={"source": "zucai_official"},
        published_at="2099-12-31T02:00:00+00:00",
        source="zucai_official",
    )
    conn.commit()
    conn.close()

    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=root / "research.sqlite",
            corpus_root=root / "corpus",
        )
    )
    client = TestClient(app)

    # Ticket 03 pagination/summary params still intact
    list_resp = client.get(
        "/api/v1/pool/periods?market_code=ttt14&limit=10&offset=0&summary_only=true&q=26350"
    )
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    # Detail marks post-draw state as NOT pre-sale safe
    detail = client.get("/api/v1/pool/periods/26350").json()
    assert detail["state_is_pre_sale_safe"] is False

    picks_duplex = {str(i): (["3", "1"] if i == 1 else ["3"]) for i in range(1, 15)}

    # Without explicit sales_amount, post-draw sales row is masked -> 422
    blocked = client.post(
        "/api/v1/pool/evaluate-slip",
        json={"period_no": "26350", "market_code": "ttt14", "picks": picks_duplex},
    )
    assert blocked.status_code == 422

    # With explicit pre-sale sales/rollover/bonus -> full compound actuarial valuation
    ok = client.post(
        "/api/v1/pool/evaluate-slip",
        json={
            "period_no": "26350",
            "market_code": "ttt14",
            "picks": picks_duplex,
            "estimated_sales_amount": 40_000_000.0,
            "rollover_in": 35_000_000.0,
            "bonus_1": 10_000_000.0,
        },
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["valuation_model"] == "actuarial"
    assert body["combination_count"] == 2
    assert body["stake"] == 4.0
    assert body["fund_1_bonus"] == 10_000_000.0
    assert body["tier2_expected_payout"] > 0.0
    assert body["downside_quantiles"]["p05"] <= body["downside_quantiles"]["p95"]

    # cold-variants with explicit pre-sale sales uses actuarial valuation
    cv = client.post(
        "/api/v1/pool/cold-variants",
        json={
            "period_no": "26350",
            "market_code": "ttt14",
            "estimated_sales_amount": 40_000_000.0,
            "rollover_in": 35_000_000.0,
            "bonus_1": 10_000_000.0,
        },
    )
    assert cv.status_code == 200, cv.text
    assert cv.json()["base"]["valuation_model"] == "actuarial"
    assert cv.json()["base"]["actuarial"] is not None


def test_simultaneous_tier1_tier2_bimodal_tax_cliff_no_jensen_bias() -> None:
    """Bimodal (K_1, K_2) tax cliff must integrate jointly, zero Jensen bias."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        _eval_simultaneous_tier1_tier2,
        _eval_state_combined,
        _negbin_dist_points,
    )

    # Bimodal tier-1 distribution: 50% ¥0 + 50% ¥4,000.
    # (a) existing = ¥10,000.00 (untaxed!) -> g1=¥4,000 triggers full cliff tax:
    #     0.5*0 + 0.5*(0.20*14,000) = ¥1,400 tax, ¥600 net incremental.
    t1_pre, t2_pre, cond_tax, cond_after = _eval_simultaneous_tier1_tier2(
        [(0.5, 0.0), (0.5, 4_000.0)],
        [(1.0, 0.0)],
        existing_group_gross=10_000.0,
    )
    assert t1_pre == pytest.approx(2_000.0)
    assert t2_pre == pytest.approx(0.0)
    assert cond_tax == pytest.approx(1_400.0)
    assert cond_after == pytest.approx(600.0)

    # (b) existing = ¥10,000.01 (already taxed!) -> incremental 20% only on g1:
    #     0.5*0 + 0.5*(0.80*4,000) = ¥1,600 net incremental.
    _, _, tax_inc, after_inc = _eval_simultaneous_tier1_tier2(
        [(0.5, 0.0), (0.5, 4_000.0)],
        [(1.0, 0.0)],
        existing_group_gross=10_000.01,
    )
    assert tax_inc == pytest.approx(400.0, abs=0.01)
    assert after_inc == pytest.approx(1_600.0, abs=0.01)

    # Straddling ¥10,000 from below: E[G1]=¥5,500 (naive tax=¥0, net=¥5,500)
    # vs exact 0.5*¥0 + 0.5*(0.8*¥11,000) = ¥4,400.
    t1_b, _, tax_b, after_b = _eval_simultaneous_tier1_tier2(
        [(0.5, 0.0), (0.5, 11_000.0)],
        [(1.0, 0.0)],
        existing_group_gross=0.0,
    )
    assert t1_b == pytest.approx(5_500.0)
    assert tax_b == pytest.approx(1_100.0)
    assert after_b == pytest.approx(4_400.0)

    # Compare _eval_state_combined against brute-force double loop on Poisson PMFs.
    params = PoolActuarialParams(sales_amount=20_000_000.0, rollover_in=0.0)
    funds = (15_000.0, 0.0, 8_000.0, 0.0)
    lam_1, lam_2 = 1.2, 2.5
    p1 = _negbin_dist_points(lam_1, 1, funds[0], params.base_cap, 0.0, None, 0.0)
    p2 = _negbin_dist_points(lam_2, 2, funds[2], params.base_cap, 0.0, None, 0.0)
    ref_tax = 0.0
    ref_net = 0.0
    for w1, g1 in p1:
        for w2, g2 in p2:
            tot = g1 + g2
            tx = 0.20 * tot if tot > 10_000.0 else 0.0
            ref_tax += w1 * w2 * tx
            ref_net += w1 * w2 * (tot - tx)
    _, _, got_tax, got_net, _ = _eval_state_combined(
        p_state=1.0,
        lam_1=lam_1,
        lam_2=lam_2,
        n_self_1=1,
        n_self_2=2,
        funds=funds,
        params=params,
        existing_group_gross=0.0,
    )
    assert got_tax == pytest.approx(ref_tax, abs=1e-6)
    assert got_net == pytest.approx(ref_net, abs=1e-6)


def test_compound_pick9_exact_union_prob_and_joint_tax_cliff() -> None:
    """Compound pick9 sums simultaneously winning subsets before ¥10k tax cliff."""
    from goalx_backend.betting.pool_strategy import (
        PoolActuarialParams,
        _run_pick9_actuarial,
        evaluate_pool_slip_actuarial,
    )

    # 10 matches, 1 pick each -> C(10, 9) = 10 overlapping 9-match subsets.
    # Each subset alone wins ~¥2,000 (tax-free), while hitting ALL 10 wins
    # 10 * ~¥2,000 = ~¥20,000 (> ¥10,000 -> 20% tax!).
    p_each = 0.60
    s_each = 0.50
    views = _make_14_match_views(
        probs=[(p_each, 0.25, 0.15)] * 14,
        shares=[(s_each, 0.25, 0.25)] * 14,
    )
    picks = {i: ["h"] for i in range(1, 11)}
    # M = 15_000_000, s_sub = 0.5^9 = 1/512 -> lam ≈ 29,297
    # Fund = 0.64 * 30M + 30M = 49.2M
    # -> single subset gross ≈ ¥1,679 (<< ¥10,000 tax-free threshold!)
    # -> all-10-hit gross ≈ 10 * ¥1,679 = ¥16,790 (>> ¥10,000 -> 20% tax!)
    params = PoolActuarialParams(sales_amount=30_000_000.0, rollover_in=30_000_000.0)
    res = evaluate_pool_slip_actuarial(
        picks, views, game="pick9", params=params, multiple=1
    )
    expected_exact_prob = (p_each**10) + 10.0 * (p_each**9) * (1.0 - p_each)
    assert res.combination_count == 10
    assert res.estimation_method == "exact"
    assert res.tier1_hit_prob == pytest.approx(expected_exact_prob, rel=1e-9)
    assert res.tier1_hit_prob < min(1.0, 10.0 * (p_each**9))
    assert res.expected_tax_withheld > 0.0
    assert res.expected_after_tax_return < res.expected_pre_tax_return

    # Atom weights sum exactly to tier1_hit_prob (disjoint partition).
    probs_map = {i: {"h": p_each, "d": 0.25, "a": 0.15} for i in range(1, 11)}
    shares_map = {i: {"h": s_each, "d": 0.25, "a": 0.25} for i in range(1, 11)}
    out = _run_pick9_actuarial(
        dict.fromkeys(range(1, 11), ("h",)),
        list(range(1, 11)),
        probs_map,
        shares_map,
        params,
        1,
        None,
        0.0,
        20261230,
    )
    assert sum(w for _, w in out[6]) == pytest.approx(expected_exact_prob, rel=1e-9)
