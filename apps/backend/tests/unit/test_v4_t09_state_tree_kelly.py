"""Ex-V4-8: State-tree concurrent portfolio Kelly & above-cliff discrete sizing."""

from __future__ import annotations

import math

import pytest

from goalx_backend.betting.tax import (
    INCIDENTAL_TAX_RATE,
    TAX_FREE_THRESHOLD,
    tax_on_prize,
)
from goalx_backend.betting.tax_cliff import (
    DEAD_ZONE_UPPER_PRIZE,
    OpenLiveTaxBet,
    PortfolioTicketInput,
    TaxLegRef,
    concurrent_portfolio_kelly,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix, matrix_from_lambdas
from goalx_backend.settlement import (
    LegSpec,
    ResultFacts,
    base_ticket_win_payout,
    judge_leg,
)


def _brute_force_single_ticket_after_tax_kelly(
    *,
    bankroll: float,
    leg_odds: list[float],
    p_cons: float,
    kelly_fraction: float,
    max_single_fraction: float,
) -> tuple[float, float, float]:
    """Independent ground truth: scan every even ¥2 stake up to legal cap."""
    base_dec, _ = base_ticket_win_payout(leg_odds)
    base_prize = float(base_dec)
    unit_odds = base_prize / 2.0
    after_odds = unit_odds * (1.0 - INCIDENTAL_TAX_RATE)
    ev_tf = p_cons * unit_odds - 1.0
    ev_tx = p_cons * after_odds - 1.0
    legal_cap = int(min(bankroll * max_single_fraction, bankroll - 2.0)) // 2 * 2
    tf_cap = (
        int(min(TAX_FREE_THRESHOLD / unit_odds, bankroll * max_single_fraction))
        // 2
        * 2
    )
    if ev_tf > 0.0:
        tf_target = (
            int(bankroll * (ev_tf / (unit_odds - 1.0)) * kelly_fraction) // 2 * 2
        )
        band1_hi = min(tf_cap, tf_target, legal_cap)
    else:
        band1_hi = 0
    if ev_tx > 0.0 and after_odds > 1.0:
        tx_target = (
            int(bankroll * (ev_tx / (after_odds - 1.0)) * kelly_fraction) // 2 * 2
        )
        band2_hi = min(tx_target, legal_cap)
    else:
        band2_hi = 0

    best_stake = 0.0
    best_growth = 0.0
    best_tax = 0.0
    hi = max(band1_hi, band2_hi)
    for stake in range(2, hi + 1, 2):
        gross = (stake / 2.0) * base_prize
        tax_amt, net = tax_on_prize(gross)
        if gross <= TAX_FREE_THRESHOLD + 1e-12:
            if stake > band1_hi:
                continue
        elif gross <= DEAD_ZONE_UPPER_PRIZE + 1e-12 or stake > band2_hi:
            continue
        w_win = bankroll - stake + net
        w_lose = bankroll - stake
        if w_win <= 0.0 or w_lose <= 0.0:
            continue
        g = p_cons * math.log(w_win / bankroll) + (1.0 - p_cons) * math.log(
            w_lose / bankroll
        )
        if g > best_growth + 1e-12:
            best_growth = g
            best_stake = float(stake)
            best_tax = round(p_cons * tax_amt, 2)
    return best_stake, best_tax, round(best_growth, 6)


def test_single_haircut_continuity_and_exact_2yuan_degeneration() -> None:
    """p_lower=None vs p_lower=p_hat - k*sigma_p must match identically (no cliff)."""
    cases = [
        ([2.50], 0.46, 0.02, 1.0, 100_000.0, 0.25, 0.05),
        ([1.998], 0.56, 0.015, 1.0, 80_000.0, 0.25, 0.05),
        ([2.42, 1.66], 0.30, 0.01, 1.5, 50_000.0, 0.25, 0.05),
    ]
    for odds, p_hat, sigma_p, k, bankroll, kf, cap_frac in cases:
        p_lower = p_hat - k * sigma_p
        implicit = concurrent_portfolio_kelly(
            bankroll=bankroll,
            kelly_fraction=kf,
            max_single_fraction=cap_frac,
            k_conservative=k,
            tickets=[
                PortfolioTicketInput(
                    ticket_id="t1",
                    tax_group="2026-12-30",
                    correlation_group="fx-1",
                    leg_odds=odds,
                    p_hat=p_hat,
                    sigma_p=sigma_p,
                )
            ],
        )
        explicit = concurrent_portfolio_kelly(
            bankroll=bankroll,
            kelly_fraction=kf,
            max_single_fraction=cap_frac,
            k_conservative=k,
            tickets=[
                PortfolioTicketInput(
                    ticket_id="t1",
                    tax_group="2026-12-30",
                    correlation_group="fx-1",
                    leg_odds=odds,
                    p_hat=p_hat,
                    sigma_p=sigma_p,
                    p_lower=p_lower,
                )
            ],
        )
        assert implicit.allocations[0].baker_mchale_shrink == 1.0
        assert explicit.allocations[0].baker_mchale_shrink == 1.0
        assert implicit.allocations[0].joint_odds == explicit.allocations[0].joint_odds
        assert (
            implicit.allocations[0].recommended_stake
            == explicit.allocations[0].recommended_stake
        )
        assert implicit.expected_tax == explicit.expected_tax
        assert (
            implicit.expected_after_tax_log_growth
            == explicit.expected_after_tax_log_growth
        )
        # Official rounded ¥2 base ticket odds must be used even when p_lower is None.
        base_dec, _ = base_ticket_win_payout(odds)
        assert implicit.allocations[0].joint_odds == pytest.approx(
            float(base_dec) / 2.0, abs=1e-4
        )
        # Exact ¥2 match against independent brute-force single-ticket discrete Kelly.
        gt_stake, gt_tax, gt_growth = _brute_force_single_ticket_after_tax_kelly(
            bankroll=bankroll,
            leg_odds=odds,
            p_cons=p_lower,
            kelly_fraction=kf,
            max_single_fraction=cap_frac,
        )
        assert implicit.allocations[0].recommended_stake == gt_stake
        assert implicit.expected_tax == gt_tax
        assert implicit.expected_after_tax_log_growth == pytest.approx(
            gt_growth, abs=1e-6
        )


def _exhaustive_matrix_expected_tax(
    matrix: ScoreMatrix,
    ticket_specs: list[tuple[TaxLegRef, float, float]],
) -> tuple[float, float]:
    """Independent 10x10 exhaustive expected (tax, after_tax_ev_growth) on bankroll."""
    total_tax = 0.0
    total_prob = 0.0
    for h in range(len(matrix.grid)):
        for a in range(len(matrix.grid)):
            p = matrix.grid[h][a]
            total_prob += p
            facts = ResultFacts(home_goals=h, away_goals=a)
            gross = 0.0
            for leg, stake, unit_odds in ticket_specs:
                res = judge_leg(
                    LegSpec(
                        fixture_id=leg.fixture_id,
                        market_code=leg.market_code,
                        selection_code=leg.selection_code,
                        locked_odds=unit_odds,
                        goal_line=leg.goal_line,
                    ),
                    facts,
                )
                if res.hit is True:
                    gross += stake * unit_odds
            t_amt, _ = tax_on_prize(gross)
            total_tax += p * t_amt
    assert total_prob == pytest.approx(1.0, abs=1e-12)
    return round(total_tax, 2), total_tax


def test_ex_v4_8_same_fixture_dutching_zero_phantom_tax() -> None:
    """CRS 1:0 @7.50 (<=¥10k) + CRS 2:0 @8.00 (<=¥10k) NEVER hit together -> tax=¥0."""
    mat = ScoreMatrix.from_lambdas(1.6, 0.9, rho=-0.05)
    p_10 = mat.crs()["1:0"]
    p_20 = mat.crs()["2:0"]
    o_10 = round(1.15 / p_10, 2)
    o_20 = round(1.15 / p_20, 2)
    leg_10 = TaxLegRef(fixture_id=101, market_code="crs", selection_code="1:0")
    leg_20 = TaxLegRef(fixture_id=101, market_code="crs", selection_code="2:0")

    # 1. With ScoreMatrix: both tickets have +15% edge -> both allocated, tax=¥0.
    resp_mat = concurrent_portfolio_kelly(
        bankroll=200_000.0,
        kelly_fraction=1.0,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="crs-10",
                tax_group="2026-12-30",
                correlation_group="fx-101:crs:1:0",
                leg_odds=[o_10],
                p_hat=p_10,
                sigma_p=0.0,
                legs=(leg_10,),
            ),
            PortfolioTicketInput(
                ticket_id="crs-20",
                tax_group="2026-12-30",
                correlation_group="fx-101:crs:2:0",
                leg_odds=[o_20],
                p_hat=p_20,
                sigma_p=0.0,
                legs=(leg_20,),
            ),
        ],
        score_matrices={101: mat},
    )
    assert resp_mat.method == "exact_state_tree"
    assert resp_mat.expected_tax == 0.0
    a10 = next(a for a in resp_mat.allocations if a.ticket_id == "crs-10")
    a20 = next(a for a in resp_mat.allocations if a.ticket_id == "crs-20")
    assert a10.recommended_stake > 0.0
    assert a20.recommended_stake > 0.0
    assert a10.recommended_stake % 2 == 0
    assert a20.recommended_stake % 2 == 0
    assert a10.dead_zone_blocked is False
    assert a20.dead_zone_blocked is False
    assert a10.merged_group_gross_prize == pytest.approx(
        a10.recommended_stake * (float(base_ticket_win_payout([o_10])[0]) / 2.0),
        abs=0.01,
    )
    assert a20.merged_group_gross_prize == pytest.approx(
        a20.recommended_stake * (float(base_ticket_win_payout([o_20])[0]) / 2.0),
        abs=0.01,
    )

    # 2. Exact ¥1,200 + ¥1,200 case (Ex-V4-8 literal worked numbers): tax == ¥0.00!
    gt_tax, _ = _exhaustive_matrix_expected_tax(
        mat, [(leg_10, 1200.0, 7.50), (leg_20, 1200.0, 8.00)]
    )
    assert gt_tax == 0.0

    # 3. Without ScoreMatrix (pure legs + p_hat): mutually exclusive => tax == ¥0.00!
    resp_nomat = concurrent_portfolio_kelly(
        bankroll=50_000.0,
        kelly_fraction=1.0,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="crs-10",
                tax_group="2026-12-30",
                correlation_group="fx-101:shared",
                leg_odds=[7.50],
                p_hat=0.18,
                sigma_p=0.0,
                legs=(leg_10,),
            ),
            PortfolioTicketInput(
                ticket_id="crs-20",
                tax_group="2026-12-30",
                correlation_group="fx-101:shared",
                leg_odds=[8.00],
                p_hat=0.17,
                sigma_p=0.0,
                legs=(leg_20,),
            ),
        ],
    )
    assert resp_nomat.method == "exact_state_tree"
    assert resp_nomat.expected_tax == 0.0
    b10 = next(a for a in resp_nomat.allocations if a.ticket_id == "crs-10")
    b20 = next(a for a in resp_nomat.allocations if a.ticket_id == "crs-20")
    # Both reach ~¥1,200 (gross <= ¥10,000 each) despite combined sum > ¥18,000!
    assert b10.recommended_stake == 1332.0  # floor_even(10000 / 7.50)
    assert b20.recommended_stake == 1250.0  # floor_even(10000 / 8.00)
    assert b10.merged_group_gross_prize == 9990.0
    assert b20.merged_group_gross_prize == 10_000.0


