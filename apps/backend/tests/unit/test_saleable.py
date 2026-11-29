"""整票同锚准入与结算（betting/saleable）：规格点名的情形逐例断言。"""

from __future__ import annotations

from datetime import date

import pytest

from goalx_backend.betting import saleable, tax
from goalx_backend.data import jc_menu
from goalx_backend.data.jc_menu import GRID_SELECTIONS
from goalx_backend.settlement import LegSpec, ResultFacts

ANCHOR = 1_769_000_000_000
SEC = 1000.0
MIN = 60_000


def _market(
    code: str,
    *,
    published_ms: int | None = ANCHOR - 10_000,
    state: str | None = "on_sale",
    single: bool | None = None,
    parlay: bool | None = None,
    line: float | None = 1.0,
    prices: dict[str, float] | None = None,
    visible: bool = True,
) -> jc_menu.MarketMenu:
    return jc_menu.MarketMenu(
        market_code=code,
        prices=dict(prices)
        if prices is not None
        else dict.fromkeys(GRID_SELECTIONS[code], 2.0),
        goal_line=line if code == "hhad" else None,
        sale_state=state,
        single_eligible=single,
        parlay_eligible=parlay,
        last_seen_at=ANCHOR - 5_000,
        published_at=published_ms,
        confirmations=2,
        confirmed_from=ANCHOR - 300_000,
        content_hashes=("ab" * 32, "cd" * 32),
        gone_seen_at=None,
        stopped_seen_at=None,
        locally_visible=visible,
    )


def _menu(
    fixture_id: int,
    *markets: jc_menu.MarketMenu,
    anchor_ms: int = ANCHOR,
    source: str = "forward",
) -> jc_menu.AnchorMenu:
    return jc_menu.AnchorMenu(
        source=source,
        anchor_ms=anchor_ms,
        match_id=str(fixture_id),
        fixture_id=fixture_id,
        kickoff_ms=None,
        business_date=None,
        markets={market.market_code: market for market in markets},
    )


def _fresh_had(
    fixture_id: int, anchor_ms: int = ANCHOR, **kwargs: object
) -> jc_menu.AnchorMenu:
    return _menu(fixture_id, _market("had", **kwargs), anchor_ms=anchor_ms)


def _parlay(a: int = 1, b: int = 2) -> tuple[saleable.LegRequest, ...]:
    """一张 2 串 1：a 场主胜 × b 场客胜。"""
    return (saleable.LegRequest(a, "had", "h"), saleable.LegRequest(b, "had", "a"))


def _known_codes() -> set[str]:
    return set(saleable.KNOWN_UNSALEABLE_PROBLEMS)


# ---- 逐腿资格 ----


def test_withdrawn_leg_is_known_unsaleable() -> None:
    """撤售：锚时挂单 not_on_sale → 整票已知不可售（停售同理）。"""
    for state, code in (
        ("not_on_sale", saleable.SALE_NOT_ON_SALE),
        ("stopped", saleable.SALE_STOPPED),
    ):
        menus = {1: _fresh_had(1, state=state, single=True)}
        verdict = saleable.admit_ticket(
            ANCHOR, [saleable.LegRequest(1, "had", "h")], menus
        )
        assert verdict.eligibility == "known_unsaleable"
        assert verdict.problems == (code,)
        assert verdict.legs[0].admitted is False
        assert verdict.legs[0].quote is not None  # 有价，只是不可售


def test_wrong_goal_line_is_known_unsaleable() -> None:
    """错线：腿要求 −1、锚时盘线 +1 → goal_line_mismatch；不带线则按菜单线。"""
    menu = _menu(7, _market("hhad", line=1.0))
    wrong = saleable.LegRequest(7, "hhad", "h", goal_line=-1.0)
    assert saleable.leg_problem(menu, wrong, ANCHOR, saleable.DEFAULT_POLICY) == (
        saleable.GOAL_LINE_MISMATCH,
    )
    right = saleable.LegRequest(7, "hhad", "h", goal_line=1.0)
    assert saleable.leg_problem(menu, right, ANCHOR, saleable.DEFAULT_POLICY) == ()
    either = saleable.LegRequest(7, "hhad", "h")
    verdict = saleable.leg_verdict(menu, either, ANCHOR, saleable.DEFAULT_POLICY)
    assert verdict.admitted
    assert verdict.quote is not None
    assert verdict.quote.goal_line == 1.0


