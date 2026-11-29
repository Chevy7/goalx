"""
同锚菜单重建（只读）：一个决策锚上，官方在售菜单里某场比赛各玩法的挂单。

两条互不相通的管线在此汇成同一个 :class:`AnchorMenu`（时间一律 epoch ms）：

- **前向**（运行库 + 原文归档）:func:`menu_at_anchor`——按 ``observed_at <= 锚``
  从新到旧回放 ``getMatchCalculatorV1.qry`` 原文，取**第一份含该场的抓取**作
  锚时挂单；继续向旧走，价格/盘线逐值不变的抓取计为该挂单的未变价确认链
  （``odds_snapshots`` 自然键去重后，盘上连不出的那一半）；晚于挂单的首份
  不含该场/该玩法块的抓取给出停售证据区间 ``[last_seen_at, gone_seen_at)``。
  计算器端点只列在售场，**从列表消失是唯一停售信号**——消失发生在锚前，
  该玩法在锚时即记 ``stopped``。
- **历史**（Silver ``jc_sp_change_event``）:func:`menu_at_anchor_silver`——
  按源时钟取锚前各 (playtype, outcome, goal_line) 的最新变价。Silver 丢弃
  同值心跳，**没有未变价确认**，``confirmations`` 恒 0；``observed_at <= 锚``
  是否成立单列 ``locally_visible``（历史回填一般为 False）。

玩法级销售证据（过关许可 ``parlay_eligible``、玩法状态 ``pool_status``、过关公式
``parlay_formulas``）只在前向原文里有（``poolList`` / ``allUpList``，字段语义见
:data:`goalx_backend.data.jc_calculator` 模块说明），与价链**各自独立**按链确认：
开关变了的更旧抓取只截断开关链，价未变的确认照算；坏证据（哈希不符/原文缺失/
不可解析）两条链一起截断，不无声越过；锚前从在售列表消失即停售——停售的玩法
不可能过关，``parlay_eligible`` 记 False 而不是未知。历史 Silver 菜单没有这些
证据（恒 None）。
表 SQL 归属（ADR-0008）：quote_observations/match_codes/sale_statuses 经
data/fixtures 读口；jc_sp_change_event 归本包。
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import jc_calculator, observations
from goalx_backend.markets import (
    CRS_SELECTIONS,
    HAFU_SELECTIONS,
    SELECTIONS,
    TTG_SELECTIONS,
)

#: 计算器端点（quote_observations.endpoint 字面值，同 sporttery 采集写入）
CALC_ENDPOINT = "getMatchCalculatorV1.qry"
SOURCE_FORWARD = "forward"
SOURCE_SILVER = "silver"

#: ``menu_at_anchor`` 返回 None 的两种原因（调用方区分「无码」与「锚前无挂单」）
REASON_NO_MATCH_CODE = "no_jingcai_match_code"
REASON_NO_LISTING = "no_listing_at_or_before_anchor"

#: 回放时跳过一份抓取的原因（AnchorMenu.skipped 的键）
SKIP_RAW_MISSING = "raw_missing"
SKIP_UNREADABLE = "unreadable"
SKIP_HASH_MISMATCH = "hash_mismatch"
SKIP_PARSE_ERROR = "parse_error"

#: 锚时网格完整的判据：选项码取 ``jc_calculator.parse_matches`` 的规范码
#: （crs 精确比分 ``H:A``、其他档 ``h_other``/``d_other``/``a_other``），
#: 集合单源在 markets；hhad 另须带整数盘线。
GRID_SELECTIONS: dict[str, frozenset[str]] = {
    "had": frozenset(SELECTIONS),
    "hhad": frozenset(SELECTIONS),
    "ttg": frozenset(TTG_SELECTIONS),
    "crs": frozenset(CRS_SELECTIONS),
    "hafu": frozenset(HAFU_SELECTIONS),
}

_CHAIN_SCAN_LIMIT = 2_000  # 向旧回扫上限（5 分钟拍距 ≈ 7 天，远超一个销售窗）
_GONE_SCAN_LIMIT = 500  # 向新找停售证据的上限（≈ 41 小时 @5 分钟拍距）
_MIN_VALID_ODDS = 1.0

DuckCon = duckdb.DuckDBPyConnection


def iso_to_ms(value: str) -> int:
    """运行库 ISO 时刻串 → epoch ms（naive 按 UTC 解释）。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