def _exhaustive_hafu_expected_tax(
    mat: ScoreMatrix,
    alpha: float,
    s_hh: float,
    s_had: float,
) -> float:
    half_mat = matrix_from_lambdas(mat.lam_home * alpha, mat.lam_away * alpha)
    sec_mat = matrix_from_lambdas(
        mat.lam_home * (1.0 - alpha), mat.lam_away * (1.0 - alpha)
    )
    total = 0.0
    for h1 in range(len(half_mat)):
        for a1 in range(len(half_mat)):
            ph = half_mat[h1][a1]
            if ph < 1e-12:
                continue
            for h2 in range(len(sec_mat)):
                for a2 in range(len(sec_mat)):
                    ps = sec_mat[h2][a2]
                    if ps < 1e-12:
                        continue
                    facts = ResultFacts(
                        home_goals=h1 + h2,
                        away_goals=a1 + a2,
                        half_home_goals=h1,
                        half_away_goals=a1,
                    )
                    g = 0.0
                    if judge_leg(
                        LegSpec(
                            fixture_id=102,
                            market_code="hafu",
                            selection_code="hh",
                            locked_odds=6.0,
                        ),
                        facts,
                    ).hit:
                        g += s_hh * 6.0
                    if judge_leg(
                        LegSpec(
                            fixture_id=102,
                            market_code="had",
                            selection_code="h",
                            locked_odds=2.5,
                        ),
                        facts,
                    ).hit:
                        g += s_had * 2.5
                    total += ph * ps * tax_on_prize(g)[0]
    return total