def test_leg_problem_codes_for_missing_evidence() -> None:
    """缺菜单/缺玩法/缺选项/网格不完整/状态未知/缺源时钟各自具名。"""
    leg = saleable.LegRequest(1, "had", "h")
    policy = saleable.DEFAULT_POLICY
    assert saleable.leg_problem(None, leg, ANCHOR, policy) == (saleable.MENU_MISSING,)
    assert saleable.leg_problem(_menu(1), leg, ANCHOR, policy) == (
        saleable.MARKET_MISSING,
    )
    partial = _fresh_had(1, prices={"h": 2.0, "d": 3.0})
    assert saleable.leg_problem(partial, leg, ANCHOR, policy) == (
        saleable.GRID_INCOMPLETE,
    )
    absent = saleable.LegRequest(1, "had", "a")
    assert saleable.leg_problem(partial, absent, ANCHOR, policy) == (
        saleable.SELECTION_MISSING,
        saleable.GRID_INCOMPLETE,
    )
    assert saleable.leg_problem(_fresh_had(1, state=None), leg, ANCHOR, policy) == (
        saleable.SALE_STATUS_UNKNOWN,
    )
    assert saleable.leg_problem(_fresh_had(1, state="weird"), leg, ANCHOR, policy) == (
        saleable.SALE_STATUS_UNKNOWN_VALUE,
    )
    no_clock = _fresh_had(1, published_ms=None)
    assert saleable.leg_problem(no_clock, leg, ANCHOR, policy) == (
        saleable.SOURCE_TIME_UNKNOWN,
    )


@pytest.mark.parametrize(
    ("age_ms", "policy", "within_15m"),
    [
        (300_000, saleable.DEFAULT_POLICY, True),  # 恰在阈值上：不算超
        (300_001, saleable.DEFAULT_POLICY, True),  # 超缺省阈值，但在 15 分钟窗内
        (600_000, saleable.FIFTEEN_MIN_POLICY, True),  # 缺省拒、对照政策过
        (900_000, saleable.FIFTEEN_MIN_POLICY, True),
        (900_001, saleable.FIFTEEN_MIN_POLICY, False),
    ],
)
def test_late_leg_price_age(
    age_ms: int, policy: saleable.SalePolicy, within_15m: bool
) -> None:
    """一腿晚到（价龄按源时钟）：超政策阈值=已知不可售；另附 15 分钟窗旗标。"""
    menus = {
        1: _fresh_had(1, published_ms=ANCHOR - age_ms),
        2: _fresh_had(2, published_ms=ANCHOR - 10_000),
    }
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus, policy)
    fresh = verdict.legs[1]
    assert fresh.problems == ()
    late = verdict.legs[0]
    expected = (
        (saleable.STALE_SOURCE,)
        if age_ms * 1.0 > policy.max_source_age_seconds * SEC
        else ()
    )
    assert late.problems == expected
    assert late.within_contrast_window is within_15m
    assert fresh.within_contrast_window is True
    if expected:
        assert verdict.eligibility == "known_unsaleable"
    else:
        assert verdict.policy_version == policy.version


def test_same_fixture_two_legs_is_known_unsaleable() -> None:
    """不允许串关：同场两腿 → 已知不可售（即便过关许可齐备）。"""
    menus = {1: _fresh_had(1, parlay=True)}
    legs = [
        saleable.LegRequest(1, "had", "h"),
        saleable.LegRequest(1, "had", "a"),
    ]
    verdict = saleable.admit_ticket(ANCHOR, legs, menus)
    assert verdict.eligibility == "known_unsaleable"
    assert verdict.problems == (saleable.SAME_FIXTURE_LEGS,)
    assert [leg.admitted for leg in verdict.legs] == [True, True]