@dataclass(frozen=True)
class MarketMenu:
    """锚时一个玩法的挂单投影（两源同形）。"""

    market_code: str
    prices: dict[str, float]
    goal_line: float | None
    sale_state: str | None
    single_eligible: bool | None
    parlay_eligible: bool | None
    #: 本机最近一次看到该报价的时刻（前向=锚时挂单的 observed_at，恒 ≤ 锚）
    last_seen_at: int | None
    #: 源时钟末次变价时刻（价龄 = 锚 − published_at）
    published_at: int | None
    confirmations: int
    confirmed_from: int | None
    content_hashes: tuple[str, ...]
    #: 晚于挂单、首份不含该场/该玩法块的抓取时刻（区间上界，开）
    gone_seen_at: int | None
    #: sale_statuses 显式 stopped 行的时刻（锚前最近一条；无=None）
    stopped_seen_at: int | None
    locally_visible: bool
    #: 逐次确认的引用 (observation_id, 看到时刻 ms, 原文 sha256)——不去重，
    #: 每条都能回到 quote_observations 行与原文独立复核
    confirmation_refs: tuple[tuple[int, int, str], ...] = ()
    #: 逐选项未变价确认：选项 → 确认次数 / 最早仍为锚时价的看到时刻 ms。
    #: 别的选项变价只截断它自己，未变价的选项继续向旧数
    selection_confirmations: dict[str, int] = field(default_factory=dict)
    selection_confirmed_from: dict[str, int] = field(default_factory=dict)
    #: 玩法状态（原文 ``poolList.poolStatus``；无开关证据=None）
    pool_status: str | None = None
    #: 过关许可的同锚确认链（与价链独立）：``parlay_eligible`` 为 True 时才有——
    #: 确认次数（含挂单）/ 最早仍看到可过关的时刻 / 逐次引用；开关关着或未知=0
    parlay_confirmations: int = 0
    parlay_confirmed_from: int | None = None
    parlay_confirmation_refs: tuple[tuple[int, int, str], ...] = ()


@dataclass(frozen=True)
class AnchorMenu:
    """一个锚上某场比赛的菜单（两源同形；``source`` 区分前向/历史）。"""

    source: str
    anchor_ms: int
    #: 官方 matchId（两源共同键）
    match_id: str
    fixture_id: int | None
    kickoff_ms: int | None
    business_date: str | None
    markets: dict[str, MarketMenu]
    #: 前向回放跳过的抓取计数（SKIP_* → 条数）；历史恒空
    skipped: dict[str, int] = field(default_factory=dict)
    #: 过关公式证据：挂单那份原文的 ``allUpList``（玩法 → 允许的公式）；
    #: 历史或原文无此字段=None（没有公式证据）
    parlay_formulas: dict[str, frozenset[str]] | None = None

    def market(self, market_code: str) -> MarketMenu | None:
        """该玩法的锚时挂单（锚时无此玩法=None）。"""
        return self.markets.get(market_code)

    def grid_complete(self, market_code: str) -> bool:
        """
        锚时网格是否完整。

        HAD 3 选项、HHAD 3 选项带整数盘线、TTG 8、CRS 31、HAFU 9。
        """
        market = self.markets.get(market_code)
        expected = GRID_SELECTIONS.get(market_code)
        if market is None or expected is None or not expected <= set(market.prices):
            return False
        if market_code == "hhad":
            line = market.goal_line
            return line is not None and float(line).is_integer()
        return True


# ---- 前向：原文回放 ----


@dataclass(frozen=True)
class _Capture:
    """一份校验通过、已解析的抓取。"""

    observed_ms: int
    sha: str
    matches: dict[str, jc_calculator.ParsedMatch]
    observation_id: int = 0
    #: payload 级过关公式（``allUpList``）；原文无此字段=None
    parlay_formulas: dict[str, frozenset[str]] | None = None


#: 一次确认的引用：(observation_id, 看到时刻 ms, 原文 sha256)
type _Ref = tuple[int, int, str]


type _Signature = tuple[tuple[tuple[str, float], ...], float | None]


def _parlay_of(parsed: jc_calculator.ParsedMatch, code: str) -> bool | None:
    """该抓取里该玩法的过关开关；无 poolList 记录=None。"""
    switches = parsed.pool_switches.get(code)
    return None if switches is None else switches.all_up