def test_ex_v4_8_compatible_cross_market_merges_tax_on_1_0() -> None:
    """CRS 1:0 + HAD H on same fixture MUST merge payouts on score 1:0 and tax >¥10k."""
    mat = ScoreMatrix.from_lambdas(1.6, 0.9, rho=-0.05)
    p_10 = mat.crs()["1:0"]
    p_h = mat.had()["h"]
    leg_10 = TaxLegRef(fixture_id=102, market_code="crs", selection_code="1:0")
    leg_h = TaxLegRef(fixture_id=102, market_code="had", selection_code="h")

    # Strong after-tax edge on both tickets so BOTH allocate and collide on 1:0!
    resp = concurrent_portfolio_kelly(
        bankroll=200_000.0,
        kelly_fraction=1.0,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="crs-10",
                tax_group="2026-12-30",
                correlation_group="fx-102:crs",
                leg_odds=[14.0],
                p_hat=p_10,
                sigma_p=0.0,
                legs=(leg_10,),
            ),
            PortfolioTicketInput(
                ticket_id="had-h",
                tax_group="2026-12-30",
                correlation_group="fx-102:had",
                leg_odds=[2.50],
                p_hat=p_h,
                sigma_p=0.0,
                legs=(leg_h,),
            ),
        ],
        score_matrices={102: mat},
    )
    assert resp.method == "exact_state_tree"
    a10 = next(a for a in resp.allocations if a.ticket_id == "crs-10")
    ah = next(a for a in resp.allocations if a.ticket_id == "had-h")
    s10, sh = a10.recommended_stake, ah.recommended_stake
    assert s10 > 0.0
    assert sh > 0.0
    gt_tax, _ = _exhaustive_matrix_expected_tax(
        mat, [(leg_10, s10, 14.0), (leg_h, sh, 2.50)]
    )
    # Exact agreement with independent 10x10 matrix enumeration!
    assert resp.expected_tax == pytest.approx(gt_tax, abs=0.01)
    assert a10.merged_group_gross_prize == pytest.approx(
        s10 * 14.0 + sh * 2.50, abs=0.01
    )
    assert ah.merged_group_gross_prize == pytest.approx(
        s10 * 14.0 + sh * 2.50, abs=0.01
    )
    assert s10 * 14.0 + sh * 2.50 > TAX_FREE_THRESHOLD
    assert resp.expected_tax > 0.0

    # Also verify exact H1xH2 joint grid when hafu leg is present!
    alpha = 0.42
    leg_hh = TaxLegRef(fixture_id=102, market_code="hafu", selection_code="hh")
    gt_hafu_tax = _exhaustive_hafu_expected_tax(mat, alpha, 1000.0, 2000.0)
    p_hh = mat.hafu(half_split=alpha)["hh"]
    resp_hafu = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        kelly_fraction=1.0,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="hafu-hh",
                tax_group="2026-12-30",
                correlation_group="fx-102:hafu",
                leg_odds=[6.0],
                p_hat=p_hh,
                sigma_p=0.0,
                legs=(leg_hh,),
            ),
            PortfolioTicketInput(
                ticket_id="had-h",
                tax_group="2026-12-30",
                correlation_group="fx-102:had",
                leg_odds=[2.5],
                p_hat=p_h,
                sigma_p=0.0,
                legs=(leg_h,),
            ),
        ],
        score_matrices={102: mat},
        half_splits={102: alpha},
    )
    assert resp_hafu.method == "exact_state_tree"
    s_hh_act = next(
        a.recommended_stake for a in resp_hafu.allocations if a.ticket_id == "hafu-hh"
    )
    s_had_act = next(
        a.recommended_stake for a in resp_hafu.allocations if a.ticket_id == "had-h"
    )
    gt_hafu_tax_act = _exhaustive_hafu_expected_tax(mat, alpha, s_hh_act, s_had_act)
    assert gt_hafu_tax > 0.0
    assert resp_hafu.expected_tax == pytest.approx(round(gt_hafu_tax_act, 2), abs=0.01)