def test_missing_parlay_permission_is_unknown() -> None:
    """未知资格：两腿有价、状态在售，但缺过关许可 → 整票 unknown。"""
    menus = {1: _fresh_had(1), 2: _fresh_had(2)}
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus)
    assert verdict.eligibility == "unknown"
    assert verdict.problems == (saleable.PARLAY_PERMISSION_UNKNOWN,)
    assert all(leg.admitted for leg in verdict.legs)  # 腿级各自无问题
    assert all(leg.quote is not None for leg in verdict.legs)
    assert [
        (e.source, e.confirmations, len(e.content_hashes)) for e in verdict.evidence
    ] == [
        ("forward", 2, 2),
        ("forward", 2, 2),
    ]


@pytest.mark.parametrize(
    "policy", [saleable.DEFAULT_POLICY, saleable.FIFTEEN_MIN_POLICY]
)
@pytest.mark.parametrize("age_ms", [1_000, 600_000])
def test_multi_leg_ticket_never_saleable_without_parlay_permission(
    policy: saleable.SalePolicy, age_ms: int
) -> None:
    """多腿票无过关许可永不 saleable（两套政策、新价/旧价都一样）。"""
    menus = {
        1: _fresh_had(1, published_ms=ANCHOR - age_ms),
        2: _fresh_had(2, published_ms=ANCHOR - age_ms, single=True),
    }
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus, policy)
    assert verdict.eligibility != "saleable"
    assert saleable.PARLAY_PERMISSION_UNKNOWN in verdict.problems


def test_parlay_evidence_decides_two_leg_ticket() -> None:
    """过关许可有证据时：两腿都许可 → saleable；任一腿明确不许 → 已知不可售。"""
    ok = {1: _fresh_had(1, parlay=True), 2: _fresh_had(2, parlay=True)}
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), ok)
    assert verdict.eligibility == "saleable"
    assert verdict.problems == ()
    assert verdict.anchor_ms == ANCHOR
    assert verdict.policy_version == saleable.DEFAULT_POLICY.version
    denied = {1: _fresh_had(1, parlay=True), 2: _fresh_had(2, parlay=False)}
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), denied)
    assert verdict.eligibility == "known_unsaleable"
    assert verdict.problems == (saleable.PARLAY_NOT_ALLOWED,)


def test_single_bet_needs_no_parlay_permission() -> None:
    """单关票不看过关许可：单关旗 True → saleable；未知/否 → unknown/已知不可售。"""
    leg = saleable.LegRequest(1, "had", "h")
    sold = saleable.admit_ticket(ANCHOR, [leg], {1: _fresh_had(1, single=True)})
    assert sold.eligibility == "saleable"
    assert sold.problems == ()
    unknown = saleable.admit_ticket(ANCHOR, [leg], {1: _fresh_had(1, single=None)})
    assert unknown.eligibility == "unknown"
    assert unknown.problems == (saleable.SINGLE_UNKNOWN,)
    barred = saleable.admit_ticket(ANCHOR, [leg], {1: _fresh_had(1, single=False)})
    assert barred.eligibility == "known_unsaleable"
    assert barred.problems == (saleable.SINGLE_INELIGIBLE,)


def test_parlay_legs_ignore_single_flag() -> None:
    """串关腿不看单关资格（单关旗未知也照判）。"""
    menus = {1: _fresh_had(1, parlay=True), 2: _fresh_had(2, parlay=True, single=None)}
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus)
    assert verdict.eligibility == "saleable"


def test_menus_from_different_anchor_are_unknown() -> None:
    """各腿菜单来自不同锚（或不是本锚）→ unknown 且原因具名。"""
    menus = {
        1: _fresh_had(1, parlay=True),
        2: _fresh_had(2, parlay=True, anchor_ms=ANCHOR + MIN),
    }
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus)
    assert verdict.eligibility == "unknown"
    assert verdict.problems == (saleable.ANCHOR_MISMATCH,)
    shifted = saleable.admit_ticket(
        ANCHOR + 60_000,
        [saleable.LegRequest(1, "had", "h")],
        {1: _fresh_had(1, single=True)},
    )
    assert shifted.problems == (saleable.ANCHOR_MISMATCH,)
    assert shifted.eligibility == "unknown"