@dataclass
class _Chain:
    """一个玩法自锚时挂单向旧的未变价确认链。"""

    signature: _Signature
    prices: dict[str, float]
    goal_line: float | None
    published_ms: int
    confirmed_from: int
    hashes: list[str]
    confirmations: int = 1
    closed: bool = False
    #: 逐次确认引用（不去重）
    refs: list[_Ref] = field(default_factory=list)
    #: 逐选项链：选项 → 引用列表；某选项在后续抓取里变价即从 open 里移除
    selection_refs: dict[str, list[_Ref]] = field(default_factory=dict)
    open_selections: set[str] = field(default_factory=set)
    #: 玩法级开关（挂单那份原文的 poolList）：过关 / 单关 / 玩法状态；无记录=None
    parlay: bool | None = None
    single: bool | None = None
    pool_status: str | None = None
    #: 过关许可确认链（与价链独立）：挂单开关为「可过关」才起链——逐次仍看到
    #: 可过关的引用；更旧抓取里开关关了/缺了即截断（``switch_closed``）
    switch_refs: list[_Ref] = field(default_factory=list)
    switch_closed: bool = False


def _line_of(quote: jc_calculator.MarketQuote) -> float | None:
    """盘线串（``"+1"``）→ float；缺/坏值 None。"""
    if quote.goal_line is None:
        return None
    try:
        return float(str(quote.goal_line))
    except ValueError:
        return None


def _signature(quote: jc_calculator.MarketQuote) -> _Signature:
    """挂单身份 = 全部选项价 + 盘线（逐值相等才算同价）。"""
    return (tuple(sorted(quote.prices.items())), _line_of(quote))


def _load_capture(raw_root: Path, row: sqlite3.Row) -> _Capture | str:
    """读一份抓取原文并解析；返回跳过原因串时该抓取不构成任何证据。"""
    ref = str(row["raw_ref"]) if row["raw_ref"] is not None else None
    if ref is None:
        return SKIP_RAW_MISSING
    ref_path = Path(ref)
    if ref_path.is_absolute() or ".." in ref_path.parts:
        return SKIP_UNREADABLE
    try:
        raw = observations.read_raw(raw_root, ref)
    except (OSError, EOFError, zlib.error):
        return SKIP_UNREADABLE
    sha = str(row["raw_sha256"])
    if observations.sha256_hex(raw) != sha:
        return SKIP_HASH_MISMATCH
    try:
        payload = json.loads(raw)
        matches = jc_calculator.parse_matches(payload)
        parlay_formulas = jc_calculator.parse_parlay_formulas(payload)
    except (ValueError, KeyError, TypeError, AttributeError):
        return SKIP_PARSE_ERROR
    return _Capture(
        observed_ms=iso_to_ms(str(row["observed_at"])),
        sha=sha,
        matches={m.source_match_id: m for m in matches},
        observation_id=int(row["id"]),
        parlay_formulas=parlay_formulas,
    )