def test_ex_v4_8_cross_match_4_state_and_shared_leg_parlays_8_state() -> None:
    """Two independent tickets -> exact 4-state tax; shared-leg parlays -> 8-state."""
    # 4-state independent check:
    p1, p2 = 0.55, 0.50
    o1, o2 = 2.50, 2.50
    bankroll = 200_000.0
    resp = concurrent_portfolio_kelly(
        bankroll=bankroll,
        kelly_fraction=0.5,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="t1",
                tax_group="2026-12-30",
                correlation_group="fx-1",
                leg_odds=[o1],
                p_hat=p1,
                sigma_p=0.0,
                legs=(TaxLegRef(fixture_id=1, market_code="had", selection_code="h"),),
            ),
            PortfolioTicketInput(
                ticket_id="t2",
                tax_group="2026-12-30",
                correlation_group="fx-2",
                leg_odds=[o2],
                p_hat=p2,
                sigma_p=0.0,
                legs=(TaxLegRef(fixture_id=2, market_code="had", selection_code="h"),),
            ),
        ],
    )
    assert resp.method == "exact_state_tree"
    s1 = resp.allocations[0].recommended_stake
    s2 = resp.allocations[1].recommended_stake
    # Independent 4-state enumeration (1,1), (1,0), (0,1), (0,0)
    states = [
        (p1 * p2, s1 * o1 + s2 * o2),
        (p1 * (1.0 - p2), s1 * o1),
        ((1.0 - p1) * p2, s2 * o2),
        ((1.0 - p1) * (1.0 - p2), 0.0),
    ]
    gt_tax = sum(prob * tax_on_prize(gross)[0] for prob, gross in states)
    gt_growth = sum(
        prob * math.log((bankroll - s1 - s2 + tax_on_prize(gross)[1]) / bankroll)
        for prob, gross in states
    )
    assert resp.expected_tax == pytest.approx(round(gt_tax, 2), abs=0.01)
    assert resp.expected_after_tax_log_growth == pytest.approx(
        round(gt_growth, 6), abs=1e-6
    )

    # Shared-leg parlays: A×B and A×C (exact 8-state tree, P(both) = pA*pB*pC).
    p_a, p_b, p_c = 0.65, 0.60, 0.60
    o_a, o_b, o_c = 1.80, 1.90, 1.90
    leg_a = TaxLegRef(fixture_id=11, market_code="had", selection_code="h")
    leg_b = TaxLegRef(fixture_id=12, market_code="had", selection_code="h")
    leg_c = TaxLegRef(fixture_id=13, market_code="had", selection_code="h")
    parlay_resp = concurrent_portfolio_kelly(
        bankroll=150_000.0,
        kelly_fraction=0.5,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="ab",
                tax_group="2026-12-30",
                correlation_group="parlay-ab",
                leg_odds=[o_a, o_b],
                p_hat=p_a * p_b,
                sigma_p=0.0,
                legs=(leg_a, leg_b),
                leg_probs=(p_a, p_b),
            ),
            PortfolioTicketInput(
                ticket_id="ac",
                tax_group="2026-12-30",
                correlation_group="parlay-ac",
                leg_odds=[o_a, o_c],
                p_hat=p_a * p_c,
                sigma_p=0.0,
                legs=(leg_a, leg_c),
                leg_probs=(p_a, p_c),
            ),
        ],
    )
    assert parlay_resp.method == "exact_state_tree"
    sab = parlay_resp.allocations[0].recommended_stake
    sac = parlay_resp.allocations[1].recommended_stake
    base_ab = float(base_ticket_win_payout([o_a, o_b])[0])
    base_ac = float(base_ticket_win_payout([o_a, o_c])[0])
    gt_p_tax = 0.0
    gt_p_growth = 0.0
    for ha in (0, 1):
        for hb in (0, 1):
            for hc in (0, 1):
                prob = (
                    (p_a if ha else 1 - p_a)
                    * (p_b if hb else 1 - p_b)
                    * (p_c if hc else 1 - p_c)
                )
                gross = ((sab / 2.0) * base_ab if ha and hb else 0.0) + (
                    (sac / 2.0) * base_ac if ha and hc else 0.0
                )
                t_amt, net = tax_on_prize(gross)
                gt_p_tax += prob * t_amt
                gt_p_growth += prob * math.log(
                    (150_000.0 - sab - sac + net) / 150_000.0
                )
    assert parlay_resp.expected_tax == pytest.approx(round(gt_p_tax, 2), abs=0.01)
    assert parlay_resp.expected_after_tax_log_growth == pytest.approx(
        round(gt_p_growth, 6), abs=1e-6
    )


