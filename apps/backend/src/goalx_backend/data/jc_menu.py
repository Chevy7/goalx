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
证据（恒 None）；原文覆盖范围内的历史锚可由 :func:`overlay_forward_status` 叠加
前向证据，覆盖不到的保持未知。
表 SQL 归属（ADR-0008）：quote_observations/match_codes/sale_statuses 经
data/fixtures 读口；jc_sp_change_event 归本包。
"""

from __future__ import annotations

import json
import math
import sqlite3
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
SKIP_AMBIGUOUS_NATURAL_KEY = "ambiguous_natural_key"
SKIP_MISSING_SNAPSHOTS = "missing_snapshots"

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

#: 已解析抓取的进程内缓存条数。一场的回放要逐份读几百拍原文（不常变价的玩法
#: 链一直开着），同一锚上的相邻场次走的是同一段抓取——缓存后全量回放从
#: 每场约 1 秒降到只按不同原文付费。键=(原文根, 观测行 id, sha)，坏证据路径不入缓存。
_CAPTURE_CACHE_SIZE = 512
_capture_cache: OrderedDict[tuple[str, int, str], _Capture] = OrderedDict()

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
    """
    读一份抓取原文并解析；返回跳过原因串时该抓取不构成任何证据。

    解析结果按 (原文根, observation_id, sha256) 进程内缓存——缓存值只由这三者
    决定（sha 逐份校验过），坏证据路径不入缓存。
    """
    key = (str(raw_root), int(row["id"]), str(row["raw_sha256"]))
    cached = _capture_cache.get(key)
    if cached is not None:
        _capture_cache.move_to_end(key)
        return cached
    loaded = _parse_capture(raw_root, row)
    if isinstance(loaded, str):
        return loaded
    _capture_cache[key] = loaded
    while len(_capture_cache) > _CAPTURE_CACHE_SIZE:
        _capture_cache.popitem(last=False)
    return loaded


def _parse_capture(raw_root: Path, row: sqlite3.Row) -> _Capture | str:
    """校验并解析一份抓取原文（不碰缓存）。"""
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


def _confirmed_market_chain(
    snap_rows: Sequence[sqlite3.Row],
    *,
    obs_id: int,
    observed_ms: int,
    raw_sha: str,
    code: str,
    captured_at: str,
    switch_raw: Mapping[str, Any] | None,
) -> _Chain | str:
    """将同价钟快照行与开关装配为单拍确认链；自然键歧义时返回跳过原因。"""
    prices: dict[str, float] = {}
    goal_lines: set[float | None] = set()
    for srow in snap_rows:
        sel = str(srow["selection_code"])
        odds_val = float(srow["odds"])
        meta_raw = srow["meta"]
        gl_raw = json.loads(str(meta_raw)).get("goal_line") if meta_raw else None
        gl = float(str(gl_raw)) if gl_raw is not None else None
        if sel in prices and prices[sel] != odds_val:
            return SKIP_AMBIGUOUS_NATURAL_KEY
        if code == "hhad" and goal_lines and gl not in goal_lines:
            return SKIP_AMBIGUOUS_NATURAL_KEY
        prices[sel] = odds_val
        if code == "hhad":
            goal_lines.add(gl)
    goal_line = next(iter(goal_lines), None) if code == "hhad" else None
    parlay_sw = None if switch_raw is None else switch_raw.get("all_up")
    single_sw = None if switch_raw is None else switch_raw.get("single")
    pool_status = None if switch_raw is None else switch_raw.get("status")
    ref: _Ref = (obs_id, observed_ms, raw_sha)
    return _Chain(
        signature=(tuple(sorted(prices.items())), goal_line),
        prices=prices,
        goal_line=goal_line,
        published_ms=iso_to_ms(captured_at),
        confirmed_from=observed_ms,
        hashes=[raw_sha],
        confirmations=1,
        refs=[ref],
        selection_refs={key: [ref] for key in prices},
        open_selections=set(),
        parlay=None if parlay_sw is None else bool(parlay_sw),
        single=None if single_sw is None else bool(single_sw),
        pool_status=None if pool_status is None else str(pool_status),
        switch_refs=[ref] if parlay_sw is True else [],
        switch_closed=parlay_sw is not True,
    )


def latest_confirmation_asof(
    conn: sqlite3.Connection, fixture_id: int, as_of_ms: int
) -> int | None:
    """锚前最近一条对该场留有同拍确认关联的 ``observation_id``（不读原文）。"""
    row = fx_store.latest_confirmation_asof(
        conn, fixture_id, fx_store.ms_to_iso(as_of_ms)
    )
    return None if row is None else int(row["observation_id"])


def confirmed_menu(
    conn: sqlite3.Connection, observation_id: int, fixture_id: int
) -> AnchorMenu | None:
    """由同拍确认关联连出该观测的完整菜单（不触碰 raw 原文；歧义 fail-closed）。"""
    row = fx_store.quote_confirmation(conn, observation_id, fixture_id)
    if row is None:
        return None
    obs_id = int(row["observation_id"])
    match_id = str(row["match_id"])
    business_date = str(row["business_date"])
    listing_state = str(row["sale_state"])
    blocks: dict[str, str] = json.loads(str(row["blocks"]))
    switches_raw: dict[str, dict[str, Any]] = (
        json.loads(str(row["switches"])) if row["switches"] is not None else {}
    )
    formulas_sha = (
        str(row["formulas_sha256"]) if row["formulas_sha256"] is not None else None
    )
    observed_ms = iso_to_ms(str(row["observed_at"]))
    raw_sha = str(row["raw_sha256"])
    parlay_formulas: dict[str, frozenset[str]] | None = None
    if formulas_sha is not None:
        table = fx_store.parlay_formulas_table(conn, formulas_sha)
        if table is not None:
            parlay_formulas = {code: frozenset(names) for code, names in table.items()}
    fixture = fx_store.get_fixture(conn, fixture_id)
    kickoff = fx_store.kickoff_to_utc(str(fixture["kickoff_utc"])) if fixture else None
    replay = _Replay(
        match_ids=(match_id,),
        anchor_ms=observed_ms,
        as_of_ms=observed_ms,
        listing_id=match_id,
        listing_ms=observed_ms,
    )
    markets: dict[str, MarketMenu] = {}
    skipped: dict[str, int] = {}
    for code, captured_at in blocks.items():
        snap_rows = fx_store.snapshots_at_source_clock(
            conn, fixture_id, code, captured_at
        )
        if not snap_rows:
            skipped[SKIP_MISSING_SNAPSHOTS] = skipped.get(SKIP_MISSING_SNAPSHOTS, 0) + 1
            continue
        chain = _confirmed_market_chain(
            snap_rows,
            obs_id=obs_id,
            observed_ms=observed_ms,
            raw_sha=raw_sha,
            code=code,
            captured_at=captured_at,
            switch_raw=switches_raw.get(code),
        )
        if isinstance(chain, str):
            skipped[chain] = skipped.get(chain, 0) + 1
            continue
        markets[code] = _market_menu(
            conn, fixture_id, code, chain, replay, listing_state
        )
    return AnchorMenu(
        source=SOURCE_FORWARD,
        anchor_ms=observed_ms,
        match_id=match_id,
        fixture_id=fixture_id,
        kickoff_ms=int(kickoff.timestamp() * 1000) if kickoff else None,
        business_date=business_date,
        markets=markets,
        skipped=skipped,
        parlay_formulas=parlay_formulas,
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


def silver_menu_from_events(
    match_id: str,
    events: Sequence[SilverEvent],
    anchor_ms: int,
) -> AnchorMenu | None:
    """
    由该官方 ID 的全部变价行直接构造锚 ``anchor_ms`` 上的历史菜单（无行=None）。

    批量审计在同一批事件上取多个锚（名义停售锚、决策拍）的菜单时用它，免得
    每个锚回查一遍 Silver。
    """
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
        match_id: silver_menu_from_events(match_id, events.get(match_id, ()), anchor_ms)
        for match_id, anchor_ms in sorted(anchors.items())
    }


def menu_at_anchor_silver(
    duck_con: DuckCon, match_id: str, anchor_ms: int
) -> AnchorMenu | None:
    """历史同锚菜单：``jc_sp_change_event`` 源时钟锚前最新变价（无行=None）。"""
    return silver_menus_at_anchors(duck_con, {match_id: anchor_ms}).get(match_id)


#: 复审「同官方 ID 五市全格」规则里各玩法须有的有效选项数（had/hhad 一行带三价）
_REVIEW_GRID_SIZES: dict[str, int] = {
    "had": 1,
    "hhad": 1,
    "ttg": 8,
    "crs": 31,
    "hafu": 9,
}


def _price_ok(value: float | None) -> bool:
    """复审规则里的有效价：有限且 >1（NULL/NaN/≤1 都不算）。"""
    return value is not None and math.isfinite(value) and value > _MIN_VALID_ODDS


def _review_row_good(event: SilverEvent) -> bool:
    """复审规则里「这一行有效」：三向全有效（hhad 另须整数盘线）或 SP 有效。"""
    if event.playtype in ("had", "hhad"):
        if not (
            _price_ok(event.odds_h)
            and _price_ok(event.odds_d)
            and _price_ok(event.odds_a)
        ):
            return False
        if event.playtype == "had":
            return True
        line = event.goal_line
        return line is not None and math.isfinite(line) and math.trunc(line) == line
    return _price_ok(event.sp)


def review_grids(events: Sequence[SilverEvent], stop_ms: int) -> frozenset[str]:
    """
    复审规则下该官方 ID 在名义停售锚 ``stop_ms`` 上全格的玩法集。

    规则原样取自 identity-review-20261128/coverage-jc-history.py（复审「同官方
    ID 五市全格 69,559」的那条 SQL）：每个 (玩法, 选项) 取 ``published_at <= stop``
    里 (published_at, source_order) 最大的一行，**该行**有效才算这个选项有效；
    各玩法有效选项数齐全才是该玩法全格。与 :func:`_select_latest` 的「各选项取
    最新一行、价 >1 才进」同义，但判据逐字保留——对账出现差量时只能是母体
    （身份/开球）不同，不会是规则本身。
    """
    latest: dict[tuple[str, str | None], tuple[tuple[int, int], bool]] = {}
    for event in events:
        if event.published_ms is None or event.published_ms > stop_ms:
            continue
        key = (event.playtype, event.outcome)
        rank = (event.published_ms, event.source_order)
        current = latest.get(key)
        if current is not None and current[0] >= rank:
            continue
        latest[key] = (rank, _review_row_good(event))
    good_n: dict[str, int] = {}
    for (playtype, _outcome), (_rank, good) in latest.items():
        if good:
            good_n[playtype] = good_n.get(playtype, 0) + 1
    return frozenset(
        playtype
        for playtype, count in good_n.items()
        if count == _REVIEW_GRID_SIZES.get(playtype)
    )


# ---- 销售状态时间线（quant-data-repair 票 03 第三批 C2）----
# 历史销售状态只存在于归档原文里：jc_sp_change_event 只有价格，结构化的
# sale_statuses 行是入库时对同一份原文的解析结果。这里直接按原文回放，每个
# 状态都带 (observation_id, 观测时刻, sha256) 可回查。时间端点只能是本机观测
# 时刻——玩法级状态没有源时钟（poolList.updateDate/updateTime 归档全空）。


#: 在售（原文 sellStatus=1）
STATE_ON_SALE = "on_sale"
#: 列出但当前未开售（sellStatus=2：开售前 / 每日收市后）
STATE_NOT_ON_SALE = "not_on_sale"
#: 从在售列表消失——计算器端点只列在售与待售场，消失即停售
STATE_STOPPED = "stopped"
#: 场在列表里但没有该玩法的价块（该场不提供此玩法）
STATE_NOT_OFFERED = "not_offered"

#: 「停售」段保留的逐次观测条数：消失之后每一份抓取都是停售证据，留头几条即可
_ABSENT_KEEP = 3


@dataclass(frozen=True)
class SaleObservation:
    """一次抓取里看到的玩法级销售状态（原文即证据）。"""

    state: str
    observed_at: int
    observation_id: int
    raw_sha256: str
    #: 该抓取里本场挂在哪个官方编号下（停售=消失时为空串）
    match_id: str
    parlay_eligible: bool | None
    single_eligible: bool | None
    pool_status: str | None
    #: 玩法价块的源自报时刻（价钟，仅供参考）；玩法级状态没有源时钟
    price_updated_at: int | None


@dataclass(frozen=True)
class SaleSegment:
    """
    状态相同的连续观测并成的一段。

    段界=下一次看到不同状态（或坏证据空隙）的抓取时刻 ``next_seen_at``：状态
    变化发生在 ``(last_seen_at, next_seen_at]`` 之内。None=直到测量末尾仍是该状态。
    """

    state: str
    first_seen_at: int
    last_seen_at: int
    next_seen_at: int | None
    #: 逐次观测（停售段只留头几条，总数见 ``observation_count``）
    observations: tuple[SaleObservation, ...]
    observation_count: int
    parlay_eligible: bool | None
    single_eligible: bool | None


@dataclass(frozen=True)
class SaleTimeline:
    """一场一个玩法的销售状态时间线（按原文观测时刻排序）。"""

    fixture_id: int
    market_code: str
    match_id: str
    segments: tuple[SaleSegment, ...]
    #: 跳过的抓取计数（SKIP_* → 条数）
    skipped: dict[str, int]
    #: 坏证据空隙的时刻（见过该场之后）：那段状态未知，段在此断开
    gaps: tuple[int, ...]


def _observation(
    state: str,
    capture: _Capture,
    *,
    match_id: str,
    parsed: jc_calculator.ParsedMatch | None,
    market_code: str,
) -> SaleObservation:
    """把一次抓取里的状态折成一条观测（停售/未开售的玩法不可能过关）。"""
    switches = None if parsed is None else parsed.pool_switches.get(market_code)
    quote = (
        None
        if parsed is None
        else next((q for q in parsed.markets if q.market_code == market_code), None)
    )
    parlay = None if switches is None else switches.all_up
    if state in (STATE_STOPPED, STATE_NOT_ON_SALE):
        parlay = False
    return SaleObservation(
        state=state,
        observed_at=capture.observed_ms,
        observation_id=capture.observation_id,
        raw_sha256=capture.sha,
        match_id=match_id,
        parlay_eligible=parlay,
        single_eligible=None if switches is None else switches.single,
        pool_status=None if switches is None else switches.status,
        price_updated_at=(None if quote is None else iso_to_ms(quote.captured_at)),
    )


def _gap_between(last_seen_at: int, seen_at: int, gaps: Sequence[int]) -> bool:
    """两次观测之间是否隔着坏证据空隙。"""
    return any(last_seen_at < gap <= seen_at for gap in gaps)


def _segments_of(
    observations: Sequence[SaleObservation], gaps: Sequence[int]
) -> list[SaleSegment]:
    """
    逐次观测并段：状态变了或中间隔着坏证据空隙就另起一段。

    段的 ``next_seen_at``：止于两段之间最早的空隙（那段状态未知），没有空隙
    就是下一段的首见时刻。
    """
    out: list[SaleSegment] = []
    for seen in observations:
        if (
            out
            and out[-1].state == seen.state
            and not _gap_between(out[-1].last_seen_at, seen.observed_at, gaps)
        ):
            segment = out[-1]
            kept = list(segment.observations)
            if segment.state == STATE_STOPPED and len(kept) >= _ABSENT_KEEP:
                kept[-1] = seen  # 停售段：留头几条 + 最新一条
            else:
                kept.append(seen)
            out[-1] = replace(
                segment,
                last_seen_at=seen.observed_at,
                observations=tuple(kept),
                observation_count=segment.observation_count + 1,
            )
            continue
        if out:
            between = [
                gap for gap in gaps if out[-1].last_seen_at < gap <= seen.observed_at
            ]
            out[-1] = replace(
                out[-1], next_seen_at=min(between, default=seen.observed_at)
            )
        out.append(
            SaleSegment(
                state=seen.state,
                first_seen_at=seen.observed_at,
                last_seen_at=seen.observed_at,
                next_seen_at=None,
                observations=(seen,),
                observation_count=1,
                parlay_eligible=seen.parlay_eligible,
                single_eligible=seen.single_eligible,
            )
        )
    return out


def sale_timeline(
    conn: sqlite3.Connection,
    raw_root: Path,
    fixture_id: int,
    market_code: str,
    *,
    until_ms: int | None = None,
) -> SaleTimeline:
    """
    一场一个玩法的销售状态时间线（纯读；逐份回放计算器原文）。

    每份抓取给出一条观测：场在该抓取里且带该玩法价块 → 原文 ``sellStatus``
    （在售/未开售）与 ``poolList`` 开关；场在列表但没有该玩法 → ``not_offered``；
    见过之后从列表消失 → ``stopped``。还没见过该场的抓取不构成观测。
    坏证据（哈希不符/原文缺失/不可解析）在见过该场之后记为空隙——那段状态
    未知，段在此断开。``until_ms`` 是测量时点：晚于它的抓取不算。
    """
    codes = fx_store.jingcai_codes_for_fixture(conn, fixture_id)
    match_ids = tuple(
        str(code["source_match_id"])
        for code in codes
        if code["source_match_id"] is not None
    )
    skipped: dict[str, int] = {}
    gaps: list[int] = []
    observations: list[SaleObservation] = []
    match_id = ""
    listed = False
    rows = fx_store.observations_after(
        conn, 0, source="sporttery", endpoint=CALC_ENDPOINT
    )
    for row in rows:
        observed_ms = iso_to_ms(str(row["observed_at"]))
        if until_ms is not None and observed_ms > until_ms:
            break
        loaded = _load_capture(raw_root, row)
        if isinstance(loaded, str):
            skipped[loaded] = skipped.get(loaded, 0) + 1
            if listed:
                gaps.append(observed_ms)
            continue
        found = next((mid for mid in match_ids if mid in loaded.matches), None)
        if found is None:
            if not listed:
                continue
            observations.append(
                _observation(
                    STATE_STOPPED,
                    capture=loaded,
                    match_id="",
                    parsed=None,
                    market_code=market_code,
                )
            )
            continue
        listed = True
        match_id = found
        parsed = loaded.matches[found]
        has_market = any(q.market_code == market_code for q in parsed.markets)
        observations.append(
            _observation(
                parsed.sale_state if has_market else STATE_NOT_OFFERED,
                capture=loaded,
                match_id=found,
                parsed=parsed if has_market else None,
                market_code=market_code,
            )
        )
    return SaleTimeline(
        fixture_id=fixture_id,
        market_code=market_code,
        match_id=match_id,
        segments=tuple(_segments_of(observations, gaps)),
        skipped=skipped,
        gaps=tuple(gaps),
    )


def raw_coverage_summary(conn: sqlite3.Connection, raw_root: Path) -> dict[str, Any]:
    """
    归档原文的覆盖面：抓取数、去重原文数、首末观测时刻、涉及的比赛场次数。

    涉及场次=原文里出现过的官方编号能经 match_codes 对上的运行面场次（这些场
    的历史锚才有前向状态证据可叠）。
    """
    captures = 0
    shas: set[str] = set()
    first: int | None = None
    last: int | None = None
    match_ids: set[str] = set()
    rows = fx_store.observations_after(
        conn, 0, source="sporttery", endpoint=CALC_ENDPOINT
    )
    for row in rows:
        captures += 1
        shas.add(str(row["raw_sha256"]))
        observed_ms = iso_to_ms(str(row["observed_at"]))
        first = observed_ms if first is None else min(first, observed_ms)
        last = observed_ms if last is None else max(last, observed_ms)
        loaded = _load_capture(raw_root, row)
        if not isinstance(loaded, str):
            match_ids.update(loaded.matches)
    by_match_id = fx_store.jingcai_fixture_ids_by_match_id(conn)
    fixtures = {by_match_id[mid] for mid in match_ids if mid in by_match_id}
    return {
        "captures": captures,
        "distinct_payloads": len(shas),
        "first_observed_at": first,
        "last_observed_at": last,
        "fixtures_with_raw": len(fixtures),
    }


def overlay_forward_status(
    silver: AnchorMenu, forward: AnchorMenu | None
) -> AnchorMenu:
    """
    把前向原文的销售证据叠到历史 Silver 菜单上（价格与价钟不动）。

    两个菜单必须是同一个锚、同一场（官方编号一致）。逐玩法带入销售态、单关/
    过关开关、过关许可确认链、玩法状态、停售证据时刻与过关公式；只在 Silver
    有的玩法上叠——前向有而 Silver 没有的玩法不带价格进来。``forward`` 为 None
    （原文覆盖不到这个锚）或两菜单没有共同玩法时原样返回，那些未知保持未知。
    """
    if forward is None:
        return silver
    if forward.anchor_ms != silver.anchor_ms:
        raise ValueError("叠加的前向菜单必须与历史菜单是同一个锚")
    if forward.match_id != silver.match_id:
        raise ValueError("叠加的前向菜单必须与历史菜单是同一场")
    status_fields = (
        "sale_state",
        "single_eligible",
        "parlay_eligible",
        "pool_status",
        "parlay_confirmations",
        "parlay_confirmed_from",
        "parlay_confirmation_refs",
        "gone_seen_at",
        "stopped_seen_at",
    )
    markets = dict(silver.markets)
    overlaid = False
    for code, source in forward.markets.items():
        target = silver.markets.get(code)
        if target is None:
            continue
        markets[code] = replace(
            target, **{name: getattr(source, name) for name in status_fields}
        )
        overlaid = True
    if not overlaid:
        return silver
    return replace(silver, markets=markets, parlay_formulas=forward.parlay_formulas)