@dataclass
class _Replay:
    """一场比赛的锚时回放状态（挂单、确认链、停售证据、跳过计数）。"""

    #: 该场挂过的全部官方编号（最晚销售日在前）——改期重挂/双挂时不止一个
    match_ids: tuple[str, ...]
    anchor_ms: int
    #: 测量时点（None=不设）：晚于它的抓取与销售状态行不是证据
    as_of_ms: int | None = None
    skipped: dict[str, int] = field(default_factory=dict)
    listing: jc_calculator.ParsedMatch | None = None
    #: 锚时挂单所用的官方编号
    listing_id: str = ""
    listing_ms: int = 0

    @property
    def seen_until_ms(self) -> int:
        """证据截止时刻 = min(锚, 测量时点)。"""
        if self.as_of_ms is None:
            return self.anchor_ms
        return min(self.anchor_ms, self.as_of_ms)

    #: 锚前晚于挂单、不含该场的抓取（挂单找到前遇到的都属此类）
    absent_newer: list[int] = field(default_factory=list)
    chains: dict[str, _Chain] = field(default_factory=dict)
    gone: dict[str, int] = field(default_factory=dict)
    #: 锚时挂单那份原文的过关公式（payload 级，整份共用）
    parlay_formulas: dict[str, frozenset[str]] | None = None

    def captures(
        self, raw_root: Path, rows: Iterable[sqlite3.Row]
    ) -> Iterator[_Capture]:
        """
        逐份装载观测行；跳过的按原因计数。

        挂单已开且在向旧数确认链时遇到跳过的抓取（哈希不符/原文缺失/不可解析）
        ——那段时间的状态未知，链在此截断：跳过的抓取不构成证据，也不能被无声越过。
        """
        for row in rows:
            loaded = _load_capture(raw_root, row)
            if isinstance(loaded, str):
                self.skipped[loaded] = self.skipped.get(loaded, 0) + 1
                if self.listing is not None:
                    self._close_all()
                continue
            yield loaded

    def walk_back(
        self, conn: sqlite3.Connection, raw_root: Path
    ) -> jc_calculator.ParsedMatch | None:
        """
        从新到旧：先找锚时挂单，再把同价抓取累进确认链（价变/缺席即截断）。

        返回锚时挂单（锚前无含该场的抓取=None）。
        """
        rows = fx_store.observations_asof(
            conn,
            self.seen_until_ms,
            source="sporttery",
            endpoint=CALC_ENDPOINT,
            limit=_CHAIN_SCAN_LIMIT,
        )
        for capture in self.captures(raw_root, rows):
            found = self._listed(capture)
            if self.listing is None:
                if found is None:
                    self.absent_newer.append(capture.observed_ms)
                else:
                    self._open_listing(found, capture)
                continue
            if found is None or found != self.listing_id:
                self._close_all()  # 该编号此刻不在列表（缺席或已换号）→ 链断
            else:
                self._extend(capture)
            if self._all_closed():
                break
        return self.listing

    def _listed(self, capture: _Capture) -> str | None:
        """该抓取里本场挂在哪个官方编号下（多编号并存取最晚销售日的）。"""
        return next(
            (match_id for match_id in self.match_ids if match_id in capture.matches),
            None,
        )

    def _open_listing(self, match_id: str, capture: _Capture) -> None:
        parsed = capture.matches[match_id]
        self.listing = parsed
        self.listing_id = match_id
        self.listing_ms = capture.observed_ms
        self.parlay_formulas = capture.parlay_formulas
        for quote in parsed.markets:
            switches = parsed.pool_switches.get(quote.market_code)
            chain = _Chain(
                signature=_signature(quote),
                prices=dict(quote.prices),
                goal_line=_line_of(quote),
                published_ms=iso_to_ms(quote.captured_at),
                confirmed_from=capture.observed_ms,
                hashes=[capture.sha],
                refs=[(capture.observation_id, capture.observed_ms, capture.sha)],
                selection_refs={
                    key: [(capture.observation_id, capture.observed_ms, capture.sha)]
                    for key in quote.prices
                },
                open_selections=set(quote.prices),
                parlay=None if switches is None else switches.all_up,
                single=None if switches is None else switches.single,
                pool_status=None if switches is None else switches.status,
            )
            if chain.parlay is True:
                chain.switch_refs = [chain.refs[0]]  # 挂单本身是第一次确认
            else:
                chain.switch_closed = True  # 关着/未知：没有「可过关」确认可数
            self.chains[quote.market_code] = chain

    def _close_all(self) -> None:
        for chain in self.chains.values():
            chain.closed = True
            chain.switch_closed = True
            chain.open_selections.clear()

    def _extend(self, capture: _Capture) -> None:
        """
        一份仍含该场的抓取向旧推进确认链。

        玩法级：全部选项价与盘线逐值未变才推进（任一变价即截断）。选项级：
        仍是锚时价的选项各自推进，变价的只截断它自己。
        """
        found = self._listed(capture)
        if found is None:
            self._close_all()
            return
        parsed = capture.matches[found]
        quotes = {quote.market_code: quote for quote in parsed.markets}
        ref = (capture.observation_id, capture.observed_ms, capture.sha)
        for code, chain in self.chains.items():
            quote = quotes.get(code)
            if quote is None:
                self._close_all()
                return
            if not chain.closed:
                if _signature(quote) != chain.signature:
                    chain.closed = True
                else:
                    chain.confirmations += 1
                    chain.confirmed_from = capture.observed_ms
                    chain.hashes.append(capture.sha)
                    chain.refs.append(ref)
            if not chain.switch_closed:
                if _parlay_of(parsed, code) is True:
                    chain.switch_refs.append(ref)
                else:
                    chain.switch_closed = True
            for key in sorted(chain.open_selections):
                same = quote.prices.get(key) == chain.prices.get(key) and (
                    code != "hhad" or _line_of(quote) == chain.goal_line
                )
                if same:
                    chain.selection_refs[key].append(ref)
                else:
                    chain.open_selections.discard(key)

    def _all_closed(self) -> bool:
        return all(
            chain.closed and not chain.open_selections for chain in self.chains.values()
        )

    def walk_forward(self, conn: sqlite3.Connection, raw_root: Path) -> None:
        """
        停售证据：晚于挂单的首份不含该场/该玩法块的抓取。

        设了测量时点且不晚于锚时，锚后没有任何可见的抓取——不前向扫。
        """
        if self.absent_newer:
            self.gone = dict.fromkeys(self.chains, min(self.absent_newer))
            return
        if self.as_of_ms is not None and self.as_of_ms <= self.anchor_ms:
            return
        rows = fx_store.observations_after(
            conn,
            self.anchor_ms,
            source="sporttery",
            endpoint=CALC_ENDPOINT,
            limit=_GONE_SCAN_LIMIT,
        )
        for capture in self.captures(raw_root, rows):
            if self.as_of_ms is not None and capture.observed_ms > self.as_of_ms:
                break  # 测量时点之后的抓取不是证据
            found = self._listed(capture)
            listed: set[str] = (
                {q.market_code for q in capture.matches[found].markets}
                if found is not None
                else set()
            )
            for code in self.chains:
                if code not in self.gone and code not in listed:
                    self.gone[code] = capture.observed_ms
            if len(self.gone) == len(self.chains):
                break