def test_ex_v4_8_above_cliff_two_band_global_search() -> None:
    """¥200,000 bankroll, @2.50 jumps past (¥4,000, ¥5,000] dead zone when optimal."""
    # High edge: p=0.65, odds=2.50, taxed odds=2.00 -> s=¥10,000 strictly beats ¥4,000!
    jump = concurrent_portfolio_kelly(
        bankroll=200_000.0,
        kelly_fraction=0.25,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="hi-edge",
                tax_group="2026-12-30",
                correlation_group="fx-200",
                leg_odds=[2.50],
                p_hat=0.65,
                sigma_p=0.0,
            )
        ],
    )
    a_jump = jump.allocations[0]
    assert a_jump.tax_free_stake_cap == 4000.0
    assert a_jump.recommended_stake > 5000.0
    assert a_jump.recommended_stake == 10_000.0
    assert a_jump.recommended_stake % 2 == 0
    assert a_jump.merged_group_gross_prize == 25_000.0
    assert a_jump.dead_zone_blocked is False
    assert jump.expected_tax == pytest.approx(0.65 * 5000.0, abs=0.01)
    gt_stake, gt_tax, gt_growth = _brute_force_single_ticket_after_tax_kelly(
        bankroll=200_000.0,
        leg_odds=[2.50],
        p_cons=0.65,
        kelly_fraction=0.25,
        max_single_fraction=0.05,
    )
    assert a_jump.recommended_stake == gt_stake
    assert jump.expected_tax == gt_tax
    assert jump.expected_after_tax_log_growth == pytest.approx(gt_growth, abs=1e-6)

    # Moderate edge: p=0.55, odds=2.50 -> after-tax utility does NOT beat ¥4,000 cap!
    stop = concurrent_portfolio_kelly(
        bankroll=200_000.0,
        kelly_fraction=0.25,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="mod-edge",
                tax_group="2026-12-30",
                correlation_group="fx-201",
                leg_odds=[2.50],
                p_hat=0.55,
                sigma_p=0.0,
            )
        ],
    )
    a_stop = stop.allocations[0]
    assert a_stop.recommended_stake == 4000.0
    assert a_stop.merged_group_gross_prize == 10_000.0
    assert stop.expected_tax == 0.0
    assert a_stop.dead_zone_blocked is False