def test_missing_menu_and_known_problem_reports_known_first() -> None:
    """已知不可售与未知项并存 → 以已知不可售为准（确定的事先说）。

    两种问题都留在 ``problems`` 里，读者看得到全部原因。
    """
    menus = {1: _fresh_had(1, state="stopped"), 2: None}
    verdict = saleable.admit_ticket(ANCHOR, _parlay(), menus)
    assert verdict.eligibility == "known_unsaleable"
    assert verdict.problems == (
        saleable.MENU_MISSING,
        saleable.PARLAY_PERMISSION_UNKNOWN,  # 停售那腿的过关许可同样缺证据
        saleable.SALE_STOPPED,
    )
    assert verdict.evidence[1].source == ""


def test_policies_are_pure_data() -> None:
    assert saleable.DEFAULT_POLICY.version == "jc-saleable-v1"
    assert saleable.DEFAULT_POLICY.max_source_age_seconds == 300.0
    assert saleable.FIFTEEN_MIN_POLICY.version == "jc-saleable-15m"
    assert saleable.FIFTEEN_MIN_POLICY.max_source_age_seconds == 900.0


def test_problem_codes_are_stable_and_classified() -> None:
    """问题码是模块常量；已知不可售集合只含确定项，未知类不含其中任一。"""
    assert _known_codes() == {
        saleable.SELECTION_MISSING,
        saleable.GOAL_LINE_MISMATCH,
        saleable.GRID_INCOMPLETE,
        saleable.SALE_STOPPED,
        saleable.SALE_NOT_ON_SALE,
        saleable.SINGLE_INELIGIBLE,
        saleable.STALE_SOURCE,
        saleable.PARLAY_NOT_ALLOWED,
        saleable.SAME_FIXTURE_LEGS,
    }
    unknown_codes = {
        saleable.MENU_MISSING,
        saleable.MARKET_MISSING,
        saleable.SALE_STATUS_UNKNOWN,
        saleable.SALE_STATUS_UNKNOWN_VALUE,
        saleable.SINGLE_UNKNOWN,
        saleable.SOURCE_TIME_UNKNOWN,
        saleable.PARLAY_PERMISSION_UNKNOWN,
        saleable.ANCHOR_MISMATCH,
    }
    assert not unknown_codes & _known_codes()
    assert len(unknown_codes | _known_codes()) == 17  # 词表无重复串


def test_empty_ticket_is_rejected() -> None:
    with pytest.raises(ValueError, match="至少一腿"):
        saleable.admit_ticket(ANCHOR, [], {})


# ---- 确定性 ----


def test_fixed_anchor_rerun_gives_same_verdict() -> None:
    """锚固定后重跑得到同一判定与同一证据；挪锚才会变。"""
    menus = {1: _fresh_had(1, parlay=True), 2: _fresh_had(2, parlay=True)}
    first = saleable.admit_ticket(ANCHOR, _parlay(), menus)
    second = saleable.admit_ticket(
        ANCHOR, _parlay(), dict(reversed(list(menus.items())))
    )
    assert first == second
    assert [leg.leg for leg in first.legs] == list(_parlay())  # 票成员稳定
    later = ANCHOR + 10 * MIN
    aged = {
        1: _fresh_had(1, parlay=True, anchor_ms=later),
        2: _fresh_had(2, parlay=True, anchor_ms=later),
    }
    moved = saleable.admit_ticket(later, _parlay(), aged)
    assert moved.eligibility == "known_unsaleable"
    assert moved.problems == (saleable.STALE_SOURCE,)


# ---- 结算 ----


HOME_WIN = ResultFacts(home_goals=1, away_goals=0)
AWAY_WIN = ResultFacts(home_goals=0, away_goals=2)
VOID = ResultFacts(home_goals=0, away_goals=0, void=True)
DAY = date(2026, 10, 17)


def test_settle_single_void_refunds_stake() -> None:
    """撤单/无效腿：单关无效 → 退款=本金、奖金 0、盈亏 0。"""
    ticket = saleable.settle_ticket(
        2.0,
        [LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=3.0)],
        {1: VOID},
        DAY,
    )
    assert ticket.status == "void"
    assert ticket.payout == 0.0
    assert ticket.refund == 2.0
    assert ticket.profit == 0.0
    assert ticket.notes == ("single_void_refund",)
    assert ticket.rule_version == saleable.SETTLEMENT_RULE_VERSION