def _single_of(row: sqlite3.Row | None) -> bool | None:
    if row is None or row["single_eligible"] is None:
        return None
    return bool(row["single_eligible"])


def _sale_evidence(
    conn: sqlite3.Connection, fixture_id: int, market_code: str, as_of: str
) -> tuple[str | None, bool | None, int | None, int | None]:
    """
    销售证据四元组：(销售态, 单关旗, 显式停售行时刻 ms, 玩法级行时刻 ms)。

    末项只在有玩法级行时给——调用方据此判断它比锚时挂单自身新还是旧。

    市场级行优先；比赛级 stopped 行（探针「消失即停售」）不被较旧的玩法行
    盖住——共享读 ``latest_sale_status_asof`` 会盖，这里单独取。
    """
    market_row = fx_store.latest_sale_status_asof(conn, fixture_id, market_code, as_of)
    match_row = fx_store.latest_match_sale_state_asof(conn, fixture_id, as_of)
    stopped = [
        iso_to_ms(str(row["observed_at"]))
        for row in (market_row, match_row)
        if row is not None and str(row["sale_state"]) == "stopped"
    ]
    market_ms = (
        iso_to_ms(str(market_row["observed_at"])) if market_row is not None else None
    )
    if stopped:
        return "stopped", _single_of(market_row), max(stopped), market_ms
    source = market_row if market_row is not None else match_row
    if source is None:
        return None, None, None, market_ms
    return str(source["sale_state"]), _single_of(market_row), None, market_ms


