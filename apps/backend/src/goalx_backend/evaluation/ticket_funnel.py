"""
逐级减量与税后报告（规格「二串一可售菜单」：用历史可售票验证税后收益）。

- :func:`build_ticket_funnel`：以历史 Silver ``jc_sp_change_event`` 在名义
  停售锚上按官方 ID 逐级计量，再进到组票层与税后净额。纯读、纯数据
  （dataclass + ``to_dict``，无时间戳——同一输入重跑逐值相同）。
- :func:`after_tax_report`：已购纸面票与真实票按 (game, period) 计税组算
  税后净额，纸面与真实各按自己的分母。

漏斗各层（每层按玩法分列，带相对上一层的差量）：

- L1 全语料：名义锚落在窗口内的官方 ID（窗口内有任一玩法行）；
- L2 官方销售 ID：有 HAD 行；
- L3 各玩法锚前有价（源时钟 published_at ≤ 锚）；
- L3b 本机可见：所选行 observed_at 全部 ≤ 锚（历史回填一般为 False，
  是旁支列——L4/L5 从 L3 继续，不从 L3b 收窄）；
- L4 锚时网格完整；
- L5 价龄 ≤15 分钟（对照窗）。

组票层：同一销售日北京 19:00 决策拍，两腿不同 match_id 且各自开球
≥40 分钟后的所有两腿组合 → 两腿同锚（决策拍）都有价 → 整票同锚准入
（``betting.saleable.admit_ticket``；过关许可没有证据即 unknown）→
以 ``settle_ticket`` + 税规则按销售日归组重放的税后净额。

销售状态与过关许可（quant-data-repair 票 03 第三批 C2）：Silver 没有这些证据。
``status_of`` 给定时（官方 ID, 锚 → 前向原文菜单），历史菜单在原文覆盖范围内
经 :func:`goalx_backend.data.jc_menu.overlay_forward_status` 叠上销售态、单关/
过关开关与过关公式；覆盖不到的 ID 保持未知。``status_evidence`` 按玩法计
名义锚上叠到了多少。不给 ``status_of`` 即纯源时钟口径（全部未知）。
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time
from itertools import combinations
from typing import Any

from goalx_backend.betting import saleable, tax
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.saleable import Eligibility, LegRequest, TicketSettlement
from goalx_backend.data import jc_menu
from goalx_backend.data.jc_menu import AnchorMenu, DuckCon, MarketMenu
from goalx_backend.evaluation import replay_clock
from goalx_backend.markets import SELECTIONS
from goalx_backend.settlement import LegSpec, ResultFacts

#: 五玩法（漏斗按玩法分列的列序）
MARKET_CODES: tuple[str, ...] = ("had", "hhad", "ttg", "crs", "hafu")
#: 漏斗主腿玩法（规格：普通胜平负二串一）
TICKET_MARKET = "had"

L1_CORPUS = "l1_corpus"
L2_HAD_SOLD = "l2_had_sold"
L3_PRICED = "l3_priced_source_clock"
L3B_VISIBLE = "l3b_locally_visible"
L4_GRID = "l4_grid_complete"
L5_AGE = "l5_age_le_15m"

#: 对照窗（规格「价龄 ≤15 分钟」）
CONTRAST_WINDOW_MS = 900_000
#: 两场距开球各至少 40 分钟
MIN_LEAD_MS = 40 * 60_000
#: 决策拍=销售日北京 19:00
DECISION_BEAT = time(19, 0)
#: 一注 2 元（竞彩 2 串 1 最低注额）
TICKET_STAKE = 2.0

#: 组票层的准入政策：历史回放按源时钟全史已知，价龄不是新鲜度证据——
#: 不设价龄阈值（L5 单列价龄分布供对照）；其余检查同 saleable。
#: v2：随准入规则 v2 递增（过关许可/公式证据纳入；政策数据未变）。
FUNNEL_POLICY = saleable.SalePolicy(
    version="jc-funnel-beat-v2",
    max_source_age_seconds=math.inf,
    require_local_visibility=False,  # 源时钟研究口径：不可见只留原因
)

AnchorOf = Callable[[int], int]
#: 前向原文证据解析器：官方 match_id + 锚 → 同锚前向菜单（覆盖不到=None）
StatusResolver = Callable[[str, int], AnchorMenu | None]


def decision_beat_ms(sale_day: date) -> int:
    """决策拍=销售日北京 19:00（replay_clock 无现成决策拍件，按规格定义）。"""
    beat = datetime.combine(sale_day, DECISION_BEAT, tzinfo=replay_clock.BEIJING)
    return int(beat.timestamp() * 1000)


@dataclass(frozen=True)
class FunnelLayer:
    """一层漏斗：各玩法在该层的 ID 数 + 五玩法同时成立的 ID 数。"""

    name: str
    parent: str | None
    by_market: dict[str, int]
    all_markets: int
    #: 相对上一层的减少量（按玩法 + ``all``）；首层为空
    drop_from_parent: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class TicketLayer:
    """组票层：按资格三态分列的对数、问题计数与税后账。"""

    sale_days_n: int
    #: 有 HAD 行、开球距决策拍 ≥40 分钟的官方 ID 数
    candidate_matches_n: int
    #: 候选里两腿不同 match_id 的全部对数
    pairs_n: int
    #: 决策拍上两腿都有 HAD 价的对数（进准入的全体）
    priced_pairs_n: int
    pairs_by_eligibility: dict[str, int]
    #: 两腿该选项在决策拍上都有价、可结算的票数（每对至多 3×3 张）
    tickets_n: int
    #: 每对一个问题集合（去重后计数）
    problem_counts: dict[str, int]
    #: 按资格三态的结算/税后面（known_unsaleable 不结算——买不了）
    faces: dict[str, tax.AfterTaxTotals]

    def to_dict(self) -> dict[str, Any]:
        """纯数据序列化（嵌套 dataclass 一并展开）。"""
        return asdict(self)


@dataclass(frozen=True)
class TicketFunnelReport:
    """一次漏斗的完整读数。"""

    from_ms: int
    to_ms: int
    layers: tuple[FunnelLayer, ...]
    #: 有行但进不了 L1 的官方 ID 数（无开球 / 名义锚在窗外）
    excluded: dict[str, int]
    tickets: TicketLayer
    #: 名义锚上叠到前向销售证据的覆盖面（玩法 → 计数）；没给解析器恒为 0
    status_evidence: dict[str, dict[str, int]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """纯数据序列化（嵌套 dataclass 一并展开）。"""
        return asdict(self)


@dataclass(frozen=True)
class AfterTaxReport:
    """已购票的税后报告：纸面与真实各一个分母。"""

    business_date_from: str
    business_date_to: str
    paper: tax.AfterTaxTotals
    live: tax.AfterTaxTotals
    #: 已购已结算但期次无日期、进不了窗的注数
    undated_excluded_n: int

    def to_dict(self) -> dict[str, Any]:
        """纯数据序列化（嵌套 dataclass 一并展开）。"""
        return asdict(self)


# ---- 漏斗各层 ----


def _priced(menu: AnchorMenu | None, playtype: str) -> MarketMenu | None:
    """该玩法在锚前是否有价（源时钟）；无行/无有效价=None。"""
    market = menu.market(playtype) if menu is not None else None
    if market is None or not market.prices:
        return None
    return market


def _visible(menu: AnchorMenu | None, playtype: str) -> bool:
    market = _priced(menu, playtype)
    return market is not None and market.locally_visible


def _complete(menu: AnchorMenu | None, playtype: str) -> bool:
    return (
        menu is not None
        and _priced(menu, playtype) is not None
        and menu.grid_complete(playtype)
    )


def _fresh(menu: AnchorMenu | None, playtype: str, anchor_ms: int) -> bool:
    market = _priced(menu, playtype)
    if market is None or market.published_at is None:
        return False
    return anchor_ms - market.published_at <= CONTRAST_WINDOW_MS


def _overlay_status(
    menus: Mapping[str, AnchorMenu | None],
    anchors: Mapping[str, int],
    status_of: StatusResolver | None,
) -> dict[str, AnchorMenu | None]:
    """逐 ID 把前向原文的销售证据叠到历史菜单上（不给解析器=原样）。"""
    if status_of is None:
        return dict(menus)
    return {
        match_id: (
            jc_menu.overlay_forward_status(menu, status_of(match_id, anchors[match_id]))
            if menu is not None
            else None
        )
        for match_id, menu in menus.items()
    }


#: 状态证据覆盖面的计数键（名义锚上有价的菜单里各有多少）
_EVIDENCE_KEYS: tuple[str, ...] = (
    "menus",
    "sale_state_known",
    "on_sale",
    "parlay_known",
    "parlay_allowed",
)


def _status_evidence(
    menus: Mapping[str, AnchorMenu | None], priced: Mapping[str, set[str]]
) -> dict[str, dict[str, int]]:
    """名义锚上各玩法的销售证据覆盖：有价的菜单里，状态/在售/过关已知/可过关各多少。"""
    out: dict[str, dict[str, int]] = {}
    for playtype, ids in priced.items():
        blocks = [
            menu.market(playtype) if (menu := menus[match_id]) is not None else None
            for match_id in ids
        ]
        out[playtype] = {
            "menus": len(blocks),
            "sale_state_known": sum(
                b is not None and b.sale_state is not None for b in blocks
            ),
            "on_sale": sum(b is not None and b.sale_state == "on_sale" for b in blocks),
            "parlay_known": sum(
                b is not None and b.parlay_eligible is not None for b in blocks
            ),
            "parlay_allowed": sum(
                b is not None and b.parlay_eligible is True for b in blocks
            ),
        }
    return out


def _layer(
    name: str,
    parent: FunnelLayer | None,
    sets: Mapping[str, set[str]],
) -> FunnelLayer:
    """一层：按玩法计数 + 五玩法同时成立数 + 相对上一层的差量。"""
    both = set(sets[MARKET_CODES[0]])
    for playtype in MARKET_CODES[1:]:
        both &= sets[playtype]
    drop: dict[str, int] = {}
    if parent is not None:
        drop = {
            playtype: parent.by_market[playtype] - len(ids)
            for playtype, ids in sets.items()
        }
        drop["all"] = parent.all_markets - len(both)
    return FunnelLayer(
        name=name,
        parent=parent.name if parent is not None else None,
        by_market={playtype: len(ids) for playtype, ids in sets.items()},
        all_markets=len(both),
        drop_from_parent=drop,
    )


def _priced_sets(
    index: Mapping[str, jc_menu.SilverMatch],
    anchors: Mapping[str, int],
    menus: Mapping[str, AnchorMenu | None],
) -> dict[str, set[str]]:
    """L3：各玩法在名义锚前有价的官方销售 ID（HAD 有行）集。"""
    sold = [mid for mid in sorted(anchors) if TICKET_MARKET in index[mid].playtypes]
    return {
        playtype: {mid for mid in sold if _priced(menus.get(mid), playtype) is not None}
        for playtype in MARKET_CODES
    }


def _funnel_layers(
    index: Mapping[str, jc_menu.SilverMatch],
    anchors: Mapping[str, int],
    menus: Mapping[str, AnchorMenu | None],
) -> list[FunnelLayer]:
    l1 = sorted(anchors)
    l2 = [mid for mid in l1 if TICKET_MARKET in index[mid].playtypes]
    with_rows = {
        p: {mid for mid in l1 if p in index[mid].playtypes} for p in MARKET_CODES
    }
    sold = {p: {mid for mid in l2 if p in index[mid].playtypes} for p in MARKET_CODES}
    priced = _priced_sets(index, anchors, menus)
    visible = {
        p: {mid for mid in priced[p] if _visible(menus[mid], p)} for p in MARKET_CODES
    }
    grid = {
        p: {mid for mid in priced[p] if _complete(menus[mid], p)} for p in MARKET_CODES
    }
    fresh = {
        p: {mid for mid in grid[p] if _fresh(menus[mid], p, anchors[mid])}
        for p in MARKET_CODES
    }
    l1_layer = _layer(L1_CORPUS, None, with_rows)
    l2_layer = _layer(L2_HAD_SOLD, l1_layer, sold)
    l3_layer = _layer(L3_PRICED, l2_layer, priced)
    l3b_layer = _layer(L3B_VISIBLE, l3_layer, visible)
    l4_layer = _layer(L4_GRID, l3_layer, grid)
    l5_layer = _layer(L5_AGE, l4_layer, fresh)
    return [l1_layer, l2_layer, l3_layer, l3b_layer, l4_layer, l5_layer]


# ---- 组票层 ----


def _candidates(
    index: Mapping[str, jc_menu.SilverMatch], anchors: Mapping[str, int]
) -> dict[date, list[str]]:
    """按销售日分组的组票候选：有 HAD 行、开球距决策拍 ≥40 分钟的官方 ID。"""
    by_day: dict[date, dict[str, None]] = {}
    for mid in sorted(anchors):
        if TICKET_MARKET not in index[mid].playtypes:
            continue
        kickoff = index[mid].kickoff_ms
        if kickoff is None:
            continue
        day = replay_clock.sale_day_of(kickoff)
        if kickoff - decision_beat_ms(day) >= MIN_LEAD_MS:
            by_day.setdefault(day, {})[mid] = None
    return {day: list(mids) for day, mids in by_day.items()}


@dataclass(frozen=True)
class _DayRun:
    """一个销售日的组票输入（决策拍、菜单、赛果、注额、政策）。"""

    beat: int
    day: date
    menus: Mapping[int, AnchorMenu]
    results: Mapping[int, ResultFacts]
    stake: float
    policy: saleable.SalePolicy


@dataclass
class _TicketRun:
    """组票层累加器。"""

    pairs_n: int = 0
    priced_pairs_n: int = 0
    tickets_n: int = 0
    by_eligibility: Counter[str] = field(default_factory=Counter)
    problems: Counter[str] = field(default_factory=Counter)
    settled: dict[str, list[TicketSettlement]] = field(default_factory=dict)


def _pair_tickets(
    run: _DayRun, a: int, b: int
) -> tuple[Eligibility, set[str], list[tuple[Eligibility, TicketSettlement]]]:
    """
    一对比赛的全部 3×3 张 HAD 2 串 1 → (对级资格, 问题集合, [(票级资格, 结算)])。

    对级资格取该对各票里最确定的那个（同票级优先级：已知不可售 >
    未知 > 可售）。锚时缺价的选项无价可锁，那张票不结算（它必然
    ``selection_missing``，属已知不可售）。
    """
    had_a = _priced(run.menus.get(a), TICKET_MARKET)
    had_b = _priced(run.menus.get(b), TICKET_MARKET)
    if had_a is None or had_b is None:
        return saleable.KNOWN_UNSALEABLE, {saleable.MARKET_MISSING}, []
    verdicts: list[saleable.TicketVerdict] = []
    tickets: list[tuple[Eligibility, TicketSettlement]] = []
    problems: set[str] = set()
    for sel_a in SELECTIONS:
        for sel_b in SELECTIONS:
            legs = (
                LegRequest(a, TICKET_MARKET, sel_a),
                LegRequest(b, TICKET_MARKET, sel_b),
            )
            verdict = saleable.admit_ticket(run.beat, legs, run.menus, run.policy)
            verdicts.append(verdict)
            problems.update(verdict.problems)
            if sel_a in had_a.prices and sel_b in had_b.prices:
                tickets.append(
                    (
                        verdict.eligibility,
                        _settle(
                            run,
                            a,
                            b,
                            sel_a,
                            sel_b,
                            had_a.prices[sel_a],
                            had_b.prices[sel_b],
                        ),
                    )
                )
    classes = {verdict.eligibility for verdict in verdicts}
    if saleable.KNOWN_UNSALEABLE in classes:
        return saleable.KNOWN_UNSALEABLE, problems, tickets
    if saleable.UNKNOWN in classes:
        return saleable.UNKNOWN, problems, tickets
    return saleable.SALEABLE, problems, tickets


def _settle(
    run: _DayRun, a: int, b: int, sel_a: str, sel_b: str, odds_a: float, odds_b: float
) -> TicketSettlement:
    legs = [
        LegSpec(
            fixture_id=a,
            market_code=TICKET_MARKET,
            selection_code=sel_a,
            locked_odds=odds_a,
        ),
        LegSpec(
            fixture_id=b,
            market_code=TICKET_MARKET,
            selection_code=sel_b,
            locked_odds=odds_b,
        ),
    ]
    return saleable.settle_ticket(run.stake, legs, run.results, run.day)


def _ticket_layer(
    duck_con: DuckCon,
    index: Mapping[str, jc_menu.SilverMatch],
    anchors: Mapping[str, int],
    results: Mapping[str, ResultFacts],
    stake: float,
    policy: saleable.SalePolicy,
    *,
    status_of: StatusResolver | None = None,
) -> TicketLayer:
    """组票层：逐销售日枚举两腿组合，整票同锚准入后按资格分列结算。"""
    handle = {mid: i for i, mid in enumerate(sorted(anchors))}
    by_handle = {handle[mid]: facts for mid, facts in results.items() if mid in handle}
    candidates = _candidates(index, anchors)
    run = _TicketRun()
    for day, mids in sorted(candidates.items()):
        beat = decision_beat_ms(day)
        beat_menus = _overlay_status(
            jc_menu.silver_menus_at_anchors(duck_con, dict.fromkeys(mids, beat)),
            dict.fromkeys(mids, beat),
            status_of,
        )
        priced = [
            mid
            for mid in mids
            if _priced(beat_menus.get(mid), TICKET_MARKET) is not None
        ]
        menus = {
            handle[mid]: menu for mid, menu in beat_menus.items() if menu is not None
        }
        day_run = _DayRun(beat, day, menus, by_handle, stake, policy)
        run.pairs_n += len(mids) * (len(mids) - 1) // 2
        run.priced_pairs_n += len(priced) * (len(priced) - 1) // 2
        for a, b in combinations(priced, 2):
            eligibility, problems, tickets = _pair_tickets(
                day_run, handle[a], handle[b]
            )
            run.by_eligibility[eligibility] += 1
            run.problems.update(problems)
            run.tickets_n += len(tickets)
            for ticket_eligibility, ticket in tickets:
                if ticket_eligibility != saleable.KNOWN_UNSALEABLE:
                    run.settled.setdefault(ticket_eligibility, []).append(ticket)
    return TicketLayer(
        sale_days_n=len(candidates),
        candidate_matches_n=sum(len(mids) for mids in candidates.values()),
        pairs_n=run.pairs_n,
        priced_pairs_n=run.priced_pairs_n,
        pairs_by_eligibility=dict(sorted(run.by_eligibility.items())),
        tickets_n=run.tickets_n,
        problem_counts=dict(sorted(run.problems.items())),
        faces={
            eligibility: tax.after_tax_totals(
                ticket.taxed_bet() for ticket in run.settled.get(eligibility, [])
            )
            for eligibility in (saleable.SALEABLE, saleable.UNKNOWN)
        },
    )


def _window(
    index: Mapping[str, jc_menu.SilverMatch],
    anchor_of: AnchorOf,
    from_ms: int,
    to_ms: int,
) -> tuple[dict[str, int], dict[str, int]]:
    """名义锚落在 [from_ms, to_ms) 的官方 ID → 锚；其余按原因计数。"""
    anchors: dict[str, int] = {}
    excluded: Counter[str] = Counter()
    for mid, info in index.items():
        if info.kickoff_ms is None:
            excluded["kickoff_unknown"] += 1
            continue
        anchor = anchor_of(info.kickoff_ms)
        if from_ms <= anchor < to_ms:
            anchors[mid] = anchor
        else:
            excluded["anchor_outside_window"] += 1
    return anchors, dict(sorted(excluded.items()))


def build_ticket_funnel(  # noqa: PLR0913 注入口即审计面（各层输入分列）
    duck_con: DuckCon,
    *,
    anchor_of: AnchorOf = replay_clock.sale_stop_ms,
    from_ms: int,
    to_ms: int,
    results: Mapping[str, ResultFacts] | None = None,
    stake: float = TICKET_STAKE,
    policy: saleable.SalePolicy = FUNNEL_POLICY,
    kickoffs: Mapping[str, int] | None = None,
    status_of: StatusResolver | None = None,
) -> TicketFunnelReport:
    """
    历史 Silver 的逐级减量 + 组票层税后净额（纯读；同输入重跑逐值相同）。

    - 窗口按**名义锚**（``anchor_of(kickoff_ms)``，缺省停售锚）落在
      ``[from_ms, to_ms)`` 取官方 ID；无开球的 ID 进不了窗口，计入
      ``excluded``。
    - ``results``：官方赛果，按官方 match_id 给（终场比分/无效旗）。
      缺省不给——此时所有票 ``open``，各面 ``settled_n=0``、净额 0，
      不拿 0 冒充已结算的盈亏。历史回放的赛果不在 DuckDB 视图里
      （在 JC bronze ``sectionsNo999``），由调用方装载后传入。
    - 税：同一销售日（竞彩期次）的全部票并成一个计税组，按该期的
      计税规则计；2024-09-01 前的销售日记 ``counterfactual_groups_n``。
    - ``kickoffs``：Silver 行缺开球的官方 ID 的开球补位（如经研究目录
      strict 链接到完赛语料取得）；Silver 自带开球的 ID 不覆盖。不给则
      这些 ID 留在 ``excluded`` 的 ``kickoff_unknown``。
    - ``status_of``：前向原文证据解析器（官方 ID, 锚 → 前向菜单）。历史菜单
      在原文覆盖范围内叠上销售状态与过关许可；不给=纯源时钟口径，资格里
      凡涉状态与过关许可的都是未知。
    """
    index = jc_menu.silver_match_index(duck_con)
    if kickoffs:
        index = {
            mid: (
                replace(info, kickoff_ms=kickoffs[mid])
                if info.kickoff_ms is None and mid in kickoffs
                else info
            )
            for mid, info in index.items()
        }
    anchors, excluded = _window(index, anchor_of, from_ms, to_ms)
    menus = _overlay_status(
        jc_menu.silver_menus_at_anchors(duck_con, anchors), anchors, status_of
    )
    evidence = _status_evidence(menus, _priced_sets(index, anchors, menus))
    return TicketFunnelReport(
        from_ms=from_ms,
        to_ms=to_ms,
        layers=tuple(_funnel_layers(index, anchors, menus)),
        excluded=excluded,
        tickets=_ticket_layer(
            duck_con, index, anchors, results or {}, stake, policy, status_of=status_of
        ),
        status_evidence=evidence,
    )


def after_tax_report(
    conn: sqlite3.Connection, *, business_date_from: str, business_date_to: str
) -> AfterTaxReport:
    """
    已购票的税后报告：纸面与真实各一个分母，期次落在闭区间内的注。

    读口 ``betting.store.settled_purchased_for_tax``（已购=锁定/回录的
    纸面与真实票，分母同正式纸面成绩面）；期次无日期的注进不了窗，
    计入 ``undated_excluded_n``（不静默丢弃）。净额 = 税后收入 − 本金
    （手续费无逐票数据，恒 0）。真实票当前为 0 张时如实给全零。
    """
    rows = bt_store.settled_purchased_for_tax(conn)
    undated = sum(1 for row in rows if row.period_date is None)
    in_window = [
        row
        for row in rows
        if row.period_date is not None
        and business_date_from <= row.period_date.isoformat() <= business_date_to
    ]
    return AfterTaxReport(
        business_date_from=business_date_from,
        business_date_to=business_date_to,
        paper=tax.after_tax_totals(
            row.taxed_bet() for row in in_window if row.mode == "paper"
        ),
        live=tax.after_tax_totals(
            row.taxed_bet() for row in in_window if row.mode == "live"
        ),
        undated_excluded_n=undated,
    )


# ---- 全历史逐级减量与复审对账（quant-data-repair 票 03 第三批 C5）----
# 窗口版把一个窗口的全部菜单放进内存；全历史七万余个官方 ID、近六百万行变价
# 不能这么放。这里按**销售日年份**分批：一批只取该批官方 ID 的变价行，名义停售锚
# 与决策拍两个锚的菜单都从同一批行上构造（不逐锚回查 Silver），组票层逐销售日
# 归集后只留计数与税后账——内存与批大小成正比，不随全历史长度增长。


#: 全历史各层名（顺序即减量顺序）
ALL_HISTORY_LAYERS: tuple[str, ...] = (
    "corpus",
    "official_sold",
    "priced_at_nominal_stop",
    "grid_complete",
    "status_known",
    "parlay_known",
)


@dataclass(frozen=True)
class ReviewReconciliation:
    """我方「五玩法网格完整」与复审 69,559 规则集的逐 ID 对账。"""

    #: 复审规则母体里有名义停售锚的官方 ID 数（严格身份且复审口径有开球）
    review_population_n: int
    review_five_surface_n: int
    ours_five_surface_n: int
    both_n: int
    only_ours: tuple[str, ...]
    only_review: tuple[str, ...]
    #: 差量原因计数（逐 ID 的原因见台账的 ``diff_reason``）
    reasons: dict[str, int]


@dataclass(frozen=True)
class AllHistoryFunnel:
    """全历史逐级减量 + 组票层 + 复审对账（纯读；同输入重跑逐值相同）。"""

    #: 分批键（销售日年份，升序）
    batches: tuple[str, ...]
    excluded: dict[str, int]
    layers: tuple[FunnelLayer, ...]
    status_evidence: dict[str, dict[str, int]]
    tickets: TicketLayer
    review: ReviewReconciliation
    #: 逐 ID 台账（不进 to_dict——体量大，由 :meth:`ledger_lines` 逐行落 jsonl）
    ledger: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """纯数据序列化（嵌套 dataclass 一并展开；台账另出）。"""
        return {
            "batches": list(self.batches),
            "excluded": dict(self.excluded),
            "layers": [asdict(layer) for layer in self.layers],
            "status_evidence": self.status_evidence,
            "tickets": asdict(self.tickets),
            "review": asdict(self.review),
        }

    def ledger_lines(self) -> Iterator[dict[str, Any]]:
        """逐 ID 台账（按官方 ID 排序）。"""
        yield from self.ledger


class _HistoryAccumulator:
    """跨批累加器：各层成员集、状态证据计数、组票层计数与税后账。"""

    def __init__(self) -> None:
        self.members: dict[str, dict[str, set[str]]] = {
            name: {playtype: set() for playtype in MARKET_CODES}
            for name in ALL_HISTORY_LAYERS
        }
        self.all_grids: set[str] = set()
        self.anchor_of: dict[str, int] = {}
        #: 复审规则集与其母体的名义停售锚（没给复审母体=空）
        self.review_set: set[str] = set()
        self.review_anchors: dict[str, int] = {}
        self.evidence: dict[str, dict[str, int]] = {
            playtype: dict.fromkeys(_EVIDENCE_KEYS, 0) for playtype in MARKET_CODES
        }
        self.sale_days: set[date] = set()
        self.candidate_n = 0
        self.pairs_n = 0
        self.priced_pairs_n = 0
        self.tickets_n = 0
        self.by_eligibility: Counter[str] = Counter()
        self.problems: Counter[str] = Counter()
        self.faces: dict[str, tax.AfterTaxTotals] = {}
        self.saleable_with: dict[str, set[str]] = {}

    def add_evidence(self, part: Mapping[str, dict[str, int]]) -> None:
        """把一批的覆盖面计数累加进来。"""
        for playtype, counts in part.items():
            target = self.evidence[playtype]
            for key, value in counts.items():
                target[key] += value


def _history_batches(
    anchors: Mapping[str, int], review_stops: Mapping[str, int]
) -> list[tuple[str, list[str]]]:
    """
    按销售日年份分批（销售日不跨批，组票层的日组完整）。

    只在复审母体里、我方没有开球的官方 ID 也取行——它们不进我方各层，但复审
    规则集要按复审自己的锚算全，对账才完整。
    """
    by_year: dict[str, list[str]] = {}
    for match_id, anchor_ms in anchors.items():
        year = replay_clock.sale_day_of(anchor_ms).isoformat()[:4]
        by_year.setdefault(year, []).append(match_id)
    for match_id, stop_ms in review_stops.items():
        if match_id not in anchors:
            year = replay_clock.sale_day_of(stop_ms).isoformat()[:4]
            by_year.setdefault(year, []).append(match_id)
    return [(year, sorted(mids)) for year, mids in sorted(by_year.items())]


def _overlay_at(
    menu: AnchorMenu | None, anchor_ms: int, status_of: StatusResolver | None
) -> AnchorMenu | None:
    """单菜单的前向证据叠加（不给解析器=原样）。"""
    if menu is None or status_of is None:
        return menu
    return jc_menu.overlay_forward_status(menu, status_of(menu.match_id, anchor_ms))


def _run_history_day(  # noqa: PLR0913 单日输入（锚、候选、菜单、赛果、注额、政策、累加器）
    day: date,
    beat: int,
    candidates: list[str],
    beat_menus: Mapping[str, AnchorMenu],
    results: Mapping[str, ResultFacts],
    stake: float,
    policy: saleable.SalePolicy,
    acc: _HistoryAccumulator,
) -> None:
    """一个销售日的组票层：枚举两腿组合、整票同锚准入、按日归集税后账。"""
    acc.sale_days.add(day)
    acc.candidate_n += len(candidates)
    priced = [
        mid
        for mid in candidates
        if _priced(beat_menus.get(mid), TICKET_MARKET) is not None
    ]
    acc.pairs_n += len(candidates) * (len(candidates) - 1) // 2
    acc.priced_pairs_n += len(priced) * (len(priced) - 1) // 2
    handle = {mid: i for i, mid in enumerate(priced)}
    run = _DayRun(
        beat,
        day,
        {handle[mid]: beat_menus[mid] for mid in priced},
        {handle[mid]: facts for mid, facts in results.items() if mid in handle},
        stake,
        policy,
    )
    settled: dict[str, list[TicketSettlement]] = {}
    for a, b in combinations(range(len(priced)), 2):
        eligibility, problems, tickets = _pair_tickets(run, a, b)
        acc.by_eligibility[eligibility] += 1
        acc.problems.update(problems)
        acc.tickets_n += len(tickets)
        if eligibility == saleable.SALEABLE:
            acc.saleable_with.setdefault(priced[a], set()).add(priced[b])
            acc.saleable_with.setdefault(priced[b], set()).add(priced[a])
        for ticket_eligibility, ticket in tickets:
            if ticket_eligibility != saleable.KNOWN_UNSALEABLE:
                settled.setdefault(ticket_eligibility, []).append(ticket)
    # 逐日归集：计税组按销售日划分，当日票算完就折成账，不跨日攒票
    for eligibility, tickets in settled.items():
        part = tax.after_tax_totals(t.taxed_bet() for t in tickets)
        acc.faces[eligibility] = tax.merge_totals(
            [acc.faces.get(eligibility, tax.after_tax_totals([])), part]
        )


def _ticket_candidates(
    index: Mapping[str, jc_menu.SilverMatch], anchors: Mapping[str, int]
) -> dict[date, list[str]]:
    """组票候选（同窗口版 ``_candidates``）：有 HAD 行、开球距决策拍 ≥40 分钟。"""
    by_day: dict[date, list[str]] = {}
    for mid in sorted(anchors):
        info = index[mid]
        if TICKET_MARKET not in info.playtypes or info.kickoff_ms is None:
            continue
        day = replay_clock.sale_day_of(info.kickoff_ms)
        if info.kickoff_ms - decision_beat_ms(day) >= MIN_LEAD_MS:
            by_day.setdefault(day, []).append(mid)
    return by_day


def _run_history_tickets(
    candidates: Mapping[date, list[str]],
    events: Mapping[str, list[jc_menu.SilverEvent]],
    results: Mapping[str, ResultFacts],
    stake: float,
    policy: saleable.SalePolicy,
    status_of: StatusResolver | None,
    acc: _HistoryAccumulator,
) -> None:
    """一批的组票层：逐销售日，决策拍菜单从本批变价行直接构造。"""
    for day, mids in sorted(candidates.items()):
        beat = decision_beat_ms(day)
        beat_menus: dict[str, AnchorMenu] = {}
        for mid in mids:
            menu = _overlay_at(
                jc_menu.silver_menu_from_events(mid, events.get(mid, ()), beat),
                beat,
                status_of,
            )
            if menu is not None:
                beat_menus[mid] = menu
        _run_history_day(day, beat, mids, beat_menus, results, stake, policy, acc)


def all_history_funnel(  # noqa: PLR0913 审计面：各层输入分列注入
    duck_con: DuckCon,
    *,
    anchor_of: AnchorOf = replay_clock.sale_stop_ms,
    kickoffs: Mapping[str, int] | None = None,
    results: Mapping[str, ResultFacts] | None = None,
    stake: float = TICKET_STAKE,
    policy: saleable.SalePolicy = FUNNEL_POLICY,
    status_of: StatusResolver | None = None,
    review_stops: Mapping[str, int] | None = None,
    strict_ids: Collection[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> AllHistoryFunnel:
    """
    全历史逐级减量 + 组票层 + 与复审 69,559 的逐 ID 对账（纯读、分批）。

    各层按玩法计，``all_markets`` = 五玩法同时成立：

    - ``corpus`` 全语料：Silver 有该玩法行的官方 ID；
    - ``official_sold`` 官方销售：有 HAD 行；
    - ``priced_at_nominal_stop`` 名义停售锚前有价（源时钟；无开球的 ID 进
      ``excluded``）；
    - ``grid_complete`` 锚时网格完整——五玩法全格即复审「同官方 ID 五市全格」；
    - ``status_known`` / ``parlay_known`` 锚时销售态 / 过关许可已知：只有前向
      原文覆盖到的 ID 叠得上（``status_of``），其余保持未知——历史绝大多数 ID
      在这两层出局，那是数据缺口不是规则拒绝。

    ``review_stops`` 给复审规则母体（严格身份且复审口径有开球的官方 ID →
    名义停售锚）时另按复审原规则
    （:func:`goalx_backend.data.jc_menu.review_grids`，在同一批变价行上判定）
    算复审规则集并逐 ID 对账；``strict_ids`` 把「不在复审母体」拆成「非严格
    身份」与「复审口径无开球」。组票层同窗口版（同一销售日北京 19:00 决策拍、
    两腿各距开球 ≥40 分钟）。
    """
    index = jc_menu.silver_match_index(duck_con)
    if kickoffs:
        index = {
            mid: (
                replace(info, kickoff_ms=kickoffs[mid])
                if info.kickoff_ms is None and mid in kickoffs
                else info
            )
            for mid, info in index.items()
        }
    anchors = {
        mid: anchor_of(info.kickoff_ms)
        for mid, info in index.items()
        if info.kickoff_ms is not None
    }
    acc = _HistoryAccumulator()
    acc.anchor_of = dict(anchors)
    acc.review_anchors = dict(review_stops or {})
    # 前两层不依赖开球：无开球的 ID 也算进全语料与官方销售，只是进不了后面的层
    had_sold = {mid for mid, info in index.items() if TICKET_MARKET in info.playtypes}
    for playtype in MARKET_CODES:
        with_rows = {mid for mid, info in index.items() if playtype in info.playtypes}
        acc.members["corpus"][playtype] = with_rows
        acc.members["official_sold"][playtype] = with_rows & had_sold
    batches: list[str] = []
    for batch, mids in _history_batches(anchors, review_stops or {}):
        batches.append(batch)
        events = jc_menu.silver_events(duck_con, mids)
        if review_stops:
            # 复审规则集按复审自己的锚算全（含我方没有开球的 ID），对账才完整
            acc.review_set.update(
                mid
                for mid in mids
                if mid in review_stops
                and jc_menu.review_grids(events.get(mid, ()), review_stops[mid])
                == frozenset(MARKET_CODES)
            )
        ours = [mid for mid in mids if mid in anchors]
        menus = {
            mid: _overlay_at(
                jc_menu.silver_menu_from_events(mid, events.get(mid, ()), anchors[mid]),
                anchors[mid],
                status_of,
            )
            for mid in ours
        }
        priced = _run_history_layers(index, ours, menus, acc)
        acc.add_evidence(_status_evidence(menus, priced))
        _run_history_tickets(
            _ticket_candidates(index, {mid: anchors[mid] for mid in ours}),
            events,
            results or {},
            stake,
            policy,
            status_of,
            acc,
        )
        if progress is not None:
            progress(batch)
    return _finish_history(
        index,
        acc,
        tuple(batches),
        {"kickoff_unknown": len(index) - len(anchors)},
        review_stops,
        strict_ids,
    )


def _run_history_layers(
    index: Mapping[str, jc_menu.SilverMatch],
    mids: list[str],
    menus: Mapping[str, AnchorMenu | None],
    acc: _HistoryAccumulator,
) -> dict[str, set[str]]:
    """一批的后四层（有价/网格/状态已知/过关已知；累进 ``acc``）；返回本批有价集。"""
    sold = acc.members["official_sold"]
    priced: dict[str, set[str]] = {}
    for playtype in MARKET_CODES:
        priced[playtype] = {
            mid
            for mid in mids
            if mid in sold[playtype] and _priced(menus[mid], playtype) is not None
        }
        acc.members["priced_at_nominal_stop"][playtype] |= priced[playtype]
        complete = {mid for mid in priced[playtype] if _complete(menus[mid], playtype)}
        acc.members["grid_complete"][playtype] |= complete
        for mid in complete:
            menu = menus[mid]
            block = menu.market(playtype) if menu is not None else None
            if block is None:
                continue
            if block.sale_state is not None:
                acc.members["status_known"][playtype].add(mid)
            if block.parlay_eligible is not None:
                acc.members["parlay_known"][playtype].add(mid)
    for mid in priced[TICKET_MARKET]:
        if all(mid in acc.members["grid_complete"][p] for p in MARKET_CODES):
            acc.all_grids.add(mid)
    return priced


def _finish_history(
    index: Mapping[str, jc_menu.SilverMatch],
    acc: _HistoryAccumulator,
    batches: tuple[str, ...],
    excluded: dict[str, int],
    review_stops: Mapping[str, int] | None,
    strict_ids: Collection[str] | None,
) -> AllHistoryFunnel:
    """收尾：拼各层、复审对账、逐 ID 台账。"""
    layers: list[FunnelLayer] = []
    parent: FunnelLayer | None = None
    for name in ALL_HISTORY_LAYERS:
        layer = _layer(name, parent, acc.members[name])
        layers.append(layer)
        parent = layer
    tickets = TicketLayer(
        sale_days_n=len(acc.sale_days),
        candidate_matches_n=acc.candidate_n,
        pairs_n=acc.pairs_n,
        priced_pairs_n=acc.priced_pairs_n,
        pairs_by_eligibility=dict(sorted(acc.by_eligibility.items())),
        tickets_n=acc.tickets_n,
        problem_counts=dict(sorted(acc.problems.items())),
        faces={
            eligibility: acc.faces.get(eligibility, tax.after_tax_totals([]))
            for eligibility in (saleable.SALEABLE, saleable.UNKNOWN)
        },
    )
    review_set = acc.review_set
    only_ours = sorted(acc.all_grids - review_set)
    only_review = sorted(review_set - acc.all_grids)
    reasons: Counter[str] = Counter()
    diff_reason: dict[str, str] = {}
    if review_stops:
        for mid in only_ours:
            if strict_ids is not None and mid not in strict_ids:
                reason = "not_strict_identity"
            elif mid not in review_stops:
                reason = "review_kickoff_unknown"
            else:
                reason = "grid_rule_or_anchor"
            reasons[reason] += 1
            diff_reason[mid] = reason
        for mid in only_review:
            reason = (
                "kickoff_unknown" if mid not in acc.anchor_of else "grid_rule_or_anchor"
            )
            reasons[reason] += 1
            diff_reason[mid] = reason
    review = ReviewReconciliation(
        review_population_n=len(review_stops) if review_stops else 0,
        review_five_surface_n=len(review_set),
        ours_five_surface_n=len(acc.all_grids),
        both_n=len(acc.all_grids & review_set),
        only_ours=tuple(only_ours) if review_stops else (),
        only_review=tuple(only_review) if review_stops else (),
        reasons=dict(sorted(reasons.items())),
    )
    members = acc.members
    ledger = tuple(
        {
            "match_id": mid,
            "kickoff_ms": info.kickoff_ms,
            "anchor_ms": acc.anchor_of.get(mid),
            "official_sold": TICKET_MARKET in info.playtypes,
            "priced": {
                p: mid in members["priced_at_nominal_stop"][p]
                for p in MARKET_CODES
                if mid in members["priced_at_nominal_stop"][p]
                or mid in members["official_sold"][p]
            },
            "grid_complete": {
                p: mid in members["grid_complete"][p]
                for p in MARKET_CODES
                if mid in members["priced_at_nominal_stop"][p]
            },
            "five_surface": mid in acc.all_grids,
            "status_known": {
                p: True for p in MARKET_CODES if mid in members["status_known"][p]
            },
            "parlay_known": {
                p: True for p in MARKET_CODES if mid in members["parlay_known"][p]
            },
            "in_review_set": mid in review_set,
            "review_anchor_ms": acc.review_anchors.get(mid),
            "diff_reason": diff_reason.get(mid),
            "saleable_with": sorted(acc.saleable_with.get(mid, ())),
        }
        for mid, info in sorted(index.items())
    )
    return AllHistoryFunnel(
        batches=batches,
        excluded=excluded,
        layers=tuple(layers),
        status_evidence=acc.evidence,
        tickets=tickets,
        review=review,
        ledger=ledger,
    )