def test_open_bet_mutex_vs_compatible_and_stratified_mc() -> None:
    """Open live bet mutex adds ¥0 tax; >4096 states uses stratified MC."""
    open_bet = OpenLiveTaxBet(
        bet_id=77,
        tax_group="2026-12-30",
        stake=1200.0,
        gross_prize=9000.0,
        legs=(TaxLegRef(fixture_id=301, market_code="crs", selection_code="1:0"),),
    )
    # Candidate buys CRS 2:0 (mutually exclusive with open CRS 1:0) => zero tax!
    mutex_resp = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        kelly_fraction=1.0,
        max_single_fraction=0.05,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="crs-20",
                tax_group="2026-12-30",
                correlation_group="fx-301:crs:2:0",
                leg_odds=[8.00],
                p_hat=0.18,
                sigma_p=0.0,
                legs=(
                    TaxLegRef(fixture_id=301, market_code="crs", selection_code="2:0"),
                ),
            )
        ],
        open_bets=[open_bet],
    )
    assert mutex_resp.method == "exact_state_tree"
    assert mutex_resp.expected_tax == 0.0
    assert mutex_resp.allocations[0].recommended_stake == 1250.0

    # 13 independent tickets => 2^13 = 8192 > 4096 => deterministic stratified_mc!
    tickets_13 = [
        PortfolioTicketInput(
            ticket_id=f"t{i}",
            tax_group="2026-12-30",
            correlation_group=f"fx-{400 + i}",
            leg_odds=[2.50],
            p_hat=0.45,
            sigma_p=0.0,
            legs=(
                TaxLegRef(fixture_id=400 + i, market_code="had", selection_code="h"),
            ),
        )
        for i in range(13)
    ]
    mc1 = concurrent_portfolio_kelly(
        bankroll=200_000.0, kelly_fraction=0.25, tickets=tickets_13, mc_seed=42
    )
    mc2 = concurrent_portfolio_kelly(
        bankroll=200_000.0, kelly_fraction=0.25, tickets=tickets_13, mc_seed=42
    )
    assert mc1.method == "stratified_mc"
    assert mc1.mc_std_error is not None
    assert mc1.mc_std_error >= 0.0
    assert mc1 == mc2


