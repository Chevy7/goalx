"""
整票同锚准入与结算（规格「二串一可售菜单」）。

规格见 docs/plans/historical-profit-20261121/spec.md。可售必须由**当时
价格与规则**证明：一张票的各腿都由同一个锚的菜单
（:class:`goalx_backend.data.jc_menu.AnchorMenu`）判定，任一腿不成立
即整票不成立。资格三态：

- ``saleable``：各腿与票级检查全过；
- ``known_unsaleable``：至少一项**已知**不成立（撤售/停售、错线、网格不
  完整、价龄超政策阈值、非单关、同场两腿、明确不许过关）——无论是否
  另有未知项（确定的事先说）；
- ``unknown``：没有已知不成立，但有未知项（缺菜单/缺玩法、销售态未知、
  缺源时钟、**缺过关许可**、缺过关公式证据、各腿菜单来自不同锚）。

过关许可来自官方原文（玩法级开关 ``poolList.allUp`` 与 payload 级 ``allUpList``
公式表，经 :mod:`goalx_backend.data.jc_menu` 按同锚确认链带出）。多腿票每一腿
都要有「锚时该玩法可过关」的证据，腿数还不得超过各腿玩法公式表的最大串关数
（组合许可）；任一腿缺证据即 ``unknown``，明确不许即 ``known_unsaleable``。
单腿单关票不需要过关许可与公式。

选项级：官方载荷没有选项级停售旗（选项键旁的 ``*f`` 是涨跌指示），所以
「选项可售」的证据就是它带着 >1 的价出现在锚时价块里——缺价即
``selection_missing``。

原因串是模块常量（稳定可枚举）。政策是纯数据，不是配置系统。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from goalx_backend import settlement
from goalx_backend.betting import tax
from goalx_backend.data.jc_calculator import POOL_STATUS_SELLING
from goalx_backend.data.jc_menu import AnchorMenu, MarketMenu
from goalx_backend.data.quote_evidence import DEFAULT_FRESHNESS_SECONDS
from goalx_backend.markets import MARKET_MAX_PARLAY_LEGS

type Eligibility = Literal["saleable", "known_unsaleable", "unknown"]

SALEABLE: Eligibility = "saleable"
KNOWN_UNSALEABLE: Eligibility = "known_unsaleable"
UNKNOWN: Eligibility = "unknown"

# ---- 腿级/票级问题码（稳定可枚举；词表沿用 market_eligibility_problem）----
MENU_MISSING = "menu_missing"
MARKET_MISSING = "market_missing"
SELECTION_MISSING = "selection_missing"
GOAL_LINE_MISMATCH = "goal_line_mismatch"
GRID_INCOMPLETE = "grid_incomplete"
SALE_STATUS_UNKNOWN = "sale_status_unknown"
SALE_STOPPED = "sale_stopped"
SALE_NOT_ON_SALE = "sale_not_on_sale"
SALE_STATUS_UNKNOWN_VALUE = "sale_status_unknown_value"
SINGLE_UNKNOWN = "single_unknown"
SINGLE_INELIGIBLE = "single_ineligible"
SOURCE_TIME_UNKNOWN = "source_time_unknown"
STALE_SOURCE = "stale_source"
PARLAY_PERMISSION_UNKNOWN = "parlay_permission_unknown"
PARLAY_NOT_ALLOWED = "parlay_not_allowed"
#: 过关公式证据缺席（历史 Silver 菜单、原文无 allUpList、该玩法无公式条目）
PARLAY_FORMULA_UNKNOWN = "parlay_formula_unknown"
#: 腿数超过某腿玩法公式表的最大串关数（组合不许）
PARLAY_FORMULA_NOT_ALLOWED = "parlay_formula_not_allowed"
#: 玩法状态不是在售（原文 poolStatus 非 Selling；如暂停）
POOL_STATUS_NOT_SELLING = "pool_status_not_selling"
SAME_FIXTURE_LEGS = "same_fixture_legs"
ANCHOR_MISMATCH = "anchor_mismatch"
#: 锚时该报价在本机尚不可见（历史回填数据对老锚的常态）：缺省政策下=已知不可售
#: （本机没收到过的价不可能被用），政策可声明只按源时钟研究（此时只留原因）
QUOTE_NOT_VISIBLE_AT_ANCHOR = "quote_not_visible_at_anchor"
#: 政策不设价龄阈值（研究口径）：价龄没有当新鲜度证据用，原因留痕
PRICE_AGE_UNBOUNDED = "price_age_unbounded"

#: 已知不可售的问题码；**不在此集合的一律按未知处理**（fail-closed：
#: 新增问题码若忘记归类，只会让票更难判 saleable，不会放行）。
KNOWN_UNSALEABLE_PROBLEMS = frozenset(
    {
        SELECTION_MISSING,
        GOAL_LINE_MISMATCH,
        GRID_INCOMPLETE,
        SALE_STOPPED,
        SALE_NOT_ON_SALE,
        SINGLE_INELIGIBLE,
        STALE_SOURCE,
        PARLAY_NOT_ALLOWED,
        PARLAY_FORMULA_NOT_ALLOWED,
        POOL_STATUS_NOT_SELLING,
        SAME_FIXTURE_LEGS,
        "decision_past_salestop",
        "stale_source_change",
        "stale_confirmation",
        "reference_stale",
        "adverse_selection_stale_trap",
        "future_evidence",
    }
)

#: 只留原因、不单独定资格的问题码：资格由政策与别的问题码决定（缺时间证据
#: 「保留原因」而非一律判未知——研究口径下全史数据都对老锚不可见）
CAVEAT_PROBLEMS = frozenset({QUOTE_NOT_VISIBLE_AT_ANCHOR, PRICE_AGE_UNBOUNDED})

# ---- 政策（纯数据）----

#: 对照窗：规格的「价龄 ≤15 分钟」一栏
CONTRAST_WINDOW_SECONDS = 900.0


@dataclass(frozen=True)
class SalePolicy:
    """
    准入政策：版本串 + 源时钟价龄上限（秒）+ 是否要求报价在锚时本机可见。

    ``require_local_visibility`` 缺省 True（实际可售口径）；只按源时钟的研究
    口径置 False——此时「锚时本机不可见」只留原因，不判不可售。
    """

    version: str
    max_source_age_seconds: float
    require_local_visibility: bool = True
    decision: bool = False
    use_confirmation: bool = False


DEFAULT_MAX_CONFIRMED_AGE_SECONDS = 360.0
DEFAULT_MAX_CONFIRMED_AGE_MS = int(DEFAULT_MAX_CONFIRMED_AGE_SECONDS * 1000)

STRICT = SalePolicy(
    "strict_change_5m", DEFAULT_MAX_CONFIRMED_AGE_SECONDS, decision=True
)
CHALLENGER = SalePolicy(
    "confirmed_menu_5m",
    DEFAULT_MAX_CONFIRMED_AGE_SECONDS,
    decision=True,
    use_confirmation=True,
)


@dataclass(frozen=True)
class DecisionEvidence:
    """Clock proof for one market. None is distinct from a negative observation."""

    stop_ms: int
    reference_ms: int | None
    adverse: bool | None
    ready_ms: int
    received_ms: int
    confirmed_ms: int | None
    ticket_accepted_ms: None = None
    synchronous_sharp_count: int = 0
    sharp_velocity_pp_per_15m: float | None = None
    positive_steam_lag: bool = False


#: 缺省政策：价龄阈值沿用现行 HAD 深链口径（quote_evidence.DEFAULT_FRESHNESS_SECONDS）。
#: v2（quant-data-repair 票 03）：政策数据未变，版本随准入规则递增——规则纳入
#: 原文过关许可证据、过关公式与玩法状态（v1 下多腿票恒不可判 saleable）。
DEFAULT_POLICY = SalePolicy(
    version="jc-saleable-v2", max_source_age_seconds=DEFAULT_FRESHNESS_SECONDS
)
#: 15 分钟窗对照政策（同一菜单两套政策并排出对照矩阵）
FIFTEEN_MIN_POLICY = SalePolicy(
    version="jc-saleable-15m-v2", max_source_age_seconds=CONTRAST_WINDOW_SECONDS
)

#: 竞彩固定赔率（单关/串关）在计税归集里的游戏键（单源 tax.JC_GAME）
FIXED_GAME = tax.JC_GAME
#: settlement.settle_fixed_bet 规则集的版本标签：90 分钟赛果、单腿无效退单、
#: 串关无效腿赔率按 1、全无效整单退款、禁止同场串关
SETTLEMENT_RULE_VERSION = "jc-fixed-settle-v1"

_MS_PER_SECOND = 1000.0
#: 过关公式里的「k 串 1」写法（k x1）
_STRAIGHT_FORMULA = re.compile(r"^(\d+)x1$")


def parlay_max_legs(
    formulas: Mapping[str, frozenset[str]] | None, market_code: str
) -> int | None:
    """
    该玩法一场过关最多能串几场：公式表里 ``k x1`` 的最大 k。

    无公式证据、该玩法无条目、或条目里没有 ``k x1`` → None（不猜）。
    """
    if not formulas:
        return None
    sizes = [
        int(match.group(1))
        for formula in formulas.get(market_code, frozenset())
        if (match := _STRAIGHT_FORMULA.match(formula)) is not None
    ]
    return max(sizes) if sizes else None


@dataclass(frozen=True)
class LegRequest:
    """
    一腿的意图：场次、玩法、选项与（可选）要求的盘线。

    ``fixture_id`` 是调用方口径的整型场次键（前向=运行库 fixture_id；
    历史回放=调用方自定的稳定句柄），只用来在 ``menus`` 里取菜单和判同场。
    """

    fixture_id: int
    market_code: str
    selection_code: str
    goal_line: float | None = None


@dataclass(frozen=True)
class LegQuote:
    """该腿在锚时的价格/盘线/来源时刻（取自锚时菜单）。"""

    odds: float
    goal_line: float | None
    #: 源时钟末次变价时刻（ms）
    published_at: int | None
    #: 本机最近一次看到该报价的时刻（ms）
    last_seen_at: int | None
    source: str


@dataclass(frozen=True)
class LegVerdict:
    """一腿的准入判定。"""

    leg: LegRequest
    admitted: bool
    problems: tuple[str, ...]
    quote: LegQuote | None
    #: 15 分钟对照窗是否通过（价龄可算时；玩法缺席=None）
    within_contrast_window: bool | None


@dataclass(frozen=True)
class LegEvidence:
    """一腿的证据摘要（同锚可复核：来源、时刻、确认链、原文哈希）。"""

    market_code: str
    source: str
    last_seen_at: int | None
    published_at: int | None
    confirmations: int
    content_hashes: tuple[str, ...]
    locally_visible: bool
    #: 过关许可（原文玩法级开关）与逐次确认它的引用：
    #: (observation_id, 看到时刻 ms, 原文 sha256)
    parlay_eligible: bool | None = None
    parlay_confirmation_refs: tuple[tuple[int, int, str], ...] = ()


@dataclass(frozen=True)
class TicketVerdict:
    """一张票的同锚准入判定。"""

    eligibility: Eligibility
    legs: tuple[LegVerdict, ...]
    #: 票级问题 + 各腿问题（去重、字典序；全量明细在各腿）
    problems: tuple[str, ...]
    policy_version: str
    anchor_ms: int
    evidence: tuple[LegEvidence, ...]


@dataclass(frozen=True)
class TicketSettlement:
    """一张票的结算（复用 settlement.settle_fixed_bet，毛额口径）+ 规则版本。"""

    business_date: date
    status: str
    stake: float
    #: 奖金（含本金）；仅 won 非零
    payout: float
    #: 退款；仅 void 非零（= 本金）
    refund: float
    #: 已结算净盈亏 = payout − stake；void/open 为 0
    profit: float
    rule_version: str
    tax_rule_version: str
    #: 该期次早于计税规则生效日：按现行规则重放属反事实
    tax_counterfactual: bool
    notes: tuple[str, ...]

    def taxed_bet(self) -> tax.TaxedBet:
        """计税投影（喂 tax.after_tax_totals 做 (game, period) 组归集）。"""
        return tax.TaxedBet(
            game=FIXED_GAME,
            period=self.business_date.isoformat(),
            status=self.status,
            stake=self.stake,
            prize=self.payout,
            period_date=self.business_date,
        )


def _quote_problems(menu: AnchorMenu, market: MarketMenu, leg: LegRequest) -> list[str]:
    """价格面问题：缺该选项、盘线不符、网格不完整。"""
    problems: list[str] = []
    if leg.selection_code not in market.prices:
        problems.append(SELECTION_MISSING)
    if leg.goal_line is not None and leg.goal_line != market.goal_line:
        problems.append(GOAL_LINE_MISMATCH)
    if not menu.grid_complete(leg.market_code):
        problems.append(GRID_INCOMPLETE)
    return problems


def _sale_problems(state: str | None) -> tuple[str, ...]:
    """销售态问题（词表同 market_eligibility_problem）。"""
    if state == "on_sale":
        return ()
    if state is None:
        return (SALE_STATUS_UNKNOWN,)
    if state == "stopped":
        return (SALE_STOPPED,)
    if state == "not_on_sale":
        return (SALE_NOT_ON_SALE,)
    return (SALE_STATUS_UNKNOWN_VALUE,)


def _single_problems(market: MarketMenu, requires_single: bool) -> tuple[str, ...]:
    """单关票才看单关资格；未知即拒（票 35 验收 4 同纪律）。"""
    if not requires_single or market.single_eligible is True:
        return ()
    if market.single_eligible is None:
        return (SINGLE_UNKNOWN,)
    return (SINGLE_INELIGIBLE,)


def _age_problems(
    market: MarketMenu, anchor_ms: int, policy: SalePolicy
) -> tuple[str, ...]:
    """价龄（按源时钟）：缺源时钟=未知；超政策阈值=已知不可售。"""
    if market.published_at is None:
        return (SOURCE_TIME_UNKNOWN,)
    if market.published_at > anchor_ms:
        return ("future_evidence",)
    if (
        not policy.use_confirmation
        and anchor_ms - market.published_at
        > policy.max_source_age_seconds * _MS_PER_SECOND
    ):
        return ("stale_source_change" if policy.decision else STALE_SOURCE,)
    return ()


def leg_problem(
    menu: AnchorMenu | None,
    leg: LegRequest,
    anchor_ms: int,
    policy: SalePolicy,
    *,
    requires_single: bool = False,
) -> tuple[str, ...]:
    """
    一腿相对锚时菜单的问题码（全过=空元组；稳定顺序）。

    ``market_eligibility_problem`` 的检查推广到五玩法并补上价格检查：
    缺菜单、缺玩法、缺该选项、盘线不符、网格不完整、不在售/已停售/
    状态未知、单关票的 ``single_eligible`` 不为 True、价龄（按源时钟）
    超政策阈值。串关腿（``requires_single=False``）不看单关资格；过关
    许可是票级检查（:func:`admit_ticket`）。
    """
    if menu is None:
        return (MENU_MISSING,)
    market = menu.market(leg.market_code)
    if market is None:
        return (MARKET_MISSING,)
    return tuple(
        code
        for group in (
            _quote_problems(menu, market, leg),
            _sale_problems(market.sale_state),
            _single_problems(market, requires_single),
            _age_problems(market, anchor_ms, policy),
            _evidence_problems(market, policy),
            _pool_status_problems(market),
            (SALE_STATUS_UNKNOWN,)
            if policy.decision and market.pool_status is None
            else (),
            (GOAL_LINE_MISMATCH,)
            if policy.decision and leg.market_code == "hhad" and leg.goal_line is None
            else (),
        )
        for code in group
    )


def _pool_status_problems(market: MarketMenu) -> tuple[str, ...]:
    """玩法状态：原文给了状态且不是在售（如暂停）=已知不可售；没给不单独定资格。"""
    if market.pool_status is not None and market.pool_status != POOL_STATUS_SELLING:
        return (POOL_STATUS_NOT_SELLING,)
    return ()


def _evidence_problems(market: MarketMenu, policy: SalePolicy) -> tuple[str, ...]:
    """时间证据类问题：锚时本机不可见 / 政策不设价龄阈值（都保留原因）。"""
    out: list[str] = []
    if not market.locally_visible:
        out.append(QUOTE_NOT_VISIBLE_AT_ANCHOR)
    if policy.max_source_age_seconds == math.inf:
        out.append(PRICE_AGE_UNBOUNDED)
    return tuple(out)


def leg_verdict(
    menu: AnchorMenu | None,
    leg: LegRequest,
    anchor_ms: int,
    policy: SalePolicy,
    *,
    requires_single: bool = False,
) -> LegVerdict:
    """一腿的判定（问题码 + 该腿价格/盘线/来源时刻 + 对照窗旗标）。"""
    problems = leg_problem(
        menu, leg, anchor_ms, policy, requires_single=requires_single
    )
    market = menu.market(leg.market_code) if menu is not None else None
    quote: LegQuote | None = None
    if market is not None and leg.selection_code in market.prices:
        quote = LegQuote(
            odds=market.prices[leg.selection_code],
            goal_line=market.goal_line,
            published_at=market.published_at,
            last_seen_at=market.last_seen_at,
            source=menu.source if menu is not None else "",
        )
    within: bool | None = None
    if market is not None and market.published_at is not None:
        within = (
            anchor_ms - market.published_at <= CONTRAST_WINDOW_SECONDS * _MS_PER_SECOND
        )
    return LegVerdict(
        leg=leg,
        admitted=not problems,
        problems=problems,
        quote=quote,
        within_contrast_window=within,
    )


def _ticket_problems(
    legs: Sequence[LegRequest],
    menus: Sequence[AnchorMenu | None],
    anchor_ms: int,
) -> list[str]:
    """票级问题：同场两腿、菜单不是本锚的、多腿票的过关许可与过关公式证据。"""
    out: list[str] = []
    if len({leg.fixture_id for leg in legs}) != len(legs):
        out.append(SAME_FIXTURE_LEGS)
    if any(menu is not None and menu.anchor_ms != anchor_ms for menu in menus):
        out.append(ANCHOR_MISMATCH)
    if len(legs) > 1:
        for leg, menu in zip(legs, menus, strict=True):
            out.extend(_parlay_problems(leg, menu))
            out.extend(_parlay_formula_problems(leg, menu, len(legs)))
    return out


def _parlay_formula_problems(
    leg: LegRequest, menu: AnchorMenu | None, leg_count: int
) -> tuple[str, ...]:
    """
    该腿的过关公式证据（组合许可）：公式表明列该串法，且未越静态上限。

    缺菜单/缺玩法已由腿级问题具名，这里不重复；公式证据缺席=未知（不猜）。
    """
    market = menu.market(leg.market_code) if menu is not None else None
    if market is None or market.parlay_eligible is False:
        return ()  # 已明确不许过关的腿，公式无从适用
    physical_cap = MARKET_MAX_PARLAY_LEGS.get(leg.market_code, 8)
    if leg_count > physical_cap:
        return (PARLAY_FORMULA_NOT_ALLOWED,)
    limit = parlay_max_legs(menu.parlay_formulas, leg.market_code) if menu else None
    if limit is None:
        return (PARLAY_FORMULA_UNKNOWN,)
    if not menu or f"{leg_count}x1" not in (menu.parlay_formulas or {}).get(
        leg.market_code, frozenset()
    ):
        return (PARLAY_FORMULA_NOT_ALLOWED,)
    return ()


def _parlay_problems(leg: LegRequest, menu: AnchorMenu | None) -> tuple[str, ...]:
    """该腿的过关许可证据（缺菜单/缺玩法已由腿级问题具名，这里不重复）。"""
    market = menu.market(leg.market_code) if menu is not None else None
    if market is None:
        return ()
    if market.parlay_eligible is None:
        return (PARLAY_PERMISSION_UNKNOWN,)
    if not market.parlay_eligible:
        return (PARLAY_NOT_ALLOWED,)
    return ()


def _evidence(leg: LegRequest, menu: AnchorMenu | None) -> LegEvidence:
    market = menu.market(leg.market_code) if menu is not None else None
    if market is None or menu is None:
        return LegEvidence(
            market_code=leg.market_code,
            source=menu.source if menu is not None else "",
            last_seen_at=None,
            published_at=None,
            confirmations=0,
            content_hashes=(),
            locally_visible=False,
        )
    return LegEvidence(
        market_code=leg.market_code,
        source=menu.source,
        last_seen_at=market.last_seen_at,
        published_at=market.published_at,
        confirmations=market.confirmations,
        content_hashes=market.content_hashes,
        locally_visible=market.locally_visible,
        parlay_eligible=market.parlay_eligible,
        parlay_confirmation_refs=market.parlay_confirmation_refs,
    )


def clock_problems(
    anchor_ms: int, market: MarketMenu, proof: DecisionEvidence | None
) -> tuple[str, ...]:
    """Require fresh positive confirmation and reference under both named policies."""
    if proof is None:
        return ("decision_evidence_unknown",)
    out: list[str] = []
    if anchor_ms >= proof.stop_ms:
        out.append("decision_past_salestop")
    if (
        not proof.received_ms <= proof.ready_ms <= anchor_ms
        or market.last_seen_at != proof.received_ms
        or (market.published_at is not None and market.published_at > proof.received_ms)
    ):
        out.append("future_evidence")
    if proof.confirmed_ms is None or proof.confirmed_ms != proof.received_ms:
        out.append("confirmation_unknown")
    elif anchor_ms - proof.confirmed_ms > DEFAULT_MAX_CONFIRMED_AGE_MS:
        out.append("stale_confirmation")
    if proof.reference_ms is None:
        out.append("reference_unknown")
    elif not 0 <= anchor_ms - proof.reference_ms <= 1_800_000:  # noqa: PLR2004
        out.append("reference_stale")
    if proof.adverse is None:
        out.append("adverse_risk_unknown")
    elif proof.adverse:
        out.append("adverse_selection_stale_trap")
    return tuple(out)


def _decision_problems(
    anchor_ms: int,
    legs: Sequence[LegRequest],
    picked: Sequence[AnchorMenu | None],
    proofs: Mapping[int, DecisionEvidence] | None,
) -> set[str]:
    problems: set[str] = set()
    mixed = len({leg.market_code for leg in legs}) > 1
    for leg, menu in zip(legs, picked, strict=True):
        if menu is None:
            continue
        if menu.fixture_id != leg.fixture_id:
            problems.add("fixture_mismatch")
        market = menu.market(leg.market_code)
        if market:
            problems.update(
                clock_problems(anchor_ms, market, (proofs or {}).get(leg.fixture_id))
            )
            if any(not math.isfinite(v) or v <= 1 for v in market.prices.values()):
                problems.add(GRID_INCOMPLETE)
        if mixed and f"{len(legs)}x1" not in (menu.parlay_formulas or {}).get(
            "mix", frozenset()
        ):
            problems.add("mixed_formula_unknown")
    return problems


def admit_ticket(
    anchor_ms: int,
    legs: Sequence[LegRequest],
    menus: Mapping[int, AnchorMenu | None],
    policy: SalePolicy = DEFAULT_POLICY,
    *,
    proofs: Mapping[int, DecisionEvidence] | None = None,
) -> TicketVerdict:
    """
    整票同锚准入：各腿必须都由同一个锚（``anchor_ms``）的菜单判。

    ``menus`` 按腿的场次键取菜单（缺键=无菜单）；菜单的锚必须就是
    ``anchor_ms``，否则 ``anchor_mismatch``（未知）。资格优先级：
    已知不可售 > 未知 > 可售。多腿票没有过关许可证据即 ``unknown``，
    没有过关许可与过关公式证据即 ``unknown``，永不 ``saleable``；单腿单关票
    不看过关许可与公式、只看单关资格。
    """
    if not legs:
        raise ValueError("整票至少一腿")
    picked = [menus.get(leg.fixture_id) for leg in legs]
    parlay = len(legs) > 1
    verdicts = tuple(
        leg_verdict(menu, leg, anchor_ms, policy, requires_single=not parlay)
        for leg, menu in zip(legs, picked, strict=True)
    )
    problems = tuple(
        sorted(
            set(_ticket_problems(legs, picked, anchor_ms))
            | (
                _decision_problems(anchor_ms, legs, picked, proofs)
                if policy.decision
                else set()
            )
            | {code for verdict in verdicts for code in verdict.problems}
        )
    )
    return TicketVerdict(
        eligibility=_eligibility_of(problems, policy),
        legs=verdicts,
        problems=problems,
        policy_version=policy.version,
        anchor_ms=anchor_ms,
        evidence=tuple(
            _evidence(leg, menu) for leg, menu in zip(legs, picked, strict=True)
        ),
    )


def _eligibility_of(problems: Sequence[str], policy: SalePolicy) -> Eligibility:
    """
    已知不可售 > 未知 > 可售（确定的事先说）。

    「锚时本机不可见」是否算已知不可售由政策定；提示性原因码不单独定资格。
    """
    unsaleable = set(KNOWN_UNSALEABLE_PROBLEMS)
    if policy.require_local_visibility:
        unsaleable.add(QUOTE_NOT_VISIBLE_AT_ANCHOR)
    if any(code in unsaleable for code in problems):
        return KNOWN_UNSALEABLE
    if any(code not in unsaleable and code not in CAVEAT_PROBLEMS for code in problems):
        return UNKNOWN
    return SALEABLE


def settle_ticket(
    stake: float,
    legs: Sequence[settlement.LegSpec],
    results: Mapping[int, settlement.ResultFacts],
    business_date: date,
) -> TicketSettlement:
    """
    结算一张已锁价的票（复用 settlement.settle_fixed_bet，毛额、无税）。

    ``legs`` 带实际锁价，``results`` 按场次键给赛果；任一腿没有赛果即
    ``open``。税不在这里算——计税按 (game, period) 组归集，见
    :meth:`TicketSettlement.taxed_bet` 与 ``tax.after_tax_totals``；
    ``business_date``（竞彩期次）只用来取该期的计税规则版本。
    """
    outcome = settlement.settle_fixed_bet(stake, list(legs), results)
    rule = tax.tax_rule_for(business_date)
    return TicketSettlement(
        business_date=business_date,
        status=outcome.status,
        stake=outcome.stake,
        payout=outcome.payout if outcome.status == "won" else 0.0,
        refund=outcome.payout if outcome.status == "void" else 0.0,
        profit=outcome.profit,
        rule_version=SETTLEMENT_RULE_VERSION,
        tax_rule_version=rule.version,
        tax_counterfactual=rule.counterfactual,
        notes=tuple(outcome.notes),
    )
