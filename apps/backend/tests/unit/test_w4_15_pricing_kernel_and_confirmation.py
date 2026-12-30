"""
Wave 4 Ticket 15 行为与不变量回归测试（Rules R4 & R5）。

覆盖：
- 多市场联合去水反解 ``(s, τ, ρ, α_HT, σ_p)`` 与边际闭合 ``ScoreMatrix``；
- 四分之一/半球/整数盘精确亚盘拆分、半场盘反解与先验回退；
- 尖锐书商优先级 ``cid47 → cid3 → cid31`` 与软书商 ``cid8`` 隔离；
- 有界 Logit-Offset 参数空间残差（严禁概率空间双网格线性混合）、事件冲击默认关闭；
- Skellam 整数 ``HHAD`` 并列校准臂；
- R4 主实例：``HHAD(-1)`` 准入而 ``CRS(3:0)`` 被 ``EV_lower`` 拦截；
- R4 相邻边界：尖锐逆向变盘触发 ``adverse_selection_stale_trap``、停售拦截；
- PIT 防穿越哨兵：追加 ``SaleStop`` 之后报价逐位不变；
- 封存确认窗严格隔离与三项整票税后确认报告（含奖池休眠/唤醒与零死区）。
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from goalx_backend.betting.pricing_gate import (
    SelectionCandidate,
    compute_ev_lower,
    evaluate_selection_admission,
    evaluate_two_leg_parlay,
)
from goalx_backend.evaluation.pricing_confirmation import (
    DatedRecord,
    HistoricalPoolPeriod,
    HistoricalTicketRow,
    PreRegisteredThreshold,
    confirm_ev_lower_tax_free_kelly,
    confirm_hhad_cross_line_and_2leg,
    confirm_pool_rollover_conditional_wakeup,
    run_sealed_confirmation_suite,
    split_explore_confirm,
)
from goalx_backend.modelling.hhad_arms import SkellamTrainRow, fit_skellam_hhad
from goalx_backend.modelling.pricing_kernel import (
    MAX_DELTA_S,
    MAX_DELTA_TAU,
    Book1X2Quote,
    BookLineQuote,
    FundamentalResidualInput,
    MarketQuotesBundle,
    apply_bounded_logit_offset,
    batch_pricing_coverage,
    hhad_with_skellam,
    market_sigma,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_matrix import HALF_SPLIT, ScoreMatrix

_DECISION = datetime(2026, 12, 26, 13, 55, tzinfo=UTC)  # 21:55 CST
_SALESTOP = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)  # 22:00 CST
_PRE = _DECISION - timedelta(minutes=5)
_POST = _SALESTOP + timedelta(minutes=10)


def _sample_bundle(
    fixture_key: str = "j1:2026-12-26:001",
    *,
    include_future: bool = False,
    include_ht: bool = False,
    ah_book: str = "srct:ah:47",
    ou_book: str = "srct:ou:47",
) -> MarketQuotesBundle:
    q1x2 = [
        Book1X2Quote("srct:1x2:177", 1.54, 4.30, 6.20, _PRE),
        Book1X2Quote("srct:1x2:545", 1.53, 4.25, 6.10, _PRE - timedelta(minutes=2)),
        Book1X2Quote("srct:1x2:8", 1.48, 4.10, 5.90, _PRE),  # 软书商须忽略
    ]
    qah = [
        BookLineQuote(ah_book, -1.0, 1.92, 1.98, _PRE),
        BookLineQuote(ah_book, -1.25, 2.22, 1.72, _PRE),
        BookLineQuote("srct:ah:8", -0.5, 1.45, 2.70, _PRE),  # 软书商须忽略
    ]
    qou = [
        BookLineQuote(ou_book, 2.75, 1.90, 2.00, _PRE),
        BookLineQuote("srct:ou:3", 2.50, 1.70, 2.20, _PRE),
    ]
    if include_future:
        q1x2.append(Book1X2Quote("srct:1x2:177", 2.80, 3.20, 2.50, _POST))
        qah.append(BookLineQuote(ah_book, 0.0, 2.10, 1.80, _POST))
        qou.append(BookLineQuote("srct:ou:47", 1.50, 2.50, 1.55, _POST))
    ht_ah = (BookLineQuote("srct:ah:47", -0.5, 2.05, 1.85, _PRE),) if include_ht else ()
    ht_ou = (BookLineQuote("srct:ou:47", 1.25, 2.15, 1.75, _PRE),) if include_ht else ()
    return MarketQuotesBundle(
        fixture_key=fixture_key,
        decision_clock=_DECISION,
        salestop_utc=_SALESTOP,
        quotes_1x2=tuple(q1x2),
        quotes_ah=tuple(qah),
        quotes_ou=tuple(qou),
        quotes_ht_ah=ht_ah,
        quotes_ht_ou=ht_ou,
    )


def test_pricing_kernel_invariants_and_future_sentinel() -> None:
    base = solve_pricing_kernel(_sample_bundle(include_future=False))
    with_future = solve_pricing_kernel(_sample_bundle(include_future=True))
    assert base is not None
    assert with_future is not None

    # 概率矩阵公理与边际闭合
    total_mass = sum(sum(row) for row in base.matrix.grid)
    assert math.isclose(total_mass, 1.0, abs_tol=1e-9)
    assert math.isclose(sum(base.matrix.had().values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(base.matrix.hhad(-1.0).values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(base.matrix.ttg().values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(base.matrix.crs().values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(base.matrix.hafu().values()), 1.0, abs_tol=1e-9)

    # 尖锐锚选中平博而非 Bet365 cid8
    assert base.anchor_tier == "pinnacle"
    assert base.anchor_1x2_tier == "pinnacle"
    assert base.anchor_ah_ou_tier == "pinnacle"
    assert base.market_dims == ("1x2", "ah", "ou")
    assert base.ht_source == "prior"
    assert base.alpha_ht == HALF_SPLIT

    # PIT 防穿越：追加 SaleStop 之后报价逐位不变
    assert with_future.filtered_future_quotes == 3
    assert with_future.s == base.s
    assert with_future.tau == base.tau
    assert with_future.rho == base.rho
    assert with_future.sigma_p == base.sigma_p
    assert with_future.matrix.grid == base.matrix.grid


def test_pricing_kernel_sharp_fallback_and_soft_rejection() -> None:
    crown = solve_pricing_kernel(
        _sample_bundle(ah_book="srct:ah:3", ou_book="srct:ou:3")
    )
    assert crown is not None
    assert crown.anchor_ah_ou_tier == "crown_fallback"

    sbobet = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="sbobet:1",
            decision_clock=_DECISION,
            quotes_ah=(BookLineQuote("srct:ah:31", -1.0, 1.92, 1.98, _PRE),),
            quotes_ou=(BookLineQuote("srct:ou:31", 2.50, 1.90, 1.98, _PRE),),
        )
    )
    assert sbobet is not None
    assert sbobet.anchor_ah_ou_tier == "sbobet_fallback"

    soft_only_bundle = MarketQuotesBundle(
        fixture_key="soft:1",
        decision_clock=_DECISION,
        quotes_1x2=(Book1X2Quote("srct:1x2:8", 1.90, 3.40, 4.10, _PRE),),
        quotes_ah=(BookLineQuote("srct:ah:8", -0.5, 1.90, 1.90, _PRE),),
    )
    assert solve_pricing_kernel(soft_only_bundle) is None
    soft_ok = solve_pricing_kernel(soft_only_bundle, allow_soft_fallback=True)
    assert soft_ok is not None
    assert soft_ok.anchor_tier == "soft_only"
    assert soft_ok.sigma_p > crown.sigma_p


def test_pricing_kernel_ht_inversion_and_bounded_residual() -> None:
    ht_res = solve_pricing_kernel(_sample_bundle(include_ht=True))
    assert ht_res is not None
    assert ht_res.ht_source == "market"
    assert 0.35 <= ht_res.alpha_ht <= 0.55
    assert "ht" in ht_res.market_dims

    # 事件冲击默认关闭；基本面残差硬帽 |Δs| <= 0.25, |Δτ| <= 0.30
    base = solve_pricing_kernel(_sample_bundle())
    assert base is not None
    gated_off = solve_pricing_kernel(
        _sample_bundle(),
        residual=FundamentalResidualInput(
            delta_s=0.0,
            delta_tau=0.0,
            event_delta_s=0.20,
            event_delta_tau=0.25,
            event_impact_enabled=False,
        ),
    )
    assert gated_off is not None
    assert gated_off.applied_delta_s == 0.0
    assert gated_off.applied_delta_tau == 0.0

    clamped = solve_pricing_kernel(
        _sample_bundle(),
        residual=FundamentalResidualInput(
            delta_s=0.90,
            delta_tau=-1.50,
            event_delta_s=0.30,
            event_impact_enabled=True,
        ),
    )
    assert clamped is not None
    assert clamped.applied_delta_s == MAX_DELTA_S
    assert clamped.applied_delta_tau == -MAX_DELTA_TAU

    # 边际闭合单矩阵与 Logit-Offset 有界工具
    shifted = apply_bounded_logit_offset(
        base.matrix.had(), {"h": 5.0, "d": -5.0, "a": 0.0}, max_abs_delta=0.20
    )
    assert math.isclose(sum(shifted.values()), 1.0, abs_tol=1e-9)
    assert shifted["h"] > base.matrix.had()["h"]


def test_pricing_kernel_skellam_hhad_and_coverage_over_85pct() -> None:
    res = solve_pricing_kernel(_sample_bundle())
    assert res is not None
    train_rows = [
        SkellamTrainRow(supremacy=s, jc_line=line, margin=m, ou_line=ou, total=t)
        for s, line, m, ou, t in [
            (0.5, -1.0, 1, 2.5, 3),
            (1.0, -1.0, 2, 2.75, 3),
            (1.5, -2.0, 2, 3.0, 4),
            (0.0, 1.0, 0, 2.25, 2),
            (-0.5, 1.0, -1, 2.5, 2),
            (1.2, -1.0, 1, 3.25, 4),
        ]
    ]
    art = fit_skellam_hhad(train_rows)
    assert art is not None
    comp = hhad_with_skellam(
        res, -1.0, skellam_artifact=art, supremacy=1.25, ou_line=2.75
    )
    assert math.isclose(sum(comp.matrix_probs.values()), 1.0, abs_tol=1e-9)
    assert math.isclose(sum(comp.skellam_probs.values()), 1.0, abs_tol=1e-9)
    assert comp.artifact_probs is not None
    assert math.isclose(sum(comp.artifact_probs.values()), 1.0, abs_tol=1e-9)

    # 覆盖率测试：10 场在售（含非五大联赛日职/美职/澳超），9 场有尖锐锚 = 90%
    bundles = [
        _sample_bundle(f"fx:{i}") if i < 9 else MarketQuotesBundle(f"fx:{i}", _DECISION)
        for i in range(10)
    ]
    cov = batch_pricing_coverage(bundles)
    assert cov["covered"] == 9
    assert cov["meets_target_85pct"] is True
    assert market_sigma(0.014, "crs") > market_sigma(0.014, "hhad")


def test_rule_r4_ev_lower_admission_and_adverse_selection() -> None:
    # R4 主实例：HHAD(-1) 主胜 p=44.8%, σ_p=1.4%, O=2.42, k=1.5 -> 准入
    p_cons, ev_pt, ev_lo = compute_ev_lower(0.448, 0.014, 2.42, k=1.5)
    assert math.isclose(p_cons, 0.427, abs_tol=1e-6)
    assert math.isclose(ev_lo, 0.03334, abs_tol=1e-5)
    assert ev_pt > ev_lo

    hhad_cand = SelectionCandidate(
        fixture_id="j1:001",
        market_code="hhad",
        selection_code="h",
        odds=2.42,
        p_point=0.448,
        sigma_p=0.014,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
        salestop_utc=_SALESTOP,
        sharp_quote_age_minutes=4.0,
        sharp_prob_drift=0.04,  # 尖锐盘升盘支持主胜
        goal_line=-1.0,
    )
    hhad_dec = evaluate_selection_admission(hhad_cand, k=1.5)
    assert hhad_dec.admitted is True
    assert hhad_dec.adverse_selection_flag is False

    # 同场 CRS 3:0 点估计 EV 更高 (+6.4%) 但尾部 σ_p=2.8% 收缩后 -33.5% -> 拒单
    crs_cand = SelectionCandidate(
        fixture_id="j1:001",
        market_code="crs",
        selection_code="3:0",
        odds=9.50,
        p_point=0.112,
        sigma_p=0.028,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
        salestop_utc=_SALESTOP,
    )
    crs_dec = evaluate_selection_admission(crs_cand, k=1.5)
    assert crs_dec.admitted is False
    assert crs_dec.ev_point > 0.06
    assert math.isclose(crs_dec.ev_lower, -0.335, abs_tol=1e-4)
    assert "ev_lower_non_positive" in crs_dec.reason_codes

    # R4 相邻边界：停售 + 尖锐逆向大跌未跟调（死水盘陷阱） + 前视时间
    trap = SelectionCandidate(
        fixture_id="j1:002",
        market_code="hhad",
        selection_code="h",
        odds=2.50,
        p_point=0.45,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_POST,
        salestop_utc=_SALESTOP,
        is_open=False,
        sharp_prob_drift=-0.06,
        jc_repriced=False,
    )
    trap_dec = evaluate_selection_admission(trap, k=1.5)
    assert trap_dec.admitted is False
    assert trap_dec.adverse_selection_flag is True
    assert "market_suspended" in trap_dec.reason_codes
    assert "lookahead_rejected" in trap_dec.reason_codes
    assert "adverse_selection_stale_trap" in trap_dec.reason_codes


def test_two_leg_parlay_tax_cliff_gate() -> None:
    leg_a = SelectionCandidate(
        fixture_id="f1",
        market_code="hhad",
        selection_code="h",
        odds=2.00,
        p_point=0.55,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
    )
    leg_b = SelectionCandidate(
        fixture_id="f2",
        market_code="had",
        selection_code="h",
        odds=2.00,
        p_point=0.55,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
    )
    # ¥2,500 -> 税前兑付恰好 ¥10,000 免税放行
    ok = evaluate_two_leg_parlay(leg_a, leg_b, stake=2500.0, k=1.5)
    assert ok.admitted is True
    assert ok.tax_cliff is not None
    assert ok.tax_cliff.zone == "tax_free"

    # ¥2,502 -> 落入 [¥10,000.01, ¥12,500.00] 死区被硬拦截
    blocked = evaluate_two_leg_parlay(leg_a, leg_b, stake=2502.0, k=1.5)
    assert blocked.admitted is False
    assert "tax_cliff_dead_zone" in blocked.reason_codes


def test_sealed_confirmation_suite_and_disjoint_folds(tmp_path: Path) -> None:
    # 探索/封存折切分与重叠拒绝
    recs = [
        DatedRecord("r1", date(2026, 11, 1)),
        DatedRecord("r2", date(2026, 12, 1)),
        DatedRecord("r3", date(2026, 12, 2)),
    ]
    exp, conf = split_explore_confirm(recs, confirm_start_date=date(2026, 12, 1))
    assert [r.record_id for r in exp] == ["r1"]
    assert [r.record_id for r in conf] == ["r2", "r3"]
    with pytest.raises(ValueError, match="重叠 ID"):
        split_explore_confirm(
            [
                DatedRecord("dup", date(2026, 11, 1)),
                DatedRecord("dup", date(2026, 12, 1)),
            ],
            confirm_start_date=date(2026, 12, 1),
        )

    def _row(
        tid: str,
        day: date,
        *,
        market: str = "hhad",
        odds: float = 2.40,
        p: float = 0.48,
        sigma: float = 0.012,
        stake: float = 100.0,
        won: bool = True,
        obs: datetime = _PRE,
    ) -> HistoricalTicketRow:
        leg = SelectionCandidate(
            fixture_id=tid,
            market_code=market,
            selection_code="h",
            odds=odds,
            p_point=p,
            sigma_p=sigma,
            decision_clock=_DECISION,
            quote_observed_at=obs,
            salestop_utc=_SALESTOP,
        )
        return HistoricalTicketRow(
            ticket_id=tid,
            business_date=day,
            tax_group=day.isoformat(),
            correlation_group=tid,
            leg_a=leg,
            stake=stake,
            won=won,
            closing_odds_joint=2.30,
        )

    explore_rows = [_row("e1", date(2026, 11, 20))]
    confirm_rows = [
        _row("c1", date(2026, 12, 20), won=True),
        _row("c2", date(2026, 12, 21), won=False),
        _row("c3", date(2026, 12, 22), won=True),
        _row("c4", date(2026, 12, 23), won=True),
        _row("c5", date(2026, 12, 24), won=False),
        # 未来哨兵：必须被 PIT 过滤，不得进入账本
        _row("c_future", date(2026, 12, 25), won=True, obs=_POST),
        # 高方差尾部 CRS 噪声：point EV > 0 但 EV_lower < 0 被拒
        _row(
            "c_crs",
            date(2026, 12, 25),
            market="crs",
            odds=9.50,
            p=0.112,
            sigma=0.028,
            won=False,
        ),
    ]

    # 违反时间隔离应报错
    with pytest.raises(ValueError, match="违反严格时间隔离"):
        confirm_hhad_cross_line_and_2leg(
            [_row("c1", date(2026, 11, 20))],
            explore_rows=explore_rows,
        )

    # 传统足彩：无滚存/无派奖 -> dormant；高滚存+派奖 -> active
    periods = [
        HistoricalPoolPeriod(
            period_id="26100",
            business_date=date(2026, 12, 10),
            game="ttt14",
            rollover_yuan=0.0,
            bonus_yuan=0.0,
            total_pool_sales_yuan=10_000_000.0,
            true_probs=(0.15, 0.05),
            public_shares=(0.20, 0.04),
            winning_combo_index=0,
        ),
        HistoricalPoolPeriod(
            period_id="26101",
            business_date=date(2026, 12, 17),
            game="ttt14",
            rollover_yuan=18_000_000.0,
            bonus_yuan=6_000_000.0,
            total_pool_sales_yuan=20_000_000.0,
            true_probs=(0.002, 0.0005),
            public_shares=(0.00005, 0.00005),
            overdispersion_kappa=15.0,
            stake_per_combo=2.0,
            budget_yuan=20.0,
            winning_combo_index=0,
        ),
    ]

    suite = run_sealed_confirmation_suite(
        hhad_confirm=confirm_rows,
        kelly_confirm=confirm_rows,
        pool_periods=periods,
        hhad_explore=explore_rows,
        kelly_explore=explore_rows,
        threshold=PreRegisteredThreshold(min_tickets=1, min_after_tax_roi=0.0),
        output_dir=tmp_path,
    )
    r_hhad, r_kelly, r_pool = suite["reports"]
    assert r_hhad["filtered_future"] == 1
    assert r_hhad["dead_zone_entries"] == 0
    assert r_hhad["verdict"] == "insufficient_power"
    assert r_kelly["point_ev_tail_admitted"] == 1
    assert r_kelly["ev_lower_tail_admitted"] == 0
    assert r_kelly["dead_zone_entries"] == 0
    assert r_kelly["verdict"] == "insufficient_power"
    assert r_pool["dormant_periods"] == 1
    assert r_pool["active_periods"] == 1
    assert r_pool["verdict"] == "insufficient_power"
    assert suite["promoted_arms"] == []
    assert r_pool["prize_gross_yuan"] > 10_000.0
    assert r_pool["tax_yuan"] == round(r_pool["prize_gross_yuan"] * 0.20, 2)
    assert (tmp_path / "pricing-confirmation-v1.json").exists()
    assert (tmp_path / "pricing-confirmation-v1.md").exists()

    # 独立校验 Pool 全休眠分支
    dormant_only = confirm_pool_rollover_conditional_wakeup([periods[0]])
    assert dormant_only["active_periods"] == 0
    assert dormant_only["stake_yuan"] == 0.0
    assert dormant_only["verdict"] == "insufficient_evidence"

    # 独立校验 Kelly 报告无异常
    kelly_res = confirm_ev_lower_tax_free_kelly(confirm_rows)
    assert kelly_res["dead_zone_entries"] == 0
    assert ScoreMatrix.from_lambdas(1.5, 1.1).had()["h"] > 0.0


def test_review_regressions_dedup_soft_isolation_and_clamping() -> None:
    # Blocker #3: 同书商多拍快照仅取截止前最新一拍（无陈旧均值与伪离散度）
    base_b = _sample_bundle()
    base = solve_pricing_kernel(base_b)
    dup_b = MarketQuotesBundle(
        fixture_key="dup:1",
        decision_clock=_DECISION,
        salestop_utc=_SALESTOP,
        quotes_1x2=(
            Book1X2Quote("srct:1x2:177", 2.10, 3.40, 3.50, _PRE - timedelta(hours=2)),
            *base_b.quotes_1x2,
        ),
        quotes_ah=(
            BookLineQuote("srct:ah:47", -1.0, 2.30, 1.65, _PRE - timedelta(hours=2)),
            *base_b.quotes_ah,
        ),
        quotes_ou=base_b.quotes_ou,
    )
    dup_res = solve_pricing_kernel(dup_b)
    assert base is not None
    assert dup_res is not None
    assert dup_res.s == base.s
    assert dup_res.sigma_p == base.sigma_p
    assert dup_res.max_quote_age_minutes == base.max_quote_age_minutes

    # Warning #1: allow_soft_fallback=True 时若存在尖锐锚，绝不混入软书商 cid8
    sharp_res = solve_pricing_kernel(base_b, allow_soft_fallback=False)
    soft_mix = solve_pricing_kernel(base_b, allow_soft_fallback=True)
    assert sharp_res is not None
    assert soft_mix is not None
    assert soft_mix.s == sharp_res.s
    assert soft_mix.tau == sharp_res.tau
    assert soft_mix.anchor_tier == "pinnacle"

    # Warning #5: 低 tau 截断后 s == lam_home - lam_away, tau == lam_home + lam_away
    low_res = solve_pricing_kernel(
        MarketQuotesBundle(
            fixture_key="low:1",
            decision_clock=_DECISION,
            quotes_ah=(BookLineQuote("srct:ah:47", -0.5, 1.90, 1.95, _PRE),),
            quotes_ou=(BookLineQuote("srct:ou:47", 0.75, 1.95, 1.90, _PRE),),
        ),
        residual=FundamentalResidualInput(delta_s=0.25, delta_tau=-0.30),
    )
    assert low_res is not None
    assert math.isclose(low_res.s, low_res.lam_home - low_res.lam_away, abs_tol=1e-5)
    assert math.isclose(low_res.tau, low_res.lam_home + low_res.lam_away, abs_tol=1e-5)
    assert math.isclose(sum(low_res.hafu().values()), 1.0, abs_tol=1e-9)


def test_review_regressions_gate_and_grouped_dead_zone() -> None:
    # Warning #8: NaN/负 age 与 drift 拦截；负数 stake 报错；跨腿 salestop 拦截
    bad = SelectionCandidate(
        fixture_id="g1",
        market_code="hhad",
        selection_code="h",
        odds=2.40,
        p_point=0.48,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
        sharp_quote_age_minutes=float("nan"),
        sharp_prob_drift=float("nan"),
    )
    bad_dec = evaluate_selection_admission(bad)
    assert bad_dec.admitted is False
    assert "quote_age_invalid" in bad_dec.reason_codes
    assert "drift_invalid" in bad_dec.reason_codes

    leg_a = SelectionCandidate(
        fixture_id="p1",
        market_code="hhad",
        selection_code="h",
        odds=2.00,
        p_point=0.58,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
        salestop_utc=_DECISION - timedelta(minutes=10),
    )
    leg_b = SelectionCandidate(
        fixture_id="p2",
        market_code="had",
        selection_code="h",
        odds=2.00,
        p_point=0.58,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
        salestop_utc=_SALESTOP,
    )
    with pytest.raises(ValueError, match="非负有限数"):
        evaluate_two_leg_parlay(leg_a, leg_b, stake=-10.0)
    cross_stop = evaluate_two_leg_parlay(leg_a, leg_b, stake=100.0)
    assert cross_stop.admitted is False
    assert "leg_b:lookahead_rejected" in cross_stop.reason_codes

    # Warning #4: above_cliff 未显式授权必须拦截
    ok_a = SelectionCandidate(
        fixture_id="a1",
        market_code="hhad",
        selection_code="h",
        odds=2.00,
        p_point=0.65,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
    )
    ok_b = SelectionCandidate(
        fixture_id="b1",
        market_code="had",
        selection_code="h",
        odds=2.00,
        p_point=0.65,
        sigma_p=0.01,
        decision_clock=_DECISION,
        quote_observed_at=_PRE,
    )
    above_blocked = evaluate_two_leg_parlay(ok_a, ok_b, stake=4000.0)
    assert above_blocked.admitted is False
    assert "tax_cliff_above_cliff_unconfirmed" in above_blocked.reason_codes
    above_ok = evaluate_two_leg_parlay(
        ok_a, ok_b, stake=4000.0, allow_cross_cliff_override=True
    )
    assert above_ok.admitted is True

    # Blocker #4: 同相关性组拆分票合并阻断死区 + stake=0 拒单 + 重复 ticket_id 报错
    def _t(tid: str, stake: float, corr: str = "same_match") -> HistoricalTicketRow:
        return HistoricalTicketRow(
            ticket_id=tid,
            business_date=date(2026, 12, 26),
            tax_group="2026-12-26",
            correlation_group=corr,
            leg_a=SelectionCandidate(
                fixture_id="m1",
                market_code="hhad",
                selection_code="h",
                odds=4.00,
                p_point=0.35,
                sigma_p=0.01,
                decision_clock=_DECISION,
                quote_observed_at=_PRE,
            ),
            stake=stake,
            won=True,
        )

    split_rep = confirm_hhad_cross_line_and_2leg(
        [_t("s1", 1500.0), _t("s2", 1500.0), _t("s0", 0.0, corr="zero")]
    )
    assert split_rep["admitted_tickets"] == 1
    assert split_rep["dead_zone_entries"] == 0
    assert split_rep["rejected_counts"]["tax_cliff_dead_zone"] == 1
    assert split_rep["rejected_counts"]["invalid_stake"] == 1
    with pytest.raises(ValueError, match="重复 ticket_id"):
        confirm_hhad_cross_line_and_2leg([_t("dup", 100.0), _t("dup", 100.0)])


def test_review_regressions_pool_self_dilution_and_zero_shares() -> None:
    # Blocker #1 & #2: 零份额独中、子集不膨胀、my_units=5 精确份额、预算为 0 不买
    solo = HistoricalPoolPeriod(
        period_id="solo",
        business_date=date(2026, 12, 20),
        game="ttt14",
        rollover_yuan=18_000_000.0,
        bonus_yuan=6_000_000.0,
        total_pool_sales_yuan=20_000_000.0,
        true_probs=(0.01,),
        public_shares=(0.0,),
        stake_per_combo=2.0,
        budget_yuan=20.0,
        winning_combo_index=0,
    )
    solo_rep = confirm_pool_rollover_conditional_wakeup([solo])
    assert solo_rep["prize_gross_yuan"] == 11_000_000.0
    assert solo_rep["tax_yuan"] == round(11_000_000.0 * 0.20, 2)

    multi = HistoricalPoolPeriod(
        period_id="multi",
        business_date=date(2026, 12, 21),
        game="ttt14",
        rollover_yuan=18_000_000.0,
        bonus_yuan=6_000_000.0,
        total_pool_sales_yuan=20.0,  # N=10 张公众票
        true_probs=(0.5,),
        public_shares=(1.0,),  # N*q = 10
        stake_per_combo=10.0,  # my_units = 5 -> 应分 5/(10+5) = 1/3
        budget_yuan=20.0,
        rollover_wakeup_threshold=0.0,
        winning_combo_index=0,
    )
    multi_rep = confirm_pool_rollover_conditional_wakeup([multi])
    expected_pool = 20.0 * 0.65 + 18_000_000.0 + 6_000_000.0
    assert math.isclose(
        multi_rep["prize_gross_yuan"], expected_pool * (5.0 / 15.0), abs_tol=0.02
    )

    zero_budget = HistoricalPoolPeriod(
        period_id="zb",
        business_date=date(2026, 12, 22),
        game="ttt14",
        rollover_yuan=18_000_000.0,
        bonus_yuan=6_000_000.0,
        total_pool_sales_yuan=20_000_000.0,
        true_probs=(0.01,),
        public_shares=(0.0,),
        stake_per_combo=2.0,
        budget_yuan=0.0,
    )
    zb_rep = confirm_pool_rollover_conditional_wakeup([zero_budget])
    assert zb_rep["stake_yuan"] == 0.0
    assert zb_rep["periods"][0]["selected_combos"] == []

    # 不等子集份额不得被子集均值膨胀
    subset = HistoricalPoolPeriod(
        period_id="sub",
        business_date=date(2026, 12, 23),
        game="ttt14",
        rollover_yuan=18_000_000.0,
        bonus_yuan=6_000_000.0,
        total_pool_sales_yuan=20_000_000.0,
        true_probs=(0.002, 0.0005),
        public_shares=(0.00001, 0.05),
        overdispersion_kappa=15.0,
        stake_per_combo=2.0,
        budget_yuan=2.0,
        winning_combo_index=0,
    )
    sub_rep = confirm_pool_rollover_conditional_wakeup([subset])
    expected_sub_gross = 37_000_000.0 / (10_000_000.0 * 0.00001 + 1.0)
    assert math.isclose(sub_rep["prize_gross_yuan"], expected_sub_gross, abs_tol=0.02)

    # Naive datetime 必须显式报错
    naive_row = HistoricalTicketRow(
        ticket_id="naive",
        business_date=date(2026, 12, 26),
        tax_group="2026-12-26",
        correlation_group="naive",
        leg_a=SelectionCandidate(
            fixture_id="n1",
            market_code="hhad",
            selection_code="h",
            odds=2.40,
            p_point=0.48,
            sigma_p=0.01,
            decision_clock=datetime(2026, 12, 26, 21, 55),
            quote_observed_at=datetime(2026, 12, 26, 22, 10),
        ),
        stake=100.0,
        won=False,
    )
    with pytest.raises(ValueError, match="naive datetime"):
        confirm_hhad_cross_line_and_2leg([naive_row])


def test_non_book_quotes_never_reach_soft_fallback() -> None:
    bundle = MarketQuotesBundle(
        fixture_key="isolated",
        decision_clock=_DECISION,
        quotes_1x2=(Book1X2Quote("polymarket:90m", 1.9, 3.4, 4.1, _PRE),),
        quotes_ah=(BookLineQuote("PropLine", -0.5, 1.9, 1.9, _PRE),),
    )
    assert solve_pricing_kernel(bundle, allow_soft_fallback=True) is None