def _market_menu(
    conn: sqlite3.Connection,
    fixture_id: int,
    code: str,
    chain: _Chain,
    replay: _Replay,
    listing_state: str,
) -> MarketMenu:
    gone_at = replay.gone.get(code)
    state, single, stopped_at, market_ms = _sale_evidence(
        conn, fixture_id, code, fx_store.ms_to_iso(replay.seen_until_ms)
    )
    if gone_at is not None and gone_at <= replay.anchor_ms:
        state = "stopped"  # 锚前已从在售列表消失
    elif (
        listing_state == "not_on_sale"
        and state == "on_sale"
        and market_ms is not None
        and market_ms < replay.listing_ms
    ):
        # 锚时挂单自身显示未在售：比它旧的玩法级 on_sale 行盖不住（correctness V3，
        # 状态写入滞后于原文存档时的失效开放）
        state = "not_on_sale"
    final_state = state if state is not None else listing_state
    # 停售/未开售的玩法不可能过关：按已知不可过关记，不留给「未知」
    parlay = False if final_state in ("stopped", "not_on_sale") else chain.parlay
    # 单关开关取更新的那份证据：结构化玩法级行与挂单通常同出一拍；状态行写入
    # 滞后于原文（挂单更新）或根本没有行（v5 前的 hhad/hafu）时，用原文 poolList
    raw_newer = market_ms is None or market_ms < replay.listing_ms
    if raw_newer and chain.single is not None:
        single = chain.single
    return MarketMenu(
        market_code=code,
        prices=dict(chain.prices),
        goal_line=chain.goal_line,
        sale_state=final_state,
        # 结构化玩法级行优先（入库时同一份原文的解析结果）；没有行或行上为空
        # （v5 前的 hhad/hafu 行）时退回原文 poolList 的单关开关
        single_eligible=single if single is not None else chain.single,
        parlay_eligible=parlay,
        last_seen_at=replay.listing_ms,
        published_at=chain.published_ms,
        confirmations=chain.confirmations,
        confirmed_from=chain.confirmed_from,
        content_hashes=tuple(dict.fromkeys(chain.hashes)),
        confirmation_refs=tuple(chain.refs),
        selection_confirmations={
            key: len(refs) for key, refs in sorted(chain.selection_refs.items())
        },
        selection_confirmed_from={
            key: refs[-1][1] for key, refs in sorted(chain.selection_refs.items())
        },
        gone_seen_at=gone_at,
        stopped_seen_at=stopped_at,
        locally_visible=True,
        pool_status=chain.pool_status,
        parlay_confirmations=len(chain.switch_refs),
        parlay_confirmed_from=(chain.switch_refs[-1][1] if chain.switch_refs else None),
        parlay_confirmation_refs=tuple(chain.switch_refs),
    )


def menu_at_anchor(
    conn: sqlite3.Connection,
    raw_root: Path,
    fixture_id: int,
    anchor_ms: int,
    *,
    as_of_ms: int | None = None,
) -> AnchorMenu | None:
    """
    前向同锚菜单：回放原文抓取，重建 ``anchor_ms`` 时点该场的在售挂单。

    ``as_of_ms`` 是**测量时点**（缺省不设）：晚于它的抓取与销售状态行一概不是
    证据——同一份归档在别的时刻测量会得到不同的菜单（锚还没到、销售仍在
    进行时尤其如此）。名义锚 ``anchor_ms`` 不变，变的是截至测量时点能看到什么。
    复审冻结基线靠它复现（quant-data-repair 票 03 第三批 C3）。

    返回 None 的两种情形：场次无竞彩码（官方 matchId 缺，原因
    ``no_jingcai_match_code``）或锚时/之前没有任何含该场的抓取（原因
    ``no_listing_at_or_before_anchor``）。每份原文先校 sha256，不符/缺失/
    不可解析的抓取跳过并计入 ``skipped``——跳过的抓取不构成任何证据。

    回扫只看锚前最近的 ``_CHAIN_SCAN_LIMIT`` 份抓取（5 分钟拍距 ≈ 7 天，
    远超一个销售窗）：挂单比这还早的按「锚前无挂单」处理。
    """
    codes = fx_store.jingcai_codes_for_fixture(conn, fixture_id)
    match_ids = tuple(
        str(code["source_match_id"])
        for code in codes
        if code["source_match_id"] is not None
    )
    if not match_ids:
        return None
    replay = _Replay(match_ids=match_ids, anchor_ms=anchor_ms, as_of_ms=as_of_ms)
    listing = replay.walk_back(conn, raw_root)
    if listing is None:
        return None
    replay.walk_forward(conn, raw_root)
    code = {str(c["source_match_id"]): c for c in codes}[replay.listing_id]
    fixture = fx_store.get_fixture(conn, fixture_id)
    kickoff = fx_store.kickoff_to_utc(str(fixture["kickoff_utc"])) if fixture else None
    return AnchorMenu(
        source=SOURCE_FORWARD,
        anchor_ms=anchor_ms,
        match_id=replay.listing_id,
        fixture_id=fixture_id,
        kickoff_ms=int(kickoff.timestamp() * 1000) if kickoff else None,
        business_date=str(code["business_date"]),
        markets={
            code_: _market_menu(
                conn, fixture_id, code_, chain, replay, listing.sale_state
            )
            for code_, chain in replay.chains.items()
        },
        skipped=dict(replay.skipped),
        parlay_formulas=replay.parlay_formulas,
    )


