"""只读计税视图（measure-08：净到账口径）的行为断言。"""

from __future__ import annotations

from datetime import date

from goalx_backend.betting import tax


def test_tax_free_below_threshold() -> None:
    """≤1 万免征：净到账=全额。"""
    assert tax.tax_on_prize(0.0) == (0.0, 0.0)
    assert tax.tax_on_prize(9_999.0) == (0.0, 9_999.0)
    assert tax.tax_on_prize(10_000.0) == (0.0, 10_000.0)  # 不超过=免


def test_tax_above_threshold_full_amount() -> None:
    """超限全额 20%（非超额部分计税）：1.2 万 → 税 2400、净 9600。"""
    assert tax.tax_on_prize(10_001.0) == (2000.2, 8000.8)
    assert tax.tax_on_prize(12_000.0) == (2400.0, 9600.0)


def test_frozen_tax_face_groups_by_business_date(db) -> None:
    """冻结面计税组：同业务日 would_bet 命中注归集（毛奖含本金）。"""
    from goalx_backend.betting import frozen as fz
    from goalx_backend.betting.funnel import record_funnel_day
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.models import (
        MatchCodeInput,
        SaleStatusInput,
        SnapshotInput,
        Tier,
    )

    def seed(n: int) -> int:
        competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
        home = fx_store.upsert_team(db, f"t{n}")
        away = fx_store.upsert_team(db, f"u{n}")
        fid = fx_store.upsert_fixture(
            db, competition, "2026-10-17T18:00:00+00:00", home, away
        )
        fx_store.upsert_match_code(
            db,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date="2026-10-16",
                code=f"周六{n:03d}",
            ),
        )
        for sel, o in {"h": 3.0, "d": 3.3, "a": 3.5}.items():
            fx_store.insert_odds_snapshot(
                db,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=sel,
                    source="sporttery",
                    odds=o,
                    captured_at="2026-10-16T14:00:00+00:00",
                    observed_at="2026-10-16T14:03:00+00:00",
                    source_updated_at="2026-10-16T14:00:00+00:00",
                ),
            )
        for sel, o in {"h": 2.0, "d": 3.4, "a": 4.0}.items():
            fx_store.insert_odds_snapshot(
                db,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=sel,
                    source="odds_api:pinnacle",
                    odds=o,
                    captured_at="2026-10-16T14:00:00+00:00",
                    observed_at="2026-10-16T14:00:00+00:00",
                    source_updated_at="2026-10-16T14:00:00+00:00",
                ),
            )
        fx_store.append_sale_status(
            db,
            SaleStatusInput(
                fixture_id=fid,
                market_code="had",
                sale_state="on_sale",
                single_eligible=True,
                observed_at="2026-10-16T14:03:00+00:00",
            ),
        )
        db.commit()
        return fid

    for n in range(3):
        seed(n)
    record_funnel_day(db, as_of="2026-10-16T14:04:00+00:00", business_date="2026-10-16")
    fz.record_frozen_decisions(db, business_date="2026-10-16")
    # 三张 would_bet 卡（各 odds 3.0）全命中：毛奖 9 元（免征线内）
    face = tax.frozen_tax_face(db, "2026-10-16")
    assert face["would_bet_cards"] == 3
    assert face["settled_cards"] == 0  # 未结算注不进奖金面
    # 人工结算三张全 won：毛奖=3×3.0=9 → 免征、净利=9−3=6
    db.execute(
        "UPDATE frozen_decisions SET settled_outcome = 'won', settled_profit = 2.0"
        " WHERE decision = 'would_bet'"
    )
    db.commit()
    face2 = tax.frozen_tax_face(db, "2026-10-16")
    assert face2["prize_gross"] == 9.0
    assert face2["tax"] == 0.0
    assert face2["net_after_tax"] == 9.0
    assert face2["net_profit_flat"] == 6.0
    assert "假设测算" in face2["note"]
    # 汇总面带 tax_face（日终报告并列税前/税后）
    summary = fz.frozen_summary(db, "2026-10-16")
    assert summary["tax_face"]["prize_gross"] == 9.0


# ---- 规则版本化（期次适用规则 + 反事实旗标）----


def test_tax_rule_version_and_effective_date() -> None:
    """现行规则带版本串与生效日；生效日当天起适用、不带反事实旗标。"""
    rule = tax.tax_rule_for(date(2024, 9, 1))
    assert rule is tax.CURRENT_TAX_RULE
    assert rule.version == "jc-incidental-v1"
    assert rule.effective_from == date(2024, 9, 1)
    assert rule.threshold == tax.TAX_FREE_THRESHOLD == 10_000.0
    assert rule.rate == tax.INCIDENTAL_TAX_RATE == 0.20
    assert rule.counterfactual is False
    assert tax.tax_rule_for(date(2026, 11, 1)).counterfactual is False


def test_tax_rule_before_effective_date_is_counterfactual() -> None:
    """早于生效日的期次：同一规则（同版本/免征线/税率）但 counterfactual=True。"""
    old = tax.tax_rule_for(date(2024, 8, 31))
    assert old.counterfactual is True
    assert old.version == tax.CURRENT_TAX_RULE.version
    assert old.effective_from == tax.CURRENT_TAX_RULE.effective_from
    assert old.threshold == tax.CURRENT_TAX_RULE.threshold
    assert old.rate == tax.CURRENT_TAX_RULE.rate
    assert tax.CURRENT_TAX_RULE.counterfactual is False  # 原规则对象不被改写


