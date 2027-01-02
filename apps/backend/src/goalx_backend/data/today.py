"""今日页读模型：竞彩 vs 欧洲共识对照（票 22/36；EV 偏差标记票 08 口径）。"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, NamedTuple

from loguru import logger
from pydantic import BaseModel, Field

from goalx_backend import odds_math as om
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence, sale_clock
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.data.selection import (
    CanonicalSelectionValuation as Priced,
)
from goalx_backend.data.selection import (
    Selection,
    Unpriced,
)
from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.markets import SELECTIONS

EV_FLAG_THRESHOLD = 0.05  # 今日页 EV 偏差标记阈值（票 08 report 口径）
MIN_BOOKS_FOR_CONSENSUS = 3  # books 少于该数标记样本不足
LOW_CONFIDENCE_FLAG = "low_confidence"  # 共识分母 <4 的低置信标记（票 39）
# 错价桶只读标注（misprice-bucket-display 票 01，2026-11-01 用户裁决）：
# 用户裁决的观察价段——主胜/客胜任一价含界落 [2.0,2.6] 即标（平局不计）。
# 出处注记（correctness F1）：十年回测发现的是特征桶族聚合效应（|t|
# 2.0-2.6，1-2pp 量级），本价段无直接回测，标注是攒前向读数的观察面；
# 只做展示不进决策面，前向读数攒够后再裁是否升级。
PRICE_BAND = (2.0, 2.6)
PRICE_BAND_FLAG = "price_band_2_0_2_6"


class SelectionTriple(BaseModel):
    """主/平/客三元组（赔率、概率或 EV）。"""

    h: float | None = None
    d: float | None = None
    a: float | None = None


class HadQuoteStatus(BaseModel):
    """
    今日行内嵌的 had 资格摘要（票 35 判定，票 36 消费）。

    票 08 五时钟（只记录展示，stale_source 判定仍只看调盘龄）：
    jc_source/jc_age=价格持续未变；jc_observed/_age=最近成功确认观测；
    sale_observed/_age=销售状态最近确认；eu_age=国际参考最近观测；
    pair_gap=两源配对时差。
    """

    as_of: str
    status: str  # valid | unknown | rejected
    reasons: list[str] = Field(default_factory=list)
    sale_state: str | None = None
    single_eligible: bool | None = None
    jc_source_updated_at: str | None = None
    jc_age_seconds: float | None = None
    jc_observed_at: str | None = None
    jc_observed_age_seconds: float | None = None
    sale_observed_at: str | None = None
    sale_age_seconds: float | None = None
    eu_age_seconds: float | None = None
    pair_gap_seconds: float | None = None
    eu_books: int = 0
    # 国际参考基准（批 3 主源职责）：srct=语料桥（corpus 唯一真值，空即空
    # 不回退）；legacy_odds_api=无链历史快照；None=两源皆无。双源异价时
    # 消费者据此知所示价在合格源T基准上
    eu_basis: Literal["srct", "legacy_odds_api"] | None = None


class StaleLineView(BaseModel):
    """陈盘信号（票 48 纯派生只读）：距上次调盘时长 + sharp 参考漂移。"""

    as_of: str
    jc_last_move: str
    minutes_since_move: int
    drift: float | None = None
    drift_selection: str | None = None
    sharp_ref: str | None = None


class HhadCrossLineView(BaseModel):
    """竞彩固定整数让球线（HHAD）与尖锐连续亚盘跨线视图（Ticket 16 / U2）。"""

    goal_line: float
    jc_odds: SelectionTriple
    sharp_ah_line: float | None = None
    sharp_anchor_tier: str | None = None
    cross_line_window: bool = False
    best_selection: str | None = None
    p_point: float | None = None
    sigma_p: float | None = None
    ev_lower: float | None = None
    ev_upper: float | None = None


class TrajectoryPointView(BaseModel):
    """24h 双线火花线单点（尖锐锚 vs 竞彩隐含概率）。"""

    t: str
    sharp_prob: float | None = None
    jc_prob: float | None = None


class EvIntervalView(BaseModel):
    """不确定度收缩区间 [EV_lower, EV_upper]（Rule U2 双层语义色防火墙权威源）。"""

    selection: str
    market_code: str
    ev_point: float
    ev_lower: float
    ev_upper: float
    sigma_p: float
    eligible: bool
    adverse_selection_trap: bool = False
    reject_reason: str | None = None


class SportteryVenueListing(BaseModel):
    """竞彩固定赔率挂牌摘要（MD-04 / M-1：无竞彩挂牌时整块为 None，禁伪造哨兵）。"""

    match_code: str
    business_date: str
    is_single: bool
    sale_stop_utc: str
    had_odds: SelectionTriple
    hhad_goal_line: float | None = None
    hhad_odds: SelectionTriple | None = None
    jc_updated_at: str | None = None


class PoolVenueListing(BaseModel):
    """传统足彩奖池挂牌摘要。"""

    game: Literal["ttt14", "pick9", "goals4", "htft6"]
    period: str
    slot_no: int


class PolymarketVenueSummary(BaseModel):
    """Polymarket 只读场域挂牌摘要（严格隔离非 90m_3way 语义）。"""

    market_count: int
    primary_semantics: str
    comparable_to_90m_had: bool
    best_outcome: Literal["h", "d", "a"] | None = None
    best_side_label: str | None = None
    vwap_500_price: float | None = None
    total_top5_depth_usdc: float = 0.0
    net_edge_500: float | None = None
    lag_seconds: float | None = None
    lag_status: str = "no_sharp_jump"
    observed_at: str | None = None


class MarketIdentifiabilitySummary(BaseModel):
    """五玩法可识别性布尔摘要（列表默认瘦身模式使用）。"""

    had: bool = False
    hhad: bool = False
    ttg: bool = False
    crs: bool = False
    hafu: bool = False


class GoalsMarketSummary(BaseModel):
    """进球相关玩法（ttg/crs/hafu）摘要统计（替代列表内展开全量明细）。"""

    priced_count: int = 0
    best_ev_lower: float | None = None
    best_market_code: Literal["ttg", "crs", "hafu"] | None = None
    best_selection_code: str | None = None
    unpriced_reason_counts: dict[str, int] = Field(default_factory=dict)


class TodayFixtureView(BaseModel):
    """场次列表页一行：受控赛程母体 + 类型化场域挂牌 + 尖锐公允锚（MD-04/07）。"""

    fixture_id: int
    match_code: str | None = None
    business_date: str
    competition: str
    tier: str
    competition_liquidity_tier: CompetitionLiquidityTier = "tier1"
    home_team: str
    away_team: str
    kickoff_utc: str
    is_single: bool = False
    joined: bool
    jc_odds: SelectionTriple
    jc_updated_at: str | None = None
    books: int = 0
    eu_prob: SelectionTriple | None = None
    fair_prob: SelectionTriple | None = None
    anchor_tier: (
        Literal["pinnacle", "crown_fallback", "sbobet_fallback", "soft_only", "none"]
        | None
    ) = None
    ev: SelectionTriple | None = None
    flags: list[str] = Field(default_factory=list)
    had_quote: HadQuoteStatus | None = None
    stale_line: StaleLineView | None = None
    hhad_cross_line: HhadCrossLineView | None = None
    valuations: list[Selection] = Field(default_factory=list)
    market_identifiability: MarketIdentifiabilitySummary | None = None
    goals_market_summary: GoalsMarketSummary | None = None
    ev_interval: EvIntervalView | None = None
    trajectory_24h: list[TrajectoryPointView] = Field(default_factory=list)
    trajectory_selection: Literal["h", "d", "a"] = "h"
    trajectory_market: Literal["had", "hhad"] = "had"
    lineup_value_drop_pct: float | None = None
    lineup_confirmed: bool = False
    adverse_selection_trap: bool = False
    sporttery_listing: SportteryVenueListing | None = None
    pool_listings: list[PoolVenueListing] = Field(default_factory=list)
    polymarket_listing: PolymarketVenueSummary | None = None
    home_goals: int | None = None
    away_goals: int | None = None
    half_home_goals: int | None = None
    half_away_goals: int | None = None
    result_void: bool | None = None


_GOALS_MARKETS: tuple[Literal["ttg", "crs", "hafu"], ...] = ("ttg", "crs", "hafu")
_LIST_MARKETS: frozenset[str] = frozenset({"had", "hhad"})


def _summarize_market_identifiability(
    valuations: list[Selection],
) -> MarketIdentifiabilitySummary:
    flags: dict[str, bool] = {
        "had": False,
        "hhad": False,
        "ttg": False,
        "crs": False,
        "hafu": False,
    }
    for v in valuations:
        mkt = v.market_code
        if mkt not in flags or flags[mkt]:
            continue
        if isinstance(v, Priced) or (
            isinstance(v, Unpriced) and "calibration_missing" in v.reasons
        ):
            flags[mkt] = True
    return MarketIdentifiabilitySummary(**flags)


def _summarize_goals_markets(valuations: list[Selection]) -> GoalsMarketSummary:
    priced_goals: list[Priced] = []
    reason_counts: Counter[str] = Counter()
    for v in valuations:
        if v.market_code not in _GOALS_MARKETS:
            continue
        if isinstance(v, Priced):
            priced_goals.append(v)
        elif isinstance(v, Unpriced):
            primary = v.reasons[-1] if v.reasons else "unknown"
            reason_counts[primary] += 1
    best = max(
        priced_goals,
        key=lambda item: (not item.reasons, item.ev_lower),
        default=None,
    )
    best_mkt: Literal["ttg", "crs", "hafu"] | None = None
    if best is not None:
        if best.market_code == "ttg":
            best_mkt = "ttg"
        elif best.market_code == "crs":
            best_mkt = "crs"
        elif best.market_code == "hafu":
            best_mkt = "hafu"
    return GoalsMarketSummary(
        priced_count=len(priced_goals),
        best_ev_lower=best.ev_lower if best is not None else None,
        best_market_code=best_mkt,
        best_selection_code=best.selection_code if best is not None else None,
        unpriced_reason_counts=dict(sorted(reason_counts.items())),
    )


def slim_today_valuations(
    rows: list[TodayFixtureView], *, include_all_markets: bool
) -> None:
    """Attach compact market summaries and optionally keep only `had`/`hhad` items."""
    for row in rows:
        full_vals = row.valuations
        if full_vals:
            row.market_identifiability = _summarize_market_identifiability(full_vals)
            row.goals_market_summary = _summarize_goals_markets(full_vals)
        else:
            row.market_identifiability = MarketIdentifiabilitySummary()
            row.goals_market_summary = GoalsMarketSummary()
        if not include_all_markets:
            row.valuations = [v for v in full_vals if v.market_code in _LIST_MARKETS]


def publications_watermark(conn: sqlite3.Connection) -> str:
    """Return a compact watermark across `build_publications`."""
    if not table_exists(conn, "build_publications"):
        return "missing"
    r = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(ran_at), '') "
        "FROM build_publications"
    ).fetchone()
    return f"bp:{r[0]}:{r[1]}:{r[2]}"


@dataclass(frozen=True, slots=True)
class LiveTodayCacheKey:
    """Composite-watermark key for real-time (`as_of is None`) `/fixtures/today`."""

    namespace: str
    target_date: str
    days: int
    window: str
    normalized_leagues: tuple[str, ...]
    include_all_markets: bool
    sporttery_snapshot_wm: str
    srct_shift_wm: str
    corpus_pub_gen: str
    identity_confirm_wm: str
    valuation_artifact_ver: str


@dataclass(slots=True)
class _InflightFlight:
    event: threading.Event
    error: BaseException | None = None


_LIVE_CACHE_MAXSIZE = 32
_LIVE_CACHE_SWR_BACKOFF_SECONDS = 15.0
_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_CACHE_ENTRIES: OrderedDict[
    LiveTodayCacheKey, tuple[float, list[TodayFixtureView]]
] = OrderedDict()
_LIVE_CACHE_INFLIGHT: dict[LiveTodayCacheKey, _InflightFlight] = {}
_LIVE_CACHE_SWR_INFLIGHT: dict[LiveTodayCacheKey, _InflightFlight] = {}
_LIVE_CACHE_SWR_BACKOFF_UNTIL: dict[LiveTodayCacheKey, float] = {}
_LIVE_CACHE_EPOCH: list[int] = [0]


def reset_live_today_cache() -> None:
    """Clear all cached live `/fixtures/today` snapshots."""
    with _LIVE_CACHE_LOCK:
        _LIVE_CACHE_EPOCH[0] += 1
        _LIVE_CACHE_ENTRIES.clear()
        _LIVE_CACHE_INFLIGHT.clear()
        _LIVE_CACHE_SWR_INFLIGHT.clear()
        _LIVE_CACHE_SWR_BACKOFF_UNTIL.clear()


def _live_cache_get_unlocked(
    key: LiveTodayCacheKey, ttl_seconds: float
) -> list[TodayFixtureView] | None:
    hit = _LIVE_CACHE_ENTRIES.get(key)
    if hit is None:
        return None
    created_at, stored = hit
    if (time.monotonic() - created_at) <= ttl_seconds:
        _LIVE_CACHE_ENTRIES.move_to_end(key)
        return [item.model_copy(deep=True) for item in stored]
    _LIVE_CACHE_ENTRIES.pop(key, None)
    return None


def _store_live_cache_entry_unlocked(
    key: LiveTodayCacheKey,
    frozen_copy: list[TodayFixtureView],
    epoch: int,
) -> None:
    if _LIVE_CACHE_EPOCH[0] != epoch:
        return
    _LIVE_CACHE_ENTRIES[key] = (time.monotonic(), frozen_copy)
    _LIVE_CACHE_SWR_BACKOFF_UNTIL.pop(key, None)
    _LIVE_CACHE_ENTRIES.move_to_end(key)
    while len(_LIVE_CACHE_ENTRIES) > _LIVE_CACHE_MAXSIZE:
        _LIVE_CACHE_ENTRIES.popitem(last=False)


def _run_swr_refresh(
    key: LiveTodayCacheKey,
    async_builder: Callable[[], list[TodayFixtureView]],
    flight: _InflightFlight,
    epoch: int,
) -> None:
    try:
        built = async_builder()
        frozen_copy = [item.model_copy(deep=True) for item in built]
        with _LIVE_CACHE_LOCK:
            _store_live_cache_entry_unlocked(key, frozen_copy, epoch)
    except Exception as exc:
        flight.error = exc
        with _LIVE_CACHE_LOCK:
            if _LIVE_CACHE_EPOCH[0] == epoch:
                _LIVE_CACHE_SWR_BACKOFF_UNTIL[key] = (
                    time.monotonic() + _LIVE_CACHE_SWR_BACKOFF_SECONDS
                )
        logger.warning("live today background refresh failed: {}", exc)
    finally:
        with _LIVE_CACHE_LOCK:
            if _LIVE_CACHE_SWR_INFLIGHT.get(key) is flight:
                _LIVE_CACHE_SWR_INFLIGHT.pop(key, None)
            flight.event.set()


def _maybe_start_swr_unlocked(
    key: LiveTodayCacheKey,
    async_builder: Callable[[], list[TodayFixtureView]],
    now: float,
) -> tuple[_InflightFlight, int] | None:
    if key in _LIVE_CACHE_SWR_INFLIGHT:
        return None
    if now < _LIVE_CACHE_SWR_BACKOFF_UNTIL.get(key, 0.0):
        return None
    flight = _InflightFlight(event=threading.Event())
    _LIVE_CACHE_SWR_INFLIGHT[key] = flight
    return flight, _LIVE_CACHE_EPOCH[0]


def _spawn_swr_refresh(
    key: LiveTodayCacheKey,
    async_builder: Callable[[], list[TodayFixtureView]],
    flight: _InflightFlight,
    epoch: int,
) -> None:
    try:
        threading.Thread(
            target=_run_swr_refresh,
            args=(key, async_builder, flight, epoch),
            name="goalx-today-swr",
            daemon=True,
        ).start()
    except BaseException as exc:
        with _LIVE_CACHE_LOCK:
            if _LIVE_CACHE_SWR_INFLIGHT.get(key) is flight:
                _LIVE_CACHE_SWR_INFLIGHT.pop(key, None)
            if _LIVE_CACHE_EPOCH[0] == epoch:
                _LIVE_CACHE_SWR_BACKOFF_UNTIL[key] = (
                    time.monotonic() + _LIVE_CACHE_SWR_BACKOFF_SECONDS
                )
            flight.event.set()
        logger.warning("live today background refresh thread start failed: {}", exc)


def _lookup_live_cache_unlocked(
    key: LiveTodayCacheKey,
    *,
    ttl_seconds: float,
    stale_ttl_seconds: float,
    async_builder: Callable[[], list[TodayFixtureView]] | None,
) -> tuple[
    list[TodayFixtureView] | None,
    list[TodayFixtureView] | None,
    tuple[_InflightFlight, int] | None,
]:
    hit = _LIVE_CACHE_ENTRIES.get(key)
    if hit is None:
        return None, None, None
    created_at, stored = hit
    now = time.monotonic()
    age = now - created_at
    if age <= ttl_seconds:
        _LIVE_CACHE_ENTRIES.move_to_end(key)
        return [item.model_copy(deep=True) for item in stored], None, None
    if (
        stale_ttl_seconds > 0.0
        and async_builder is not None
        and age <= (ttl_seconds + stale_ttl_seconds)
    ):
        _LIVE_CACHE_ENTRIES.move_to_end(key)
        return (
            None,
            [item.model_copy(deep=True) for item in stored],
            _maybe_start_swr_unlocked(key, async_builder, now),
        )
    _LIVE_CACHE_ENTRIES.pop(key, None)
    return None, None, None


def _acquire_sync_flight_unlocked(
    key: LiveTodayCacheKey,
) -> tuple[_InflightFlight, int, bool]:
    flight = _LIVE_CACHE_INFLIGHT.get(key)
    if flight is None:
        flight = _InflightFlight(event=threading.Event())
        _LIVE_CACHE_INFLIGHT[key] = flight
        return flight, _LIVE_CACHE_EPOCH[0], True
    return flight, _LIVE_CACHE_EPOCH[0], False


def _run_sync_leader(
    key: LiveTodayCacheKey,
    builder: Callable[[], list[TodayFixtureView]],
    flight: _InflightFlight,
    epoch: int,
) -> list[TodayFixtureView]:
    try:
        built = builder()
        frozen_copy = [item.model_copy(deep=True) for item in built]
        with _LIVE_CACHE_LOCK:
            _store_live_cache_entry_unlocked(key, frozen_copy, epoch)
        return [item.model_copy(deep=True) for item in frozen_copy]
    except BaseException as exc:
        flight.error = exc
        raise
    finally:
        with _LIVE_CACHE_LOCK:
            if _LIVE_CACHE_INFLIGHT.get(key) is flight:
                _LIVE_CACHE_INFLIGHT.pop(key, None)
            flight.event.set()


_WM_CACHE_MAXSIZE = 128
_WM_CACHE_LOCK = threading.Lock()
_WM_CACHE: OrderedDict[str, tuple[float, tuple[str, ...]]] = OrderedDict()


def cached_today_watermarks(
    namespace: str,
    builder: Callable[[], tuple[str, ...]],
    *,
    ttl_seconds: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, ...]:
    """5s monotonic micro-cache for live ``/api/v1/fixtures/today`` watermark probes."""
    now = clock()
    with _WM_CACHE_LOCK:
        entry = _WM_CACHE.get(namespace)
        if entry is not None and (now - entry[0]) < ttl_seconds:
            _WM_CACHE.move_to_end(namespace)
            return entry[1]
    values = builder()
    with _WM_CACHE_LOCK:
        _WM_CACHE[namespace] = (clock(), values)
        _WM_CACHE.move_to_end(namespace)
        while len(_WM_CACHE) > _WM_CACHE_MAXSIZE:
            _WM_CACHE.popitem(last=False)
    return values


def invalidate_today_watermarks() -> None:
    """Immediately drop cached ``/api/v1/fixtures/today`` watermark probes."""
    with _WM_CACHE_LOCK:
        _WM_CACHE.clear()


def cached_live_today_rows(
    key: LiveTodayCacheKey,
    builder: Callable[[], list[TodayFixtureView]],
    *,
    ttl_seconds: float = 30.0,
    stale_ttl_seconds: float = 0.0,
    async_builder: Callable[[], list[TodayFixtureView]] | None = None,
) -> list[TodayFixtureView]:
    """Thread-safe LRU snapshot cache with single-flight coalescing & same-key SWR."""
    while True:
        with _LIVE_CACHE_LOCK:
            fresh, stale_copy, swr_launch = _lookup_live_cache_unlocked(
                key,
                ttl_seconds=ttl_seconds,
                stale_ttl_seconds=stale_ttl_seconds,
                async_builder=async_builder,
            )
            if fresh is not None:
                return fresh
            if stale_copy is None:
                flight, epoch, is_leader = _acquire_sync_flight_unlocked(key)
        if stale_copy is not None:
            if swr_launch is not None and async_builder is not None:
                _spawn_swr_refresh(key, async_builder, swr_launch[0], swr_launch[1])
            return stale_copy
        if is_leader:
            return _run_sync_leader(key, builder, flight, epoch)
        if flight.event.wait(timeout=30.0) and flight.error is not None:
            raise flight.error
        with _LIVE_CACHE_LOCK:
            cached = _live_cache_get_unlocked(key, ttl_seconds)
            if cached is not None:
                return cached


class _VisibleResult(NamedTuple):
    home_goals: int | None = None
    away_goals: int | None = None
    half_home_goals: int | None = None
    half_away_goals: int | None = None
    result_void: bool | None = None


def _parse_utc_moment(raw: str) -> datetime | None:
    try:
        return quote_evidence.parse_ts(raw)
    except ValueError:
        return None


def _opt_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def visible_result_fields(fixture: sqlite3.Row, moment: str) -> _VisibleResult:
    """Project official `draw_results` strictly when visible at `moment` (PIT-safe)."""
    keys = set(fixture.keys())
    moment_dt = _parse_utc_moment(moment)
    kickoff_dt = fx_store.kickoff_to_utc(str(fixture["kickoff_utc"]))
    if (
        "result_void" not in keys
        or fixture["result_void"] is None
        or moment_dt is None
        or kickoff_dt is None
    ):
        return _VisibleResult()
    seen_raw = fixture["result_seen_at"] if "result_seen_at" in keys else None
    seen_dt = _parse_utc_moment(str(seen_raw)) if seen_raw is not None else None
    is_void = bool(fixture["result_void"])
    # Fail-closed PIT: unproven or post-cutoff receipt timestamps never expose results.
    if (
        seen_dt is None
        or seen_dt > moment_dt
        or (kickoff_dt > moment_dt and not is_void)
    ):
        return _VisibleResult()
    if is_void:
        return _VisibleResult(result_void=True)
    return _VisibleResult(
        home_goals=_opt_int(fixture["result_home_goals"]),
        away_goals=_opt_int(fixture["result_away_goals"]),
        half_home_goals=_opt_int(fixture["result_half_home_goals"]),
        half_away_goals=_opt_int(fixture["result_half_away_goals"]),
        result_void=False,
    )


def business_dates_from(start: str, days: int) -> list[str]:
    """从起始业务日向后展开 ``days`` 个日历日（票 wb-01：3 日窗口）。"""
    if days <= 1:
        return [start]
    begin = date.fromisoformat(start)
    return [(begin + timedelta(days=offset)).isoformat() for offset in range(days)]


def window_srct_sids_and_seasons(
    conn: sqlite3.Connection,
    business_date: str,
    *,
    days: int = 1,
    as_of_iso: str | None = None,
    include_unknown: bool = False,
) -> tuple[list[str], list[str]]:
    """Return confirmed ``(sids, seasons)`` in ``[business_date, +days)``."""
    fixtures = fx_store.fixtures_for_business_dates(
        conn, business_dates_from(business_date, days)
    )
    if not fixtures:
        return [], quote_evidence.candidate_seasons_for_kickoffs(
            (), as_of_iso=as_of_iso, include_unknown=include_unknown
        )
    fixture_ids = sorted({int(f["id"]) for f in fixtures})
    sids_set = set(mapping.srct_sids_for_fixtures(conn, fixture_ids).values())
    if as_of_iso is not None:
        resolver = mapping.confirmed_sid_resolver(conn, as_of=as_of_iso)
        for fid in fixture_ids:
            resolved = resolver(fid)
            if resolved:
                sids_set.add(resolved)
    seasons = quote_evidence.candidate_seasons_for_kickoffs(
        [str(f["kickoff_utc"]) for f in fixtures],
        as_of_iso=as_of_iso,
        include_unknown=include_unknown,
    )
    return sorted(sids_set), seasons


def _prefetch_window_eu_rows(
    conn: sqlite3.Connection,
    fixtures: list[sqlite3.Row],
    moment: str,
    duck_con: quote_evidence.DuckCon | None,
    *,
    include_unknown: bool = False,
) -> tuple[
    dict[int, str | None],
    dict[str, list[quote_evidence.SnapshotRow]],
    dict[int, str],
    dict[int, list[quote_evidence.SnapshotRow]],
]:
    fixture_ids = [int(f["id"]) for f in fixtures]
    resolver = mapping.confirmed_sid_resolver(conn, as_of=moment)
    sid_by_fixture = {fid: resolver(fid) for fid in fixture_ids}
    unique_sids = sorted({s for s in sid_by_fixture.values() if s})
    seasons = quote_evidence.candidate_seasons_for_kickoffs(
        [str(f["kickoff_utc"]) for f in fixtures],
        as_of_iso=moment,
        include_unknown=include_unknown,
    )
    last_moves = quote_evidence.jc_last_move_map_asof(conn, fixture_ids, moment)
    freeze_items: list[tuple[int, str, str]] = [
        (fid, sid, last_moves[fid])
        for fid in fixture_ids
        if (sid := sid_by_fixture[fid]) is not None and fid in last_moves
    ]
    with quote_evidence.pinned_odds_change_events(
        duck_con, unique_sids, seasons=seasons
    ):
        prefetched = (
            quote_evidence.srct_snapshot_rows_bulk(
                duck_con, unique_sids, moment, seasons=seasons
            )
            if duck_con is not None
            else {}
        )
        frozen_results = (
            quote_evidence.srct_snapshot_rows_at_cutoffs(
                duck_con,
                [(sid, lm) for _fid, sid, lm in freeze_items],
                max_age_seconds=quote_evidence.SHARP_FREEZE_MAX_AGE_SECONDS,
                seasons=seasons,
            )
            if duck_con is not None and freeze_items
            else []
        )
    frozen_by_fid = {
        fid: frozen_results[idx]
        for idx, (fid, _sid, _lm) in enumerate(freeze_items)
        if idx < len(frozen_results)
    }
    return sid_by_fixture, prefetched, last_moves, frozen_by_fid


def build_today_view(  # noqa: PLR0913, PLR0915 显式受控母体窗口与过滤参数
    conn: sqlite3.Connection,
    business_date: str,
    *,
    as_of: str | None = None,
    now_iso: str | None = None,
    days: int = 1,
    duck_con: quote_evidence.DuckCon | None = None,
    sporttery_only: bool = True,
    utc_start: str | None = None,
    utc_end: str | None = None,
    competitions: list[str] | None = None,
    include_unknown: bool = False,
) -> list[TodayFixtureView]:
    """
    组装受控赛程母体或竞彩场次对照表。

    ``sporttery_only=True`` 严守竞彩正式分母（六桶归因 / 晨检对账）；
    ``sporttery_only=False`` 自 ``FROM fixtures`` 驱动纳入非国彩 ``CorpusScope`` 与
    Polymarket 关联场次（MD-04 / Ex-2）。
    """
    moment = as_of or now_iso or utc_now_iso()
    fixtures = fx_store.fixtures_for_board_window(
        conn,
        business_dates=business_dates_from(business_date, days),
        utc_start=utc_start,
        utc_end=utc_end,
        competitions=competitions,
        sporttery_only=sporttery_only,
    )
    fixture_ids = [int(f["id"]) for f in fixtures]
    joined_ids = mapping.joined_fixture_ids(conn, fixture_ids) if fixture_ids else set()
    had_bulk = (
        fx_store.latest_odds_by_selection_bulk(
            conn,
            fixture_ids,
            ["had"],
            "sporttery",
            as_of=moment if as_of is not None else None,
        )
        if fixture_ids
        else {}
    )
    hhad_ev_bulk = (
        fx_store.latest_odds_evidence_asof_bulk(
            conn, fixture_ids, ["hhad"], moment, source="sporttery"
        )
        if fixture_ids
        else {}
    )
    had_hist_bulk = (
        fx_store.odds_history_bulk(conn, fixture_ids, ["had"], source="sporttery")
        if fixture_ids
        else {}
    )
    sid_by_fixture, prefetched, last_moves, frozen_by_fid = _prefetch_window_eu_rows(
        conn, fixtures, moment, duck_con, include_unknown=include_unknown
    )
    sale_anchor = fx_store.sale_window_anchor_for(conn, moment)
    rows: list[TodayFixtureView] = []
    for fixture in fixtures:
        fixture_id = int(fixture["id"])
        jc = had_bulk.get((fixture_id, "had"), {})
        sid = sid_by_fixture[fixture_id]
        has_corpus_sid = sid is not None and duck_con is not None
        eu_rows = (
            prefetched.get(sid, []) if has_corpus_sid and sid is not None else None
        )
        frozen_rows = (
            frozen_by_fid.get(fixture_id, [])
            if has_corpus_sid and fixture_id in last_moves
            else None
        )
        books = quote_evidence.eu_book_odds(
            conn, fixture_id, duck_con=duck_con, sid=sid, rows=eu_rows
        )
        jc_odds = SelectionTriple(**{s: jc.get(s, (None,))[0] for s in SELECTIONS})
        # EU 基准（批 3）：sid 链在场=语料桥（空即空不回退）；否则历史
        # odds_api 快照有书才标 legacy；两源皆无 None
        eu_basis = "srct" if has_corpus_sid else ("legacy_odds_api" if books else None)
        in_price_band = any(
            price is not None and PRICE_BAND[0] <= price <= PRICE_BAND[1]
            for price in (jc_odds.h, jc_odds.a)
        )
        res = visible_result_fields(fixture, moment)
        raw_mc = fixture["match_code"]
        match_code_val = str(raw_mc) if raw_mc is not None else None
        raw_bdate = fixture["business_date"]
        ko_str = str(fixture["kickoff_utc"])
        bdate_val = (
            str(raw_bdate)
            if raw_bdate is not None
            else (fx_store.beijing_day(ko_str) or business_date)
        )
        is_single_val = bool(fixture["is_single"]) if raw_mc is not None else False
        comp_name = str(fixture["competition_name"])
        comp_tier_db = str(fixture["competition_tier"])
        jc_upd = max((at for _, at in jc.values()), default=None)
        sporttery_listing: SportteryVenueListing | None = None
        if match_code_val is not None:
            ko_dt = fx_store.kickoff_to_utc(ko_str)
            stop_iso = (
                datetime.fromtimestamp(
                    sale_clock.sale_stop_ms(int(ko_dt.timestamp() * 1000.0)) / 1000.0,
                    tz=UTC,
                ).isoformat(timespec="seconds")
                if ko_dt is not None
                else ko_str
            )
            sporttery_listing = SportteryVenueListing(
                match_code=match_code_val,
                business_date=bdate_val,
                is_single=is_single_val,
                sale_stop_utc=stop_iso,
                had_odds=jc_odds,
                jc_updated_at=jc_upd,
            )
        view = TodayFixtureView(
            fixture_id=fixture_id,
            match_code=match_code_val,
            business_date=bdate_val,
            competition=comp_name,
            tier=comp_tier_db,
            competition_liquidity_tier=classify_competition_liquidity_tier(
                comp_name, comp_tier_db
            ),
            home_team=str(fixture["home_team"]),
            away_team=str(fixture["away_team"]),
            kickoff_utc=ko_str,
            is_single=is_single_val,
            joined=fixture_id in joined_ids,
            jc_odds=jc_odds,
            jc_updated_at=jc_upd,
            sporttery_listing=sporttery_listing,
            home_goals=res.home_goals,
            away_goals=res.away_goals,
            half_home_goals=res.half_home_goals,
            half_away_goals=res.half_away_goals,
            result_void=res.result_void,
        )
        signal = quote_evidence.stale_line_signal(
            conn,
            fixture_id,
            as_of=moment,
            duck_con=duck_con,
            sid=sid,
            rows=eu_rows,
            frozen_rows=frozen_rows,
            jc_last_move_override=last_moves.get(fixture_id, ""),
        )
        if signal is not None:
            view.stale_line = StaleLineView(
                as_of=signal.as_of,
                jc_last_move=signal.jc_last_move,
                minutes_since_move=signal.minutes_since_move,
                drift=signal.drift,
                drift_selection=signal.drift_selection,
                sharp_ref=signal.sharp_ref,
            )
        verdict = quote_evidence.adjudicate_had_quote(
            conn,
            fixture_id,
            moment,
            duck_con=duck_con,
            sid=sid,
            rows=eu_rows,
            sale_anchor=sale_anchor,
        )
        view.had_quote = HadQuoteStatus(
            as_of=moment,
            status=verdict.status,
            reasons=verdict.reasons,
            sale_state=verdict.sale_state,
            single_eligible=verdict.single_eligible,
            jc_source_updated_at=verdict.jc_source_updated_at,
            jc_age_seconds=verdict.jc_age_seconds,
            jc_observed_at=verdict.jc_observed_at,
            jc_observed_age_seconds=verdict.jc_observed_age_seconds,
            sale_observed_at=verdict.sale_observed_at,
            sale_age_seconds=verdict.sale_age_seconds,
            eu_age_seconds=verdict.eu_age_seconds,
            pair_gap_seconds=verdict.pair_gap_seconds,
            eu_books=verdict.eu_books,
            eu_basis=eu_basis,
        )
        assembled = om.consensus_probs(books, SELECTIONS)
        if assembled is not None:
            view.books, probs = assembled
            view.eu_prob = SelectionTriple(
                **{s: round(p, 4) for s, p in zip(SELECTIONS, probs, strict=True)}
            )
            view.ev = SelectionTriple(
                **{
                    s: round(om.expected_value(p, jc[s][0]), 4)
                    if s in jc and jc[s][0]
                    else None
                    for s, p in zip(SELECTIONS, probs, strict=True)
                }
            )
            ev_values = [v for v in (view.ev.h, view.ev.d, view.ev.a) if v is not None]
            if ev_values and max(abs(v) for v in ev_values) >= EV_FLAG_THRESHOLD:
                view.flags.append("ev_deviation")
        if in_price_band:
            view.flags.append(PRICE_BAND_FLAG)
        if not view.joined:
            view.flags.append("not_joined")
        if view.books and view.books < MIN_BOOKS_FOR_CONSENSUS:
            view.flags.append("few_books")
        # 共识分母护栏（票 39）：books <4 时共识可信度不足，打低置信标记
        # （前端与 few_books 合并为一个显示位；阈值待人追认，见 odds_math）。
        if view.books and om.consensus_low_confidence(view.books):
            view.flags.append(LOW_CONFIDENCE_FLAG)
        _attach_desk_quant_views(
            conn,
            view,
            moment,
            hhad_ev_override=hhad_ev_bulk.get((fixture_id, "hhad"), {}),
            had_history_override=had_hist_bulk.get((fixture_id, "had"), []),
        )
        rows.append(view)
    return rows


_SPARK_MAX_POINTS = 16


def downsample_evenly[T](items: list[T], max_points: int) -> list[T]:
    """按均匀步长下采样，保留首尾两端（避免截断丢失早期窗口）。"""
    n = len(items)
    if max_points <= 0 or n <= max_points:
        return items
    if max_points == 1:
        return [items[-1]]
    return [items[round(i * (n - 1) / (max_points - 1))] for i in range(max_points)]


def _parse_finite_float(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None
    if isinstance(raw, str):
        try:
            val = float(raw)
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    return None


def extract_goal_line(ev_rows: dict[str, sqlite3.Row]) -> float | None:
    """
    从 sporttery ``hhad`` 证据行的 ``meta`` 提取一致的有限数值 ``goal_line``。

    若各选项处于不同让球线（部分刷新撕裂态）， fail-closed 返回 ``None``。
    """
    lines: set[float] = set()
    for row in ev_rows.values():
        raw_meta = row["meta"]
        if not raw_meta:
            continue
        try:
            meta = json.loads(str(raw_meta))
        except (ValueError, TypeError):
            continue
        if not isinstance(meta, dict):
            continue
        for key in ("goal_line", "goalLine"):
            parsed = _parse_finite_float(meta.get(key))
            if parsed is not None:
                lines.add(parsed)
                break
    return next(iter(lines)) if len(lines) == 1 else None


def _build_trajectory_24h(
    conn: sqlite3.Connection,
    view: TodayFixtureView,
    moment: str,
    *,
    selection: str = "h",
    market_code: str = "had",
    history_override: list[sqlite3.Row] | None = None,
) -> list[TrajectoryPointView]:
    history = (
        history_override
        if history_override is not None
        else fx_store.odds_history(
            conn, view.fixture_id, market_code, source="sporttery"
        )
    )
    if not history:
        return []
    moment_dt = fx_store.kickoff_to_utc(moment)
    if moment_dt is None:
        return []
    moment_ts = moment_dt.timestamp()
    cutoff_ts = moment_ts - 86_400.0
    points: list[TrajectoryPointView] = []
    for row in history:
        if str(row["selection_code"]) != selection:
            continue
        odds_val = float(row["odds"])
        if not math.isfinite(odds_val) or odds_val <= 1.0:
            continue
        obs_str = str(row["observed_at"] or row["captured_at"])
        obs_dt = fx_store.kickoff_to_utc(obs_str)
        if obs_dt is None:
            continue
        ts = obs_dt.timestamp()
        # 严守 PIT（ts <= moment_ts）；历史点绝不平铺当前 sharp_prob 伪造直线
        if cutoff_ts <= ts <= moment_ts:
            points.append(
                TrajectoryPointView(
                    t=obs_str, sharp_prob=None, jc_prob=round(1.0 / odds_val, 4)
                )
            )
    return downsample_evenly(points, _SPARK_MAX_POINTS)


def _attach_desk_quant_views(
    conn: sqlite3.Connection,
    view: TodayFixtureView,
    moment: str,
    *,
    hhad_ev_override: dict[str, sqlite3.Row] | None = None,
    had_history_override: list[sqlite3.Row] | None = None,
) -> None:
    hhad_ev = (
        hhad_ev_override
        if hhad_ev_override is not None
        else fx_store.latest_odds_evidence_asof(
            conn, view.fixture_id, "hhad", moment, source="sporttery"
        )
    )
    goal_line = extract_goal_line(hhad_ev)
    if hhad_ev and goal_line is not None:
        hhad_odds = SelectionTriple(
            **{
                s: float(hhad_ev[s]["odds"]) if s in hhad_ev else None
                for s in SELECTIONS
            }
        )
        view.hhad_cross_line = HhadCrossLineView(
            goal_line=goal_line,
            jc_odds=hhad_odds,
            cross_line_window=False,
        )
        if view.sporttery_listing is not None:
            view.sporttery_listing.hhad_goal_line = goal_line
            view.sporttery_listing.hhad_odds = hhad_odds
    view.trajectory_24h = _build_trajectory_24h(
        conn, view, moment, history_override=had_history_override
    )


def board_coverage(conn: sqlite3.Connection, business_date: str) -> tuple[int, int]:
    """
    今日板覆盖（晨检第 8 项）：(总场数, 已链场数)。

    已链 = 有**已确认**的 srct 链（欧赔输入面同口径；候选/歧义行不算——它们
    不供价格也不供赛果）。今日页的 joined 旗另含 odds_api 历史行，可能多于此数。
    """
    total = conn.execute(
        """
            SELECT COUNT(DISTINCT f.id) FROM fixtures f
            JOIN match_codes mc ON mc.fixture_id = f.id
              AND mc.kind = 'jingcai' AND mc.business_date = ?
        """,
        (business_date,),
    ).fetchone()[0]
    joined = conn.execute(
        "\n".join(
            (
                "SELECT COUNT(DISTINCT f.id) FROM fixtures f",
                "JOIN match_codes mc ON mc.fixture_id = f.id",
                "  AND mc.kind = 'jingcai' AND mc.business_date = ?",
                "WHERE EXISTS (",
                "    SELECT 1 FROM source_match_links l",
                "    WHERE l.fixture_id = f.id AND l.source = 'srct'",
                f"      AND {mapping.CONFIRMED_LINK_SQL_ALIASED}",  # 属主常量
                ")",
            )
        ),
        (business_date,),
    ).fetchone()[0]
    return int(total), int(joined)


# ---- 票 07：首页无候选六桶归因（report-audit-20261103） ----
# 桶判定规则与 quote_evidence 裁决原因一一对应——单一真相不新造第二套
# 健康口径；报告六类措辞 = 桶 label。可执行映射 = 下列 frozensets（原因
# →桶），完整映射表文本见 ATTRIBUTION_CALIBER（进契约描述，勿在此
# 复写第三份）。未映射新原因兜底进"有价但证据不合格"并经 reasons_seen
# 浮出；已停售/已开赛入 window_closed 脚注面（不入六桶但必须可见）；
# positive_candidates=valid 且有正 EV 的对照面（"没有候选"前提不成立时
# 如实亮出）。
WINDOW_CLOSED_REASONS = frozenset({"sale_stopped", "kickoff_passed"})
NOT_ON_SALE_REASONS = frozenset({"sale_not_on_sale", "sale_window_closed"})
NOT_COLLECTED_REASONS = frozenset(
    {"jc_no_quote", "sale_status_unknown", "sale_status_unknown_value"}
)
EU_CUT_REASONS = frozenset(
    {"eu_no_quote", "eu_no_valid_books", "eu_observed_at_unknown"}
)
EVIDENCE_UNQUALIFIED_REASONS = frozenset(
    {
        "stale_source",
        "jc_observed_at_unknown",
        "jc_source_time_unknown",
        "jc_three_way_incomplete",
        "single_eligibility_unknown",
    }
)
MAX_BUCKET_SAMPLES = 50  # 桶样本上限（下钻展示用，非全量清单）

ATTRIBUTION_CALIBER = (
    "六桶=report-audit-20261103 报告措辞；桶判定与 quote_evidence 裁决原因"
    "一一对应（未开售←sale_not_on_sale/sale_window_closed；数据没采到←"
    "jc_no_quote/sale_status_unknown*；国际参考断供←eu_no_quote/"
    "eu_no_valid_books/eu_observed_at_unknown；有价但证据不合格←stale_source"
    "/jc 观测与三向类，未映射新原因兜底进此桶并经 reasons_seen 浮出；"
    "信息齐确实无优势←判定 valid 且无正 EV；有候选来不及执行=空桶占位）。"
    "已停售/已开赛入 window_closed 脚注面不入六桶；positive_candidates="
    "valid 且有正 EV（今日确实有候选的对照面）。对账：board_coverage 与"
    "晨检第 8 项同函数同数；eu_cut 桶按判定原因计（已链但无有效书也入），"
    "与晨检链覆盖为间接对账（eu_cut ≥ 未链差额）。days>1 时窗口合并为一组桶。"
)


class AttributionSample(BaseModel):
    """桶内一场样本（下钻列表行）。"""

    fixture_id: int
    match_code: str
    home_team: str
    away_team: str
    kickoff_utc: str
    reasons: list[str] = Field(default_factory=list)


class AttributionBucket(BaseModel):
    """一个归因桶：计数 + 样本 + 本日出现过的裁决原因（对账用）。"""

    key: str
    label: str
    count: int = 0
    samples: list[AttributionSample] = Field(default_factory=list)
    reasons_seen: list[str] = Field(default_factory=list)


class NoCandidateAttribution(BaseModel):
    """首页六桶归因（票 07）：今日（按玩法/业务日）为何没有候选。"""

    business_date: str
    market_code: str
    as_of: str
    total: int
    buckets: list[AttributionBucket]  # 恒六桶（空桶=0 计数占位）
    window_closed: AttributionBucket  # 已停售/已开赛（脚注面，不入六桶）
    positive_candidates: AttributionBucket  # valid 且有正 EV（候选对照面）
    # [总场数, 已链场数]——晨检第 8 项同函数同数（days>1 时跨窗口日求和）
    board_coverage: list[int]
    # ok | degraded：degraded=corpus 读面缺席（被写方锁占/库缺席）——
    # 此时 eu_cut 桶可能混入"读面缺席"而非真断供，对账先看本字段
    corpus_reader: str = "ok"
    # 票 08 双口径读数（请求日影子快照；未拍 None）——面板面：300s 规则
    # 口径 vs 观测口径的有效覆盖差异，读数时点与票 09 对齐；
    # freshness_shadow_date=快照归属业务日（读数可归期）
    freshness_shadow: dict[str, int] | None = None
    freshness_shadow_date: str | None = None
    # v4 Ex-C11: /desk 双态空仓归因（工程阻断黄/红 vs 精算有效空仓绿）
    empty_state_kind: Literal[
        "has_candidates", "engineering_blocked", "valid_no_edge"
    ] = "valid_no_edge"
    blocking_reasons: list[str] = Field(default_factory=list)
    priced_fixture_count: int = 0
    admitted_candidate_count: int = 0
    best_ev_lower: float | None = None
    closest_threshold_gap: float | None = None
    caliber: str


def _reasons_of(row: TodayFixtureView) -> list[str]:
    return list(row.had_quote.reasons) if row.had_quote else []


def _has_any(reasons: list[str], wanted: frozenset[str]) -> bool:
    return any(reason in wanted for reason in reasons)


def _has_positive_ev(row: TodayFixtureView) -> bool:
    return row.ev is not None and any(
        value is not None and value > 0 for value in (row.ev.h, row.ev.d, row.ev.a)
    )


def _reason_bucket_key(reasons: list[str]) -> str | None:
    """
    裁决原因 → 五桶 key（无命中返回 None 交给 valid/EV 分流）。

    evidence_unqualified 显式消费其 frozenset（correctness F7）：防未来
    新原因与 valid 状态共现时被兜底误吞——映射权威与路由一致。
    """
    for wanted, key in (
        (WINDOW_CLOSED_REASONS, "window_closed"),
        (NOT_ON_SALE_REASONS, "not_on_sale"),
        (NOT_COLLECTED_REASONS, "not_collected"),
        (EU_CUT_REASONS, "eu_cut"),
        (EVIDENCE_UNQUALIFIED_REASONS, "evidence_unqualified"),
    ):
        if _has_any(reasons, wanted):
            return key
    return None


def _bucket_key_for(row: TodayFixtureView) -> str:
    """一场 → 桶 key（固定优先级首匹配；映射表见模块 docstring 注记）。"""
    reason_key = _reason_bucket_key(_reasons_of(row))
    if reason_key is not None:
        return reason_key
    status = row.had_quote.status if row.had_quote else "unknown"
    if status != "valid":
        # 有价但证据不合格：stale/观测未知/三向不全/单固未知 + 未映射
        # 新原因兜底（经 reasons_seen 浮出，不静默不误归他桶）
        return "evidence_unqualified"
    if _has_positive_ev(row):
        return "positive_candidates"
    return "no_edge"


def _row_empty_state_signal(
    row: TodayFixtureView, ev_threshold: float
) -> tuple[bool, bool, float | None]:
    ev_iv = row.ev_interval
    if ev_iv is not None:
        return True, ev_iv.eligible and ev_iv.ev_lower > ev_threshold, ev_iv.ev_lower
    if _bucket_key_for(row) == "positive_candidates":
        vals = (
            [v for v in (row.ev.h, row.ev.d, row.ev.a) if v is not None]
            if row.ev
            else []
        )
        return True, True, (max(vals) if vals else None)
    return False, False, None


def _summarize_empty_state(
    deduped: dict[int, TodayFixtureView],
    *,
    corpus_reader: str,
    blocking_reasons: list[str] | None,
    ev_threshold: float,
) -> tuple[
    Literal["has_candidates", "engineering_blocked", "valid_no_edge"],
    list[str],
    int,
    int,
    float | None,
    float | None,
]:
    priced_count = 0
    admitted_count = 0
    best_ev_lower: float | None = None
    for row in deduped.values():
        is_priced, is_admitted, score = _row_empty_state_signal(row, ev_threshold)
        if not is_priced:
            continue
        priced_count += 1
        if is_admitted:
            admitted_count += 1
        if score is not None and (best_ev_lower is None or score > best_ev_lower):
            best_ev_lower = score
    active_blocks = list(blocking_reasons or [])
    if corpus_reader != "ok" and "corpus_reader_degraded" not in active_blocks:
        active_blocks.append("corpus_reader_degraded")
    kind: Literal["has_candidates", "engineering_blocked", "valid_no_edge"] = (
        "has_candidates"
        if admitted_count > 0
        else ("engineering_blocked" if active_blocks else "valid_no_edge")
    )
    closest_gap = (
        round(max(0.0, ev_threshold - best_ev_lower), 6)
        if best_ev_lower is not None
        else None
    )
    return (
        kind,
        active_blocks,
        priced_count,
        admitted_count,
        round(best_ev_lower, 6) if best_ev_lower is not None else None,
        closest_gap,
    )


def no_candidate_attribution(  # noqa: PLR0913 - attribution options stay explicit
    conn: sqlite3.Connection,
    rows: list[TodayFixtureView],
    business_date: str,
    *,
    as_of: str,
    market_code: str = "had",
    days: int = 1,
    corpus_reader: str = "ok",
    blocking_reasons: list[str] | None = None,
    ev_threshold: float = 0.0,
) -> NoCandidateAttribution:
    """
    六桶归因聚合：``build_today_view`` 行 → 桶计数与样本（纯派生只读）。

    分类按固定优先级首匹配（一场只进一桶，``_bucket_key_for``）：停售/
    开赛 → 未开售 → 数据没采到 → 国际参考断供 → 有价但证据不合格 →
    valid 按 EV 分无优势/有候选。未映射的新裁决原因兜底进"有价但证据
    不合格"并经 reasons_seen 浮出。同一 fixture 多 match_code 只计一次
    （与 board_coverage 的 DISTINCT 同口径）；board_coverage 跨窗口日
    求和（days>1 时 total==coverage[0] 可对账）。
    """
    definitions: list[tuple[str, str]] = [
        ("not_on_sale", "未开售"),
        ("not_collected", "数据没采到"),
        ("eu_cut", "国际参考断供"),
        ("evidence_unqualified", "有价但证据不合格"),
        ("no_edge", "信息齐确实无优势"),
        ("missed_deadline", "有候选来不及执行"),
    ]
    buckets_by_key: dict[str, AttributionBucket] = {
        key: AttributionBucket(key=key, label=label)
        for key, label in [
            *definitions,
            ("window_closed", "已停售/已开赛"),
            ("positive_candidates", "信息齐且有正 EV 候选"),
        ]
    }

    def admit(row: TodayFixtureView) -> None:
        bucket = buckets_by_key[_bucket_key_for(row)]
        bucket.count += 1
        if len(bucket.samples) < MAX_BUCKET_SAMPLES:
            bucket.samples.append(
                AttributionSample(
                    fixture_id=row.fixture_id,
                    match_code=row.match_code or "",
                    home_team=row.home_team,
                    away_team=row.away_team,
                    kickoff_utc=row.kickoff_utc,
                    reasons=_reasons_of(row),
                )
            )
        for reason in _reasons_of(row):
            if reason not in bucket.reasons_seen:
                bucket.reasons_seen.append(reason)

    # match_codes 唯一键不含 fixture 维（correctness F4）：同场同日双码
    # 双计会破坏 total 与 board_coverage(DISTINCT) 的同源对账——按
    # fixture_id 去重，且严守竞彩正式分母（MD-04 / Ex-2 非国彩零混入）
    deduped = {row.fixture_id: row for row in rows if row.match_code is not None}
    for row in deduped.values():
        admit(row)
    coverage = [
        sum(part)
        for part in zip(
            *(
                board_coverage(conn, day)
                for day in business_dates_from(business_date, days)
            ),
            strict=True,
        )
    ]
    # 影子读数取请求起始日的快照（correctness F4：恒取最新日会把历史
    # 查询日与另一日读数并列无标注）；该日未拍=None 诚实缺席不冒充最新
    shadow = quote_evidence.freshness_shadow_summary(conn, business_date)
    (
        empty_state_kind,
        active_blocks,
        priced_count,
        admitted_count,
        best_ev_lower,
        closest_gap,
    ) = _summarize_empty_state(
        deduped,
        corpus_reader=corpus_reader,
        blocking_reasons=blocking_reasons,
        ev_threshold=ev_threshold,
    )
    return NoCandidateAttribution(
        business_date=business_date,
        market_code=market_code,
        as_of=as_of,
        total=len(deduped),
        buckets=[buckets_by_key[key] for key, _ in definitions],
        window_closed=buckets_by_key["window_closed"],
        positive_candidates=buckets_by_key["positive_candidates"],
        board_coverage=coverage,
        corpus_reader=corpus_reader,
        freshness_shadow=shadow,
        freshness_shadow_date=business_date if shadow is not None else None,
        empty_state_kind=empty_state_kind,
        blocking_reasons=active_blocks,
        priced_fixture_count=priced_count,
        admitted_candidate_count=admitted_count,
        best_ev_lower=best_ev_lower,
        closest_threshold_gap=closest_gap,
        caliber=ATTRIBUTION_CALIBER,
    )