# ---- 历史：Silver 源时钟 ----

#: Silver 长格式 outcome 码里 crs「其他」三档（源键 ``s-1sh`` 剥 s 前缀；
#: 与计算器端点的 ``s1sh`` 键不同——markets.CRS_KEYS 是历史端点键）
_SILVER_CRS_OTHER = {"-1sh": "h_other", "-1sd": "d_other", "-1sa": "a_other"}

_SILVER_EVENTS_SQL = """
    SELECT match_id, playtype, outcome, goal_line,
           epoch_ms(published_at), epoch_ms(observed_at), source_order,
           odds_h, odds_d, odds_a, sp, epoch_ms(kickoff)
    FROM jc_sp_change_event
    WHERE match_id IN (SELECT UNNEST(?))
"""


@dataclass(frozen=True)
class SilverEvent:
    """``jc_sp_change_event`` 一行（ms 口径；published_ms 缺=坏时间行）。"""

    match_id: str
    playtype: str
    outcome: str | None
    goal_line: float | None
    published_ms: int | None
    observed_ms: int | None
    source_order: int
    odds_h: float | None
    odds_d: float | None
    odds_a: float | None
    sp: float | None
    kickoff_ms: int | None


@dataclass(frozen=True)
class _Selected:
    """某 (playtype, outcome, goal_line) 在锚前的最新一行。"""

    playtype: str
    outcome: str | None
    goal_line: float | None
    published_ms: int
    observed_ms: int | None
    source_order: int
    odds_h: float | None
    odds_d: float | None
    odds_a: float | None
    sp: float | None


@dataclass(frozen=True)
class SilverMatch:
    """一个官方 ID 在 Silver 的索引事实（L1/L2 分层用）。"""

    kickoff_ms: int | None
    playtypes: frozenset[str]


def silver_events(
    duck_con: DuckCon, match_ids: Sequence[str]
) -> dict[str, list[SilverEvent]]:
    """指定官方 ID 的全部变价行（SQL 归本包；无 ID 即空）。"""
    ids = sorted(set(match_ids))
    if not ids:
        return {}
    out: dict[str, list[SilverEvent]] = {}
    for row in duck_con.execute(_SILVER_EVENTS_SQL, [ids]).fetchall():
        # 行形状随 _SILVER_EVENTS_SQL 的列序；epoch_ms 列即 BIGINT（None 保持）
        event = SilverEvent(
            match_id=str(row[0]),
            playtype=str(row[1]),
            outcome=None if row[2] is None else str(row[2]),
            goal_line=row[3],
            published_ms=row[4],
            observed_ms=row[5],
            source_order=int(row[6]),
            odds_h=row[7],
            odds_d=row[8],
            odds_a=row[9],
            sp=row[10],
            kickoff_ms=row[11],
        )
        out.setdefault(event.match_id, []).append(event)
    return out


def silver_match_index(duck_con: DuckCon) -> dict[str, SilverMatch]:
    """全语料索引：官方 ID → (开球 ms，有行的玩法集)；SQL 归本包。"""
    kickoffs: dict[str, int | None] = {}
    plays: dict[str, set[str]] = {}
    for match_id, playtype, kickoff in duck_con.execute(
        """
        SELECT match_id, playtype, max(epoch_ms(kickoff))
        FROM jc_sp_change_event
        GROUP BY match_id, playtype
        """
    ).fetchall():
        key = str(match_id)
        if kickoff is not None:  # 同场各玩法行的冗余列应同值；缺的开球不覆盖已知值
            kickoffs[key] = int(kickoff)
        plays.setdefault(key, set()).add(str(playtype))
    return {
        mid: SilverMatch(kickoff_ms=kickoffs.get(mid), playtypes=frozenset(plays[mid]))
        for mid in plays
    }


def _silver_selection(playtype: str, outcome: str | None) -> str | None:
    """Silver outcome 码 → 规范选项码（与 ``parse_matches`` 同码空间）。"""
    if playtype != "crs":
        return outcome  # ttg 0..7、hafu 双码原样
    if outcome in _SILVER_CRS_OTHER:
        return _SILVER_CRS_OTHER[outcome]
    if outcome is not None and "s" in outcome:
        home, away = outcome.split("s", 1)
        if home.isdigit() and away.isdigit():
            return f"{int(home)}:{int(away)}"
    return None