def test_tax_under_rule_keeps_default_entry_intact() -> None:
    """带规则参数的入口按规则计税；tax_on_prize 签名与现行口径不变。"""
    rule = tax.tax_rule_for(date(2025, 1, 1))
    assert tax.tax_under_rule(10_000.0, rule) == (0.0, 10_000.0)
    assert tax.tax_under_rule(12_000.0, rule) == (2400.0, 9600.0)
    assert tax.tax_on_prize(12_000.0) == (2400.0, 9600.0)
    custom = tax.TaxRule(
        version="test-v9",
        effective_from=date(2020, 1, 1),
        threshold=5_000.0,
        rate=0.10,
    )
    assert tax.tax_under_rule(6_000.0, custom) == (600.0, 5_400.0)


def test_after_tax_totals_groups_by_game_and_period() -> None:
    """跨票计税组：同期同游戏的奖金合并计税；退款不进成本、未结只计数。"""
    day1, day2 = date(2026, 10, 17), date(2026, 10, 18)
    totals = tax.after_tax_totals(
        [
            tax.TaxedBet("jc", "2026-10-17", "won", 2.0, 6000.0, day1),
            tax.TaxedBet(
                "jc", "2026-10-17", "won", 2.0, 6000.0, day1
            ),  # 同组合并 1.2 万
            tax.TaxedBet("jc", "2026-10-18", "won", 2.0, 6000.0, day2),  # 另一组，免
            tax.TaxedBet("jc", "2026-10-18", "lost", 2.0, 0.0, day2),
            tax.TaxedBet("jc", "2026-10-18", "void", 2.0, 0.0, day2),
            tax.TaxedBet("jc", "2026-10-19", "open", 2.0, 0.0, None),
        ]
    )
    assert totals.bets_n == 6
    assert totals.settled_n == 5
    assert totals.open_n == 1
    assert (totals.won_n, totals.lost_n, totals.void_n) == (3, 1, 1)
    assert totals.prize_gross == 18000.0
    assert totals.tax == 2400.0  # 仅第一组越线
    assert totals.stake == 8.0  # 3 won + 1 lost；void 的本金是退款
    assert totals.refund == 2.0
    assert totals.net_after_tax == 15592.0  # 18000 − 2400 − 8
    assert totals.groups_n == 2
    assert totals.counterfactual_groups_n == 0


def test_after_tax_totals_counterfactual_undated_and_fees() -> None:
    """旧期次组标反事实；无日期的组按现行规则计并计数；手续费整批直减。"""
    totals = tax.after_tax_totals(
        [
            tax.TaxedBet("jc", "2023-05-01", "won", 2.0, 12000.0, date(2023, 5, 1)),
            tax.TaxedBet("pool:ttt14", "23112", "won", 2.0, 500.0, None),
            tax.TaxedBet("jc", None, "won", 2.0, 500.0, None),  # 无期次自成一组
        ],
        fees=1.5,
    )
    assert totals.tax == 2400.0
    assert totals.groups_n == 3
    assert totals.counterfactual_groups_n == 1
    assert totals.undated_groups_n == 2
    assert totals.rule_version == "jc-incidental-v1"
    assert totals.net_after_tax == 10592.5  # 13000 − 2400 − 6 − 1.5


def test_after_tax_totals_empty_is_zero_with_rule_version() -> None:
    """空输入给全零账，规则版本仍如实给出。"""
    totals = tax.after_tax_totals([])
    assert totals.bets_n == 0
    assert totals.settled_n == 0
    assert totals.stake == 0.0
    assert totals.prize_gross == 0.0
    assert totals.tax == 0.0
    assert totals.net_after_tax == 0.0
    assert totals.groups_n == 0
    assert totals.rule_version == "jc-incidental-v1"


def test_merge_totals_sums_disjoint_periods() -> None:
    """逐期次分批算出的账相加=整批一次算的账（计税组按期次划分，组内不跨批）。"""

    def bet(period: date, status: str, prize: float) -> tax.TaxedBet:
        return tax.TaxedBet(
            game=tax.JC_GAME,
            period=period.isoformat(),
            status=status,
            stake=100.0,
            prize=prize,
            period_date=period,
        )

    first = [
        bet(date(2026, 10, 17), "won", 7000.0),
        bet(date(2026, 10, 17), "lost", 0.0),
    ]
    second = [
        bet(date(2026, 10, 18), "won", 6000.0),
        bet(date(2026, 10, 18), "void", 0.0),
    ]
    whole = tax.after_tax_totals([*first, *second])
    # 两个计税组；已结算非退款票的本金=两赢一输共 300（void 不进成本）
    assert (whole.groups_n, whole.stake, whole.prize_gross) == (2, 300.0, 13000.0)
    merged = tax.merge_totals(
        [
            tax.after_tax_totals(first),
            tax.after_tax_totals([]),
            tax.after_tax_totals(second),
        ]
    )
    assert merged == whole
    # 空输入=全零账（规则版本照给）
    assert tax.merge_totals([]) == tax.after_tax_totals([])