def _make_ticket_entry(
    conn,
    fid: int,
    at,
    *,
    market: str,
    selection: str,
    odds: float,
    p_hat: float,
    sigma_p: float = 0.01,
    goal_line: float | None = None,
):
    from goalx_backend.betting import approval, decision
    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
    from goalx_backend.modelling.calibrated import Estimate

    page = approval.menu_receipt(conn, at)
    assert page is not None
    face = approval.official_face(conn, page, fid, at)
    assert face is not None
    part = face.menu.markets[market]
    part.prices[selection] = odds
    est = Estimate(p_hat, sigma_p, p_hat)
    v = Priced(
        status="priced",
        fixture_id=fid,
        market_code=market,
        selection_code=selection,
        goal_line=goal_line,
        valuation_id=f"v-{fid}-{market}-{selection}",
        quote_version="q",
        calibration_version="cal",
        policy_version="strict_change_5m",
        evidence_grade=EvidenceGrade.STRICT,
        model_version="model",
        data_version="data",
        decision_cutoff_utc=at,
        quote_published_at_utc=at,
        local_received_at_utc=at,
        quote_confirmed_at_utc=at,
        reference_anchor_at_utc=at,
        effective_salestop_utc=face.stop(market),
        reasons=(),
        quoted_odds=odds,
        p_hat=p_hat,
        sigma_p=est.sigma,
        p_feasible_min=est.feasible,
        p_lower=est.lower,
        ev_point=odds * p_hat - 1.0,
        ev_lower=odds * est.lower - 1.0,
        ev_upper=odds * est.upper - 1.0,
        single_eligible=True,
        parlay_eligible=True,
    )
    ms = int(at.timestamp() * 1000)
    proof = decision.saleable.DecisionEvidence(ms + 60_000, ms, False, ms, ms, ms)
    return decision.Entry(v, face, proof)


def _seed_t09_api_refs(tmp_path):
    from datetime import UTC, datetime

    from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
    from goalx_backend.db import connect, migrate

    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    db_path = tmp_path / "t09_api.sqlite"
    conn = connect(db_path)
    migrate(conn)
    c10 = _make_ticket_entry(
        conn, 1, at, market="crs", selection="1:0", odds=7.50, p_hat=0.18, sigma_p=0.01
    )
    c20 = _make_ticket_entry(
        conn, 1, at, market="crs", selection="2:0", odds=8.00, p_hat=0.17, sigma_p=0.01
    )
    hi = _make_ticket_entry(
        conn, 2, at, market="had", selection="h", odds=2.50, p_hat=0.68, sigma_p=0.01
    )
    conn.close()
    assert isinstance(c10.value, Priced)
    assert isinstance(c20.value, Priced)
    assert isinstance(hi.value, Priced)
    return (
        db_path,
        c10.value.ref().model_dump(mode="json"),
        c20.value.ref().model_dump(mode="json"),
        hi.value.ref().model_dump(mode="json"),
    )