def _select_latest(events: Sequence[SilverEvent], anchor_ms: int) -> list[_Selected]:
    """按 (playtype, outcome, goal_line) 取源时钟锚前的最新一行。"""
    latest: dict[tuple[str, str | None, float | None], _Selected] = {}
    for event in events:
        if event.published_ms is None or event.published_ms > anchor_ms:
            continue
        key = (event.playtype, event.outcome, event.goal_line)
        current = latest.get(key)
        if current is not None and (current.published_ms, current.source_order) >= (
            event.published_ms,
            event.source_order,
        ):
            continue
        latest[key] = _Selected(
            playtype=event.playtype,
            outcome=event.outcome,
            goal_line=event.goal_line,
            published_ms=event.published_ms,
            observed_ms=event.observed_ms,
            source_order=event.source_order,
            odds_h=event.odds_h,
            odds_d=event.odds_d,
            odds_a=event.odds_a,
            sp=event.sp,
        )
    return list(latest.values())


def _prices_of(row: _Selected) -> dict[str, float]:
    """三向价（>1 才有效；缺/坏值的选项不进）。"""
    prices: dict[str, float] = {}
    for selection, odds in (("h", row.odds_h), ("d", row.odds_d), ("a", row.odds_a)):
        if odds is not None and odds > _MIN_VALID_ODDS:
            prices[selection] = odds
    return prices


def _silver_market(
    playtype: str, rows: Sequence[_Selected], anchor_ms: int
) -> MarketMenu:
    """一个玩法的锚时挂单（源时钟）；无有效价的选项不进 prices。"""
    goal_line: float | None = None
    if playtype in ("had", "hhad"):
        row = max(rows, key=lambda r: (r.published_ms, r.source_order))
        prices = _prices_of(row)
        goal_line = row.goal_line if playtype == "hhad" else None
    else:
        prices = {}
        for row in rows:
            selection = _silver_selection(playtype, row.outcome)
            if (
                selection is not None
                and row.sp is not None
                and row.sp > _MIN_VALID_ODDS
            ):
                prices[selection] = row.sp
    observed = [row.observed_ms for row in rows]
    return MarketMenu(
        market_code=playtype,
        prices=prices,
        goal_line=goal_line,
        sale_state=None,
        single_eligible=None,
        parlay_eligible=None,
        last_seen_at=max((o for o in observed if o is not None), default=None),
        published_at=max(row.published_ms for row in rows),
        confirmations=0,
        confirmed_from=None,
        content_hashes=(),
        gone_seen_at=None,
        stopped_seen_at=None,
        locally_visible=all(o is not None and o <= anchor_ms for o in observed),
    )


def _menu_from_silver(
    match_id: str,
    events: Sequence[SilverEvent],
    anchor_ms: int,
) -> AnchorMenu | None:
    selected = _select_latest(events, anchor_ms)
    if not selected:
        return None
    by_play: dict[str, list[_Selected]] = {}
    for row in selected:
        by_play.setdefault(row.playtype, []).append(row)
    kickoffs = [e.kickoff_ms for e in events if e.kickoff_ms is not None]
    return AnchorMenu(
        source=SOURCE_SILVER,
        anchor_ms=anchor_ms,
        match_id=match_id,
        fixture_id=None,
        kickoff_ms=max(kickoffs) if kickoffs else None,
        business_date=None,
        markets={
            playtype: _silver_market(playtype, rows, anchor_ms)
            for playtype, rows in sorted(by_play.items())
        },
    )


def silver_menus_at_anchors(
    duck_con: DuckCon, anchors: Mapping[str, int]
) -> dict[str, AnchorMenu | None]:
    """批量：官方 ID → 各自锚上的历史菜单（锚前无行/无该 ID 的键映到 None）。"""
    events = silver_events(duck_con, list(anchors))
    return {
        match_id: _menu_from_silver(match_id, events.get(match_id, ()), anchor_ms)
        for match_id, anchor_ms in sorted(anchors.items())
    }


def menu_at_anchor_silver(
    duck_con: DuckCon, match_id: str, anchor_ms: int
) -> AnchorMenu | None:
    """历史同锚菜单：``jc_sp_change_event`` 源时钟锚前最新变价（无行=None）。"""
    return silver_menus_at_anchors(duck_con, {match_id: anchor_ms}).get(match_id)