def test_settle_two_legs_with_one_void_pays_the_other_leg() -> None:
    """串关一腿无效：该腿赔率按 1，另一腿照其赔率兑付；全无效才整单退款。"""
    legs = [
        LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=2.0),
        LegSpec(fixture_id=2, market_code="had", selection_code="a", locked_odds=3.0),
    ]
    one_void = saleable.settle_ticket(2.0, legs, {1: VOID, 2: AWAY_WIN}, DAY)
    assert one_void.status == "won"
    assert one_void.payout == 6.0  # 2 × (1 × 3.0)
    assert one_void.refund == 0.0
    assert one_void.profit == 4.0
    assert one_void.notes == ()  # 引擎只剩一腿有效时直接按该腿兑付、不加注
    all_void = saleable.settle_ticket(2.0, legs, {1: VOID, 2: VOID}, DAY)
    assert all_void.status == "void"
    assert all_void.refund == 2.0
    assert all_void.payout == 0.0
    assert all_void.notes == ("all_void_refund",)


def test_settle_two_legs_hit_miss_and_open() -> None:
    legs = [
        LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=2.0),
        LegSpec(fixture_id=2, market_code="had", selection_code="a", locked_odds=3.0),
    ]
    won = saleable.settle_ticket(2.0, legs, {1: HOME_WIN, 2: AWAY_WIN}, DAY)
    assert (won.status, won.payout, won.profit) == ("won", 12.0, 10.0)
    lost = saleable.settle_ticket(2.0, legs, {1: HOME_WIN, 2: HOME_WIN}, DAY)
    assert (lost.status, lost.payout, lost.profit) == ("lost", 0.0, -2.0)
    open_ticket = saleable.settle_ticket(2.0, legs, {1: HOME_WIN}, DAY)
    assert open_ticket.status == "open"
    assert (open_ticket.payout, open_ticket.refund, open_ticket.profit) == (
        0.0,
        0.0,
        0.0,
    )


def test_settlement_carries_tax_rule_version_and_counterfactual() -> None:
    """结算带规则版本；期次早于 2024-09-01 时计税规则标反事实。"""
    legs = [
        LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=3.0)
    ]
    current = saleable.settle_ticket(2.0, legs, {1: HOME_WIN}, date(2024, 9, 1))
    assert current.rule_version == "jc-fixed-settle-v1"
    assert current.tax_rule_version == "jc-incidental-v1"
    assert current.tax_counterfactual is False
    old = saleable.settle_ticket(2.0, legs, {1: HOME_WIN}, date(2024, 8, 31))
    assert old.tax_counterfactual is True
    assert old.payout == 6.0  # 结算本身不因反事实旗标改变


def test_cross_ticket_tax_group() -> None:
    """跨票计税组：同期两张各 6000 合并成 1.2 万 → 税 2400；分期则各自免。"""
    legs = [
        LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=3.0)
    ]
    first = saleable.settle_ticket(2000.0, legs, {1: HOME_WIN}, DAY)
    second = saleable.settle_ticket(2000.0, legs, {1: HOME_WIN}, DAY)
    other_day = saleable.settle_ticket(2000.0, legs, {1: HOME_WIN}, date(2026, 10, 18))
    assert first.payout == second.payout == 6000.0
    grouped = tax.after_tax_totals(t.taxed_bet() for t in (first, second))
    assert grouped.prize_gross == 12000.0
    assert grouped.tax == 2400.0
    assert grouped.net_after_tax == 5600.0  # 12000 − 2400 − 4000
    split = tax.after_tax_totals(t.taxed_bet() for t in (first, other_day))
    assert split.tax == 0.0
    assert split.groups_n == 2
    refunded = saleable.settle_ticket(2000.0, legs, {1: VOID}, DAY)
    with_refund = tax.after_tax_totals(t.taxed_bet() for t in (first, refunded))
    assert with_refund.refund == 2000.0
    assert with_refund.net_after_tax == 4000.0  # 6000 − 0 − 2000（退款票不进成本）