@pytest.mark.usefixtures("official_page")
def test_recommend_api_dutching_above_cliff_and_live_paper_seal(
    tmp_path, monkeypatch
) -> None:
    """HTTP /portfolio-kelly/recommend: Dutching, above_cliff, LIVE ¥0 seal, PAPER."""
    from fastapi.testclient import TestClient

    from goalx_backend.betting import account, decision, store
    from goalx_backend.config import Settings
    from goalx_backend.main import create_app

    db_path, ref_10, ref_20, ref_hi = _seed_t09_api_refs(tmp_path)

    def _book(c, when, ids=None):
        return {
            (1, "crs", "1:0"): _make_ticket_entry(
                c,
                1,
                when,
                market="crs",
                selection="1:0",
                odds=7.50,
                p_hat=0.18,
                sigma_p=0.01,
            ),
            (1, "crs", "2:0"): _make_ticket_entry(
                c,
                1,
                when,
                market="crs",
                selection="2:0",
                odds=8.00,
                p_hat=0.17,
                sigma_p=0.01,
            ),
            (2, "had", "h"): _make_ticket_entry(
                c,
                2,
                when,
                market="had",
                selection="h",
                odds=2.50,
                p_hat=0.68,
                sigma_p=0.01,
            ),
        }

    balance_holder = {"live": 200_000.0}
    monkeypatch.setattr(decision, "read_book", _book)
    monkeypatch.setattr(store, "bankroll_balance", lambda _: balance_holder["live"])

    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings=settings)) as client:
        url = "/api/v1/portfolio-kelly/recommend"

        # 1. Same-fixture Dutching across DISTINCT tickets -> 200, expected_tax == 0!
        dutch = client.post(
            url,
            json={
                "mode": "paper",
                "tickets": [
                    {"ticket_id": "d10", "legs": [ref_10]},
                    {"ticket_id": "d20", "legs": [ref_20]},
                ],
            },
        )
        assert dutch.status_code == 200, dutch.text
        dbody = dutch.json()
        assert dbody["method"] == "exact_state_tree"
        assert dbody["expected_tax"] == 0.0
        assert all(a["recommended_stake"] > 0 for a in dbody["allocations"])

        # 2. Same-fixture legs INSIDE a single parlay -> 409 SAME_FIXTURE_LEGS!
        bad_parlay = client.post(
            url,
            json={
                "mode": "paper",
                "tickets": [{"ticket_id": "bp", "legs": [ref_10, ref_20]}],
            },
        )
        assert bad_parlay.status_code == 409
        assert "SAME_FIXTURE_LEGS" in bad_parlay.json()["detail"]

        # 3. Duplicate ticket_id -> 409!
        dup = client.post(
            url,
            json={
                "mode": "paper",
                "tickets": [
                    {"ticket_id": "dup", "legs": [ref_10]},
                    {"ticket_id": "dup", "legs": [ref_20]},
                ],
            },
        )
        assert dup.status_code == 409

        # 4. Utility-winning above_cliff single (@2.50, p_lower=0.665, bankroll=200k).
        above = client.post(
            url,
            json={"mode": "live", "tickets": [{"ticket_id": "hi", "legs": [ref_hi]}]},
        )
        assert above.status_code == 200, above.text
        abody = above.json()
        assert abody["allocations"][0]["recommended_stake"] > 5000.0
        assert abody["allocations"][0]["dead_zone_blocked"] is False

        # 5. LIVE ¥0.00 governance seal -> refuses sizing (409).
        balance_holder["live"] = 0.0
        live_zero = client.post(
            url,
            json={"mode": "live", "tickets": [{"ticket_id": "hi", "legs": [ref_hi]}]},
        )
        assert live_zero.status_code == 409
        assert "available_balance_missing" in live_zero.json()["detail"]

        # 6. PAPER mode falls back to paper_account_face().bankroll_now when live == 0.
        paper_zero = client.post(
            url,
            json={"mode": "paper", "tickets": [{"ticket_id": "d10", "legs": [ref_10]}]},
        )
        assert paper_zero.status_code == 200, paper_zero.text
        assert paper_zero.json()["bankroll"] == account.INITIAL_BANKROLL
