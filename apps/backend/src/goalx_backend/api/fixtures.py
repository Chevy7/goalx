"""场次轴 API：竞彩场次对照表、赔率时序与单场研究视图(票 22 / wb-01 / wb-02)。"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from datetime import date as date_
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from goalx_backend import odds_math as om
from goalx_backend.api.deps import ReadOnlyDbDep, WritablePeersDbDep, get_db
from goalx_backend.api.polymarket import (
    PolymarketFixtureSynthesisView,
    PolymarketShadowMarketView,
    build_fixture_synthesis_view,
    build_shadow_market_views,
)
from goalx_backend.betting import (
    bucket_face,
    decision,
    live_pricing,
    parlay_optimizer,
    pool_strategy,
    saleable,
)
from goalx_backend.betting import store as bt_store
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    corpus_store,
    jc_srct_identity,
    mapping,
    quote_evidence,
    sale_clock,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import polymarket_replay as pmr
from goalx_backend.data import pool as pool_store
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.data.quote_evidence import (
    DEFAULT_FRESHNESS_SECONDS,
    DEFAULT_PAIR_GAP_SECONDS,
    bind_quote_reads,
)
from goalx_backend.data.selection import (
    CanonicalSelectionValuation as Priced,
)
from goalx_backend.data.selection import (
    Selection,
)
from goalx_backend.data.today import (
    HadQuoteStatus,
    NoCandidateAttribution,
    PolymarketVenueSummary,
    PoolVenueListing,
    SelectionTriple,
    TodayFixtureView,
    build_today_view,
)
from goalx_backend.db import atomic
from goalx_backend.db import connect as db_connect
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling import calibrated, team_align
from goalx_backend.modelling.forecast import (
    forecast_matrix_from_payload,
    latest_forecast,
    latest_forecast_asof,
)
from goalx_backend.modelling.goals import (
    goals_selection_rows,
)
from goalx_backend.modelling.score_matrix import HALF_SPLIT, ScoreMatrix
from goalx_backend.models import IsoTimestamp

router = APIRouter(prefix="/api/v1/fixtures", tags=["fixtures"])

DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


MAX_WINDOW_DAYS = 7  # 场次列表日期窗口上限（票 wb-01：前端 3 日，留余量）


def _resolve_as_of(as_of: str | None) -> tuple[datetime, str]:
    """Parse optional aware ISO ``as_of`` query param (422 on naive/invalid)."""
    if as_of is None:
        moment = datetime.now(tz=UTC)
        return moment, moment.isoformat(timespec="seconds")
    try:
        parsed = datetime.fromisoformat(as_of.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(
            status_code=422, detail="as_of 必须包含时区信息（如 Z 或 +08:00）"
        )
    moment = parsed.astimezone(UTC)
    return moment, moment.isoformat(timespec="seconds")


VenueFilter = Literal["all", "sporttery", "single", "pool_listed", "polymarket", "dual"]
DeskWindowMode = Literal["6h", "24h", "72h", "day"]


def _attach_venue_listings(  # noqa: C901, PLR0912
    db: sqlite3.Connection,
    duck_con: quote_evidence.DuckCon | None,
    rows: list[TodayFixtureView],
    *,
    moment_iso: str,
) -> None:
    if not rows:
        return
    fids = [r.fixture_id for r in rows]
    pool_map = pool_store.pool_listings_for_fixtures(db, fids)
    pm_raw = pm.read_polymarket_shadow_rows(
        duck_con, fixture_ids=fids, as_of=moment_iso
    )
    pm_by_fid: dict[int, list[dict[str, object]]] = {}
    all_pm_home_ids: list[str] = []
    for entry in pm_raw:
        fid_raw = entry.get("fixture_id")
        if fid_raw is not None:
            pm_by_fid.setdefault(int(fid_raw), []).append(entry)
            if (
                str(entry.get("contract_semantics")) == "90m_3way"
                and entry.get("outcome") == "h"
            ):
                all_pm_home_ids.append(str(entry["market_id"]))
    moment_dt_obj = fx_store.kickoff_to_utc(moment_iso) or datetime.now(tz=UTC)
    pm_hist_map = (
        pm.read_polymarket_orderbook_history(
            duck_con,
            market_ids=list(dict.fromkeys(all_pm_home_ids)),
            as_of=moment_iso,
            since_utc=(moment_dt_obj - timedelta(hours=24)).isoformat(
                timespec="seconds"
            ),
        )
        if all_pm_home_ids
        else {}
    )
    for row in rows:
        raw_pools = pool_map.get(row.fixture_id, ())
        if raw_pools:
            row.pool_listings = [
                PoolVenueListing.model_validate(item) for item in raw_pools
            ]
        pm_entries = pm_by_fid.get(row.fixture_id)
        if pm_entries:
            # Anchor firewall (MD-07 / Ex-5): never compute PM net_edge from
            # soft-only or missing anchors on non_core fixtures.
            has_sharp_anchor = row.anchor_tier in (
                "pinnacle",
                "crown_fallback",
                "sbobet_fallback",
            )
            allow_edge = (
                row.competition_liquidity_tier != "non_core" or has_sharp_anchor
            )
            fair_map: dict[str, float] | None = None
            src_prob = (
                row.fair_prob if not allow_edge else (row.fair_prob or row.eu_prob)
            )
            if allow_edge and src_prob is not None:
                fair_map = {
                    k: v
                    for k, v in (
                        ("h", src_prob.h),
                        ("d", src_prob.d),
                        ("a", src_prob.a),
                    )
                    if v is not None
                }
            lag_sec: float | None = None
            lag_status = "no_sharp_jump"
            pm_home_ids = [
                str(r["market_id"])
                for r in pm_entries
                if str(r.get("contract_semantics")) == "90m_3way"
                and r.get("outcome") == "h"
            ]
            if pm_home_ids and row.trajectory_24h:
                pm_pts: list[tuple[datetime, float]] = []
                for mid in pm_home_ids:
                    for snap in pm_hist_map.get(mid, ()):
                        fill = pmr.simulate_vwap_fill(snap.asks, 500.0)
                        if fill.vwap_price is not None:
                            pm_pts.append((snap.observed_at, fill.vwap_price))
                sharp_pts = [
                    (t_dt, pt.sharp_prob)
                    for pt in row.trajectory_24h
                    if pt.sharp_prob is not None
                    and (t_dt := fx_store.kickoff_to_utc(pt.t)) is not None
                ]
                lag_sec, lag_status = pmr.compute_sharp_lead_lag(
                    sharp_pts, pm_pts, as_of_utc=moment_dt_obj
                )
            elif not pm_home_ids:
                lag_status = "semantic_isolated"
            syn = build_fixture_synthesis_view(
                pm_entries,
                fair_probs_90m=fair_map,
                lag_seconds=lag_sec,
                lag_status=lag_status,
            )
            if syn is not None:
                best_out: Literal["h", "d", "a"] | None
                if syn.best_outcome == "h":
                    best_out = "h"
                elif syn.best_outcome == "d":
                    best_out = "d"
                elif syn.best_outcome == "a":
                    best_out = "a"
                else:
                    best_out = None
                row.polymarket_listing = PolymarketVenueSummary(
                    market_count=syn.market_count,
                    primary_semantics=syn.primary_semantics,
                    comparable_to_90m_had=syn.comparable_to_90m_had,
                    best_outcome=best_out,
                    best_side_label=syn.best_side_label,
                    vwap_500_price=syn.best_vwap_500,
                    total_top5_depth_usdc=syn.total_top5_depth_usdc,
                    net_edge_500=syn.best_net_edge_500,
                    lag_seconds=syn.lag_seconds,
                    lag_status=syn.lag_status,
                    observed_at=syn.observed_at,
                )


def _filter_rows_by_venue(
    rows: list[TodayFixtureView], venue: VenueFilter
) -> list[TodayFixtureView]:
    if venue == "all":
        return rows
    if venue == "sporttery":
        return [r for r in rows if r.sporttery_listing is not None]
    if venue == "single":
        return [
            r
            for r in rows
            if r.sporttery_listing is not None and r.sporttery_listing.is_single
        ]
    if venue == "pool_listed":
        return [r for r in rows if bool(r.pool_listings)]
    if venue == "polymarket":
        return [r for r in rows if r.polymarket_listing is not None]
    return [
        r
        for r in rows
        if r.sporttery_listing is not None
        and r.polymarket_listing is not None
        and r.polymarket_listing.comparable_to_90m_had
    ]


def _db_file_sig(path: Path) -> str:
    """Cheap stat signature covering main SQLite file and its WAL sidecar."""
    parts: list[str] = []
    for candidate in (path, path.with_name(f"{path.name}-wal")):
        try:
            st = candidate.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("x")
    return "/".join(parts)


def _live_today_cache_key(
    db: sqlite3.Connection,
    settings: Settings,
    *,
    start: str,
    days: int,
    window: DeskWindowMode,
    normalized_leagues: tuple[str, ...],
    include_all_markets: bool,
) -> today.LiveTodayCacheKey:
    data_version = int(db.execute("PRAGMA data_version").fetchone()[0])
    namespace = (
        f"{settings.db_path.resolve(strict=False)}|"
        f"{settings.research_db_path.resolve(strict=False)}|"
        f"{settings.corpus_root.resolve(strict=False)}|"
        f"{settings.calibration_artifact_path or ''}"
    )
    wm_cache_key = (
        f"{namespace}|dv={data_version}|tc={db.total_changes}"
        f"|ws={_db_file_sig(settings.db_path)}"
        f"|rs={_db_file_sig(settings.research_db_path)}"
    )

    def _probe_watermarks() -> tuple[str, ...]:
        return (
            f"{fx_store.sporttery_snapshot_watermark(db)}|{pool_store.pool_watermark(db)}",
            corpus_store.srct_shift_watermark(settings.corpus_root),
            (
                f"{today.publications_watermark(db)}|"
                f"{corpus_duckdb.corpus_fs_generation(settings.corpus_root)}"
            ),
            (
                f"{mapping.identity_link_watermark(db)}|"
                f"{team_align.team_aliases_watermark(db)}|"
                f"{jc_srct_identity.adjudication_watermark(settings.research_db_path)}"
            ),
            (
                f"{calibrated.MODEL}|{saleable.STRICT.version}|"
                + calibrated.active_calibration_version_tag(
                    settings.calibration_artifact_path, expected_model=calibrated.MODEL
                )
            ),
        )

    sporttery_wm, srct_wm, pub_gen, id_wm, val_ver = today.cached_today_watermarks(
        wm_cache_key, _probe_watermarks
    )
    return today.LiveTodayCacheKey(
        namespace=namespace,
        target_date=start,
        days=days,
        window=window,
        normalized_leagues=normalized_leagues,
        include_all_markets=include_all_markets,
        sporttery_snapshot_wm=sporttery_wm,
        srct_shift_wm=srct_wm,
        corpus_pub_gen=pub_gen,
        identity_confirm_wm=id_wm,
        valuation_artifact_ver=val_ver,
    )


def _build_today_pre_venue(  # noqa: PLR0913 - 共享实时盘面构建函数
    db: sqlite3.Connection,
    settings: Settings,
    *,
    start: str,
    days: int,
    eff_days: int,
    moment: datetime,
    moment_iso: str,
    as_of: str | None,
    utc_start: str | None,
    utc_end: str | None,
    comp_list: list[str] | None,
    include_all_markets: bool,
) -> list[TodayFixtureView]:
    sids, seasons = today.window_srct_sids_and_seasons(
        db, start, days=eff_days, as_of_iso=moment_iso
    )
    with (
        corpus_duckdb.reader(settings) as duck_con,
        quote_evidence.pinned_odds_change_events(duck_con, sids, seasons=seasons),
    ):
        rows = build_today_view(
            db,
            start,
            as_of=moment_iso if as_of is not None else None,
            now_iso=moment_iso,
            days=days,
            duck_con=duck_con,
            sporttery_only=False,
            utc_start=utc_start,
            utc_end=utc_end,
            competitions=comp_list,
        )
        # 历史回放态（as_of is not None）跳过收盘复盘标注以防未来收盘价泄漏。
        if as_of is None:
            bucket_face.attach_review_faces(db, duck_con, rows, now=moment)
        bucket_face.attach_live_faces(db, duck_con, rows, now=moment)
        if settings.calibration_artifact_path is not None:
            loaded_cal = calibrated.load_calibration_artifact(
                settings.calibration_artifact_path, expected_model=calibrated.MODEL
            )
            live_pricing.enrich_today_fixtures_with_kernel(
                db,
                duck_con,
                rows,
                as_of=moment,
                loaded_calibration=loaded_cal,
                raw_root=settings.observations_dir,
                record_outage_alerts=(as_of is None),
            )
        else:
            live_pricing.enrich_today_fixtures_with_kernel(
                db,
                duck_con,
                rows,
                as_of=moment,
                raw_root=settings.observations_dir,
                record_outage_alerts=(as_of is None),
            )
        _attach_venue_listings(db, duck_con, rows, moment_iso=moment_iso)
        today.slim_today_valuations(rows, include_all_markets=include_all_markets)
        return rows


def _rolling_window_bounds(
    moment: datetime, window: DeskWindowMode, days: int
) -> tuple[str | None, str | None, int]:
    if window in ("6h", "24h", "72h"):
        hours = {"6h": 6, "24h": 24, "72h": 72}[window]
        return (
            (moment - timedelta(hours=2)).isoformat(timespec="seconds"),
            (moment + timedelta(hours=hours)).isoformat(timespec="seconds"),
            max(days, 4 if hours >= 72 else 2),  # noqa: PLR2004
        )
    return None, None, days


def _build_today_pre_venue_isolated(
    settings: Settings,
    *,
    start: str,
    days: int,
    window: DeskWindowMode,
    comp_list: list[str] | None,
    include_all_markets: bool,
) -> list[TodayFixtureView]:
    """Open a fresh readonly DB connection for background SWR refresh threads."""
    now_moment, now_iso = _resolve_as_of(None)
    utc_start, utc_end, eff_days = _rolling_window_bounds(now_moment, window, days)
    conn = db_connect(settings.db_path, readonly=True)
    try:
        return _build_today_pre_venue(
            conn,
            settings,
            start=start,
            days=days,
            eff_days=eff_days,
            moment=now_moment,
            moment_iso=now_iso,
            as_of=None,
            utc_start=utc_start,
            utc_end=utc_end,
            comp_list=comp_list,
            include_all_markets=include_all_markets,
        )
    finally:
        conn.close()


@router.get(
    "/today",
    summary="受控全球赛程与竞彩场次对照表(支持场域/赛事/时间窗/PIT)",
    response_model=list[TodayFixtureView],
    responses={422: {"description": "as_of 缺少时区信息或格式非法"}},
)
def get_today_fixtures(  # noqa: PLR0913
    request: Request,
    db: ReadOnlyDbDep,
    date: Annotated[
        date_ | None, Query(description="起始业务日(北京日期, 默认今天)")
    ] = None,
    days: Annotated[
        int, Query(ge=1, le=MAX_WINDOW_DAYS, description="窗口天数(默认1=单日)")
    ] = 1,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
    venue: Annotated[
        VenueFilter,
        Query(description="场域筛选(all/sporttery/single/pool_listed/polymarket/dual)"),
    ] = "all",
    leagues: Annotated[str | None, Query(description="逗号分隔规范赛事名集合")] = None,
    window: Annotated[
        DeskWindowMode, Query(description="时间窗(day/6h/24h/72h)")
    ] = "day",
    include_all_markets: Annotated[
        bool,
        Query(
            description="是否返回全部 54 个选项明细(默认 false 仅返回 had/hhad 与摘要)"
        ),
    ] = False,
) -> list[TodayFixtureView]:
    """
    受控母体（Corpus 15 ∪ 国彩 ∪ Polymarket）跨场域对照表。

    ``days>1`` 时返回 ``[date, date+days-1]`` 业务日窗口内的场次；
    ``window`` 为 ``6h/24h/72h`` 时按 ``[as_of, as_of+window]`` 滚动窗查询。
    """
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    start = fx_store.business_date_or_today(date)
    moment, moment_iso = _resolve_as_of(as_of)
    utc_start, utc_end, eff_days = _rolling_window_bounds(moment, window, days)
    comp_list = (
        [c.strip() for c in leagues.split(",") if c.strip()] if leagues else None
    )
    normalized_leagues = tuple(sorted(set(comp_list))) if comp_list else ()

    def _build_pre_venue() -> list[TodayFixtureView]:
        return _build_today_pre_venue(
            db,
            settings,
            start=start,
            days=days,
            eff_days=eff_days,
            moment=moment,
            moment_iso=moment_iso,
            as_of=as_of,
            utc_start=utc_start,
            utc_end=utc_end,
            comp_list=comp_list,
            include_all_markets=include_all_markets,
        )

    # Strict PIT bypass: never read or write the live snapshot cache when as_of is set.
    if as_of is not None:
        return _filter_rows_by_venue(_build_pre_venue(), venue)

    cache_key = _live_today_cache_key(
        db,
        settings,
        start=start,
        days=days,
        window=window,
        normalized_leagues=normalized_leagues,
        include_all_markets=include_all_markets,
    )
    rows = today.cached_live_today_rows(
        cache_key,
        _build_pre_venue,
        ttl_seconds=300.0 if window == "day" else 60.0,
        stale_ttl_seconds=900.0,
        async_builder=lambda: _build_today_pre_venue_isolated(
            settings,
            start=start,
            days=days,
            window=window,
            comp_list=comp_list,
            include_all_markets=include_all_markets,
        ),
    )
    return _filter_rows_by_venue(rows, venue)


def prewarm_live_today_cache(settings: Settings) -> None:
    """Populate the default homepage `/fixtures/today` cache entry using readonly DB."""
    start = fx_store.business_date_or_today(None)
    moment, moment_iso = _resolve_as_of(None)
    utc_start, utc_end, eff_days = _rolling_window_bounds(moment, "24h", 3)
    conn = db_connect(settings.db_path, readonly=True)
    try:
        cache_key = _live_today_cache_key(
            conn,
            settings,
            start=start,
            days=3,
            window="24h",
            normalized_leagues=(),
            include_all_markets=False,
        )
        today.cached_live_today_rows(
            cache_key,
            lambda: _build_today_pre_venue(
                conn,
                settings,
                start=start,
                days=3,
                eff_days=eff_days,
                moment=moment,
                moment_iso=moment_iso,
                as_of=None,
                utc_start=utc_start,
                utc_end=utc_end,
                comp_list=None,
                include_all_markets=False,
            ),
            ttl_seconds=60.0,
            stale_ttl_seconds=0.0,
        )
    finally:
        conn.close()


@router.get(
    "/today/attribution",
    summary="首页无候选六桶归因(按玩法/业务日,票 07)",
    response_model=NoCandidateAttribution,
    responses={422: {"description": "as_of 缺少时区信息或格式非法"}},
)
def get_no_candidate_attribution(
    request: Request,
    db: ReadOnlyDbDep,
    date: Annotated[
        date_ | None, Query(description="起始业务日(北京日期, 默认今天)")
    ] = None,
    days: Annotated[
        int, Query(ge=1, le=MAX_WINDOW_DAYS, description="窗口天数(默认1=单日)")
    ] = 1,
    market_code: Annotated[
        Literal["had"], Query(description="玩法(现仅 had 有判定链,其他玩法后续)")
    ] = "had",
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
) -> NoCandidateAttribution:
    """
    今日"为什么没有候选"六桶归因（报告措辞桶 + 裁决原因映射表）。

    桶判定与 ``quote_evidence`` 裁决原因一一对应（单一真相，不新造第二
    套健康口径）：未开售←sale_not_on_sale/sale_window_closed；数据没采到
    ←jc_no_quote/sale_status_unknown*；国际参考断供←eu_no_quote/
    eu_no_valid_books/eu_observed_at_unknown；有价但证据不合格←stale_source/
    jc 观测与三向类（未映射新原因兜底进此桶并经 reasons_seen 浮出）；
    信息齐确实无优势←判定 valid 且无正 EV；有候选来不及执行=空桶占位
    （人裁决：依赖截止时间数据，首期不做）。已停售/已开赛入 window_closed
    脚注面不入六桶；positive_candidates=valid 且有正 EV 的对照面；
    board_coverage 与晨检第 8 项同函数同数（eu_cut 按判定原因计，与晨检
    链覆盖为间接对账）。days>1 时窗口合并为一组桶（board_coverage 跨
    窗口日求和）。corpus_reader=degraded 表示 EU 读面缺席（锁占/库缺），
    此时 eu_cut 桶可能混入读面缺席而非真断供——对账先看该字段。
    """
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    start = fx_store.business_date_or_today(date)
    # 单一时间戳贯穿（correctness F3）：戳与行内裁决 cutoff 同刻
    moment_dt, moment = _resolve_as_of(as_of)
    if as_of is None:
        cache_key = _live_today_cache_key(
            db,
            settings,
            start=start,
            days=days,
            window="day",
            normalized_leagues=(),
            include_all_markets=False,
        )
        cached_rows = today.cached_live_today_rows(
            cache_key,
            lambda: _build_today_pre_venue(
                db,
                settings,
                start=start,
                days=days,
                eff_days=days,
                moment=moment_dt,
                moment_iso=moment,
                as_of=None,
                utc_start=None,
                utc_end=None,
                comp_list=None,
                include_all_markets=False,
            ),
            ttl_seconds=300.0,
            stale_ttl_seconds=300.0,
            async_builder=lambda: _build_today_pre_venue_isolated(
                settings,
                start=start,
                days=days,
                window="day",
                comp_list=None,
                include_all_markets=False,
            ),
        )
        date_set = set(today.business_dates_from(start, days))
        sporttery_rows = [
            r
            for r in cached_rows
            if r.sporttery_listing is not None and r.business_date in date_set
        ]
        with corpus_duckdb.reader(settings) as duck_con:
            return today.no_candidate_attribution(
                db,
                sporttery_rows,
                start,
                as_of=moment,
                market_code=market_code,
                days=days,
                corpus_reader="ok" if duck_con is not None else "degraded",
            )
    with corpus_duckdb.reader(settings) as duck_con:
        rows = build_today_view(
            db, start, days=days, as_of=moment, duck_con=duck_con, sporttery_only=True
        )
        return today.no_candidate_attribution(
            db,
            rows,
            start,
            as_of=moment,
            market_code=market_code,
            days=days,
            corpus_reader="ok" if duck_con is not None else "degraded",
        )


class OddsSnapshotView(BaseModel):
    """一条赔率快照。"""

    id: int
    fixture_id: int
    market_code: str
    selection_code: str
    source: str
    odds: float
    captured_at: str


@router.get(
    "/{fixture_id}/odds",
    summary="场次赔率时序",
    response_model=list[OddsSnapshotView],
    responses={404: {"description": "fixture 不存在"}},
)
def get_fixture_odds(
    fixture_id: int,
    db: DbDep,
    market: Annotated[str, Query(description="玩法 poolCode")] = "had",
) -> list[OddsSnapshotView]:
    """一场比赛某玩法的全部赔率快照时序(append-only, 票 19 验收)。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    return [
        OddsSnapshotView(
            id=int(row["id"]),
            fixture_id=fixture_id,
            market_code=market,
            selection_code=str(row["selection_code"]),
            source=str(row["source"]),
            odds=float(row["odds"]),
            captured_at=str(row["captured_at"]),
        )
        for row in fx_store.odds_history(db, fixture_id, market)
    ]


class ManualJoinPayload(BaseModel):
    """人工映射输入（时间窗 join 残余补齐，票 20）。"""

    event_id: str = Field(min_length=1)
    sport_key: str = Field(min_length=1)


@router.post(
    "/{fixture_id}/join",
    summary="人工映射欧赔事件",
    response_model=dict[str, str],
    responses={404: {"description": "fixture 不存在"}},
)
def set_manual_join(
    fixture_id: int, payload: ManualJoinPayload, db: WritablePeersDbDep
) -> dict[str, str]:
    """把 fixture 手工映射到 The Odds API event（join_method=manual）。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    fx_store.set_odds_api_join(
        db, fixture_id, payload.event_id, payload.sport_key, "manual"
    )
    db.commit()
    today.invalidate_today_watermarks()
    return {"status": "joined", "method": "manual"}


class HadQuoteVerdictView(BaseModel):
    """某 as-of 时点的 had 报价判定（票 35 交接契约；票 08 五时钟）。"""

    fixture_id: int
    as_of: str
    kickoff_utc: str
    status: str
    reasons: list[str]
    sale_state: str | None = None
    single_eligible: bool | None = None
    jc_odds: dict[str, float]
    jc_source_updated_at: str | None = None
    jc_age_seconds: float | None = None
    # 票 08 五时钟（只记录展示，stale_source 判定仍只看 jc_age_seconds）
    jc_observed_at: str | None = None
    jc_observed_age_seconds: float | None = None
    sale_observed_at: str | None = None
    sale_age_seconds: float | None = None
    eu_books: int = 0
    eu_probabilities: dict[str, float] | None = None
    eu_fair_odds: dict[str, float] | None = None
    eu_source_updated_at: str | None = None
    eu_age_seconds: float | None = None
    pair_gap_seconds: float | None = None
    sources: list[str]


@router.get(
    "/{fixture_id}/had-quote",
    summary="as-of had 报价证据判定",
    response_model=HadQuoteVerdictView,
    responses={404: {"description": "fixture 不存在"}},
)
def get_had_quote_verdict(
    fixture_id: int,
    db: DbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="决策时点(UTC ISO);默认现在")
    ] = None,
    freshness_seconds: Annotated[
        float, Query(ge=0, description="源新鲜度上限(秒),工程初值300")
    ] = DEFAULT_FRESHNESS_SECONDS,
    max_pair_gap_seconds: Annotated[
        float, Query(ge=0, description="两源时差上限(秒),工程初值300")
    ] = DEFAULT_PAIR_GAP_SECONDS,
) -> HadQuoteVerdictView:
    """按 as-of 取 had 报价证据，返回 有效/未知/拒绝、原因、age 与两源时差。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    with corpus_duckdb.reader() as duck_con:
        # 票 07：请求域构造 reader（sid 解析注入）
        moment = as_of or datetime.now(UTC).isoformat(timespec="seconds")
        verdict = bind_quote_reads(
            db,
            duck_con,
            # 身份边界（批 1）：只认判定时刻已确认的身份（as-of）
            mapping.confirmed_sid_resolver(db, as_of=moment),
        ).adjudicate_had_quote(
            fixture_id,
            moment,
            freshness_seconds=freshness_seconds,
            max_pair_gap_seconds=max_pair_gap_seconds,
        )
    return HadQuoteVerdictView(
        fixture_id=verdict.fixture_id,
        as_of=verdict.as_of,
        kickoff_utc=verdict.kickoff_utc,
        status=verdict.status,
        reasons=verdict.reasons,
        sale_state=verdict.sale_state,
        single_eligible=verdict.single_eligible,
        jc_odds=verdict.jc_odds,
        jc_source_updated_at=verdict.jc_source_updated_at,
        jc_age_seconds=verdict.jc_age_seconds,
        jc_observed_at=verdict.jc_observed_at,
        jc_observed_age_seconds=verdict.jc_observed_age_seconds,
        sale_observed_at=verdict.sale_observed_at,
        sale_age_seconds=verdict.sale_age_seconds,
        eu_books=verdict.eu_books,
        eu_probabilities=verdict.eu_probabilities,
        eu_fair_odds=verdict.eu_fair_odds,
        eu_source_updated_at=verdict.eu_source_updated_at,
        eu_age_seconds=verdict.eu_age_seconds,
        pair_gap_seconds=verdict.pair_gap_seconds,
        sources=verdict.sources,
    )


BookGroupTier = Literal["sharp", "mainstream", "other"]


class BookQuoteView(BaseModel):
    """
    研究页一行：某欧赔 book 的最新三向报价、初盘快照与书商分组。

    ``book`` 为快照 source 原值（``srct:<space>:<cid>`` 或 legacy
    ``odds_api:<book>``）；``name`` 为书商字典显示名（name_en，仅
    srct 源且字典有名时给，否则前端回退 cid 剥前缀展示）；
    ``open_odds`` 仅在该书商存在早于当前快照的历史初盘时填充，绝不伪造。
    """

    book: str
    odds: SelectionTriple
    open_odds: SelectionTriple | None = None
    tier_group: BookGroupTier = "other"
    captured_at: str | None = None
    name: str | None = None


class ConsensusView(BaseModel):
    """
    去水共识（Shin）与参与 book 数（口径与场次列表页一致）。

    ``low_confidence``（票 39）：books < 阈值（默认 4，odds_math 常量）时共识
    可信度不足——展示层据此打琥珀低置信标注，不改概率本身。
    """

    books: int
    low_confidence: bool
    probability: SelectionTriple


class ModelForecastView(BaseModel):
    """该场最新 ML Forecast 的三向概率与模型 EV（模型概率 × 竞彩价 − 1）。"""

    model_version: str
    issued_at: str
    probability: SelectionTriple
    ev: SelectionTriple | None = None


class MultiMarketTimelinePoint(BaseModel):
    """单场深研室多市场去水隐含概率时序点（Ticket 16 / MD-05 / U3）。"""

    captured_at: str
    pinnacle_prob: float | None = None
    crown_prob: float | None = None
    jc_prob: float | None = None
    sharp_ah_line: float | None = None
    polymarket_prob: float | None = None


class TimelineAnchorEvent(BaseModel):
    """多市场时序图垂直事件锚点（-75m 官方首发 / SaleStop / 伤停）。"""

    at: str
    label: str
    kind: Literal["lineup_75m", "salestop", "injury_alert"]


class KernelWaterfallStep(BaseModel):
    """定价核对数强度瀑布拆解单步。"""

    label: str
    delta_s: float
    delta_tau: float
    kind: Literal["prior", "fundamental", "lineup_weather", "total"]


class ScoreMatrixLabView(BaseModel):
    """单场深研室 7×7 ScoreMatrix、Skellam 净胜球分布与瀑布拆解视图。"""

    lam_home: float
    lam_away: float
    rho: float
    alpha_ht: float
    ht_source: Literal["market", "prior"]
    sigma_p: float
    grid_7x7: list[list[float]]
    skellam_margins: dict[str, float]
    hhad_goal_line: float | None = None
    waterfall: list[KernelWaterfallStep] = Field(default_factory=list)


class LineupPlayerView(BaseModel):
    """首发/替补球员身价与位置项。"""

    name: str
    expected_value_eur: float | None = None
    position: str | None = None
    is_starter: bool = True


class HalfNpxgCardView(BaseModel):
    """半场分拆 npxG、红牌分钟、首发身价与赛程语境卡（诚实标缺失与 pending_75m）。"""

    home_h1_npxg: float | None = None
    home_h2_npxg: float | None = None
    away_h1_npxg: float | None = None
    away_h2_npxg: float | None = None
    home_red_minutes: int | None = None
    away_red_minutes: int | None = None
    lineup_value_drop_pct: float | None = None
    lineup_status: Literal["confirmed", "expected", "pending_75m"] = "pending_75m"
    home_lineup: list[LineupPlayerView] = Field(default_factory=list)
    away_lineup: list[LineupPlayerView] = Field(default_factory=list)
    injuries: list[str] = Field(default_factory=list)
    weather_summary: str | None = None
    home_rest_days: float | None = None
    away_rest_days: float | None = None
    motivation_note: str | None = None


class ResearchHhadQuoteView(BaseModel):
    """单场深研 HHAD 让球胜平负报价与保守 EV_lower 视图（WC-02）。"""

    goal_line: float | None = None
    odds: SelectionTriple
    probability: SelectionTriple | None = None
    ev_lower: SelectionTriple | None = None
    single_eligible: bool | None = None
    sale_state: str | None = None
    pickable: bool = False
    updated_at: str | None = None


class ResearchGoalsSelectionView(BaseModel):
    """单场深研 TTG / CRS 单选项报价与保守 EV_lower 视图（WC-02）。"""

    code: str
    odds: float | None = None
    probability: float | None = None
    p_lower: float | None = None
    ev: float | None = None
    ev_lower: float | None = None


class ResearchGoalsQuoteView(BaseModel):
    """单场深研 TTG / CRS 玩法整块报价与销售资格视图（WC-02）。"""

    selections: list[ResearchGoalsSelectionView] = Field(default_factory=list)
    single_eligible: bool | None = None
    sale_state: str | None = None
    pickable: bool = False
    updated_at: str | None = None


class EndogenousFeaturesView(BaseModel):
    """PIT endogenous venue/travel/rest/referee discipline summary (v4 Ex-C9)."""

    venue_name: str | None = None
    stadium_cluster: str | None = None
    away_travel_km: float | None = None
    home_rest_hours: float | None = None
    away_rest_hours: float | None = None
    rest_diff_hours: float | None = None
    referee_name: str | None = None
    referee_prior_matches: int | None = None
    referee_penalty_rate: float | None = None
    referee_red_card_rate: float | None = None


class FixtureResearchView(BaseModel):
    """单场研究页读模型（票 wb-02 / WC-02）：逐书赔率 + 共识 + 模型 + 全玩法选注。"""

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
    books: list[BookQuoteView] = Field(default_factory=list)
    consensus: ConsensusView | None = None
    fair_prob: SelectionTriple | None = None
    anchor_tier: (
        Literal["pinnacle", "crown_fallback", "sbobet_fallback", "soft_only", "none"]
        | None
    ) = None
    model: ModelForecastView | None = None
    had_quote: HadQuoteStatus | None = None
    hhad_quote: ResearchHhadQuoteView | None = None
    valuations: list[Selection] = Field(default_factory=list)
    ttg_quote: ResearchGoalsQuoteView | None = None
    crs_quote: ResearchGoalsQuoteView | None = None
    timeline: list[MultiMarketTimelinePoint] = Field(default_factory=list)
    timeline_anchors: list[TimelineAnchorEvent] = Field(default_factory=list)
    kernel_lab: ScoreMatrixLabView | None = None
    half_npxg_card: HalfNpxgCardView = Field(default_factory=HalfNpxgCardView)
    polymarket_shadow: list[PolymarketShadowMarketView] = Field(default_factory=list)
    polymarket_synthesis: PolymarketFixtureSynthesisView | None = None
    home_goals: int | None = None
    away_goals: int | None = None
    half_home_goals: int | None = None
    half_away_goals: int | None = None
    result_void: bool | None = None
    endogenous_features: EndogenousFeaturesView | None = None


@router.get(
    "/{fixture_id}/research",
    summary="单场研究页读模型",
    response_model=FixtureResearchView,
    responses={404: {"description": "fixture 不存在或无竞彩销售编号"}},
)
def get_fixture_research(  # noqa: C901, PLR0912, PLR0915
    request: Request,
    fixture_id: int,
    db: DbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="判定时点(UTC ISO);默认现在")
    ] = None,
) -> FixtureResearchView:
    """
    一场比赛的研究视图。

    各欧赔 book 最新 H/D/A 与捕获时间、去水共识概率、模型（DC Forecast）
    概率与模型 EV、had 资格判定与开赛信息（票 wb-02）。

    共识口径与场次列表页一致（同 fixture 两页不出现两个共识）。
    duckdb+sqlite 同步查询走线程池，不阻塞事件循环（票 07①）。
    """
    detail = fx_store.fixture_detail(db, fixture_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    _, moment = _resolve_as_of(as_of)
    jc = (
        fx_store.latest_odds_by_selection_asof(
            db, fixture_id, "had", "sporttery", moment
        )
        if as_of is not None
        else fx_store.latest_odds_by_selection(db, fixture_id, "had", "sporttery")
    )
    jc_odds = SelectionTriple(**{s: jc.get(s, (None,))[0] for s in SELECTIONS})
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id, as_of=moment)
    with corpus_duckdb.reader(settings) as duck_con:
        quotes = quote_evidence.eu_book_quotes(
            db,
            fixture_id,
            duck_con=duck_con,
            sid=sid,
            as_of=moment if as_of is not None else None,
        )
        open_quotes = quote_evidence.eu_book_open_quotes(
            db,
            fixture_id,
            duck_con=duck_con,
            sid=sid,
            as_of=moment if as_of is not None else None,
        )
        book_names = quote_evidence.book_display_names(duck_con, quotes.keys())
        # 票 07：请求域 reader（闭包复用已解析的 sid，零重复查询）
        verdict = bind_quote_reads(db, duck_con, lambda _fid: sid).adjudicate_had_quote(
            fixture_id, moment
        )
        res = today.visible_result_fields(detail, moment)
        raw_mc = detail["match_code"]
        raw_bdate = detail["business_date"]
        ko_str = str(detail["kickoff_utc"])
        comp_name = str(detail["competition_name"])
        comp_tier_db = str(detail["competition_tier"])
        view = FixtureResearchView(
            fixture_id=fixture_id,
            match_code=str(raw_mc) if raw_mc is not None else None,
            business_date=(
                str(raw_bdate)
                if raw_bdate is not None
                else (fx_store.beijing_day(ko_str) or moment[:10])
            ),
            competition=comp_name,
            tier=comp_tier_db,
            competition_liquidity_tier=classify_competition_liquidity_tier(
                comp_name, comp_tier_db
            ),
            home_team=str(detail["home_team"]),
            away_team=str(detail["away_team"]),
            kickoff_utc=ko_str,
            is_single=bool(detail["is_single"]) if raw_mc is not None else False,
            joined=mapping.has_srct_link(db, fixture_id),
            jc_odds=jc_odds,
            jc_updated_at=max((at for _, at in jc.values()), default=None),
            home_goals=res.home_goals,
            away_goals=res.away_goals,
            half_home_goals=res.half_home_goals,
            half_away_goals=res.half_away_goals,
            result_void=res.result_void,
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
        )
        view.books = [
            BookQuoteView(
                book=book,
                odds=SelectionTriple(
                    **{s: sels.get(s, (None,))[0] for s in SELECTIONS}
                ),
                open_odds=(
                    SelectionTriple(**{s: open_quotes[book].get(s) for s in SELECTIONS})
                    if book in open_quotes
                    else None
                ),
                tier_group=_classify_book_tier_group(book, book_names.get(book)),
                captured_at=max((at for _, at in sels.values()), default=None),
                name=book_names.get(book),
            )
            for book, sels in sorted(quotes.items())
        ]
        by_selection: dict[str, dict[str, float]] = {s: {} for s in SELECTIONS}
        for book, sels in quotes.items():
            for sel, (odds, _) in sels.items():
                if sel in by_selection:
                    by_selection[sel][book] = odds
        # 共识→Shin 装配单一正典在 odds_math.consensus_probs（与今日列表页同源）
        assembled = om.consensus_probs(by_selection, SELECTIONS)
        if assembled is not None:
            books, probs = assembled
            view.consensus = ConsensusView(
                books=books,
                low_confidence=om.consensus_low_confidence(books),
                probability=SelectionTriple(
                    **{s: round(p, 4) for s, p in zip(SELECTIONS, probs, strict=True)}
                ),
            )
        forecast = (
            latest_forecast_asof(db, fixture_id, moment)
            if as_of is not None
            else latest_forecast(db, fixture_id)
        )
        matrix: ScoreMatrix | None = None
        if forecast is not None:
            payload = json.loads(forecast["payload"])
            matrix = forecast_matrix_from_payload(payload)
            had = matrix.had()
            view.model = ModelForecastView(
                model_version=str(forecast["model_version"]),
                issued_at=str(forecast["issued_at"]),
                probability=SelectionTriple(
                    **{s: round(had[s], 4) for s in SELECTIONS}
                ),
                ev=SelectionTriple(
                    **{
                        s: round(om.expected_value(had[s], jc[s][0]), 4)
                        if s in jc and jc[s][0]
                        else None
                        for s in SELECTIONS
                    }
                ),
            )
            hhad_ev = fx_store.latest_odds_evidence_asof(
                db, fixture_id, "hhad", moment, source="sporttery"
            )
            view.kernel_lab = _build_kernel_lab(
                matrix,
                payload,
                view.consensus,
                hhad_goal_line=today.extract_goal_line(hhad_ev),
            )
        view.timeline, view.timeline_anchors = _build_research_timeline(
            db, fixture_id, str(detail["kickoff_utc"]), moment, view.books
        )
        kernel_had, kernel_matrix, _kernel_tau, _kernel_vel = (
            live_pricing.solve_fixture_research_kernel(
                db,
                duck_con,
                view,
                sid=sid,
                as_of=moment,
                builders=live_pricing.ResearchViewBuilders(
                    lab=ScoreMatrixLabView,
                    step=KernelWaterfallStep,
                    timeline=MultiMarketTimelinePoint,
                    anchor=TimelineAnchorEvent,
                    half_card=HalfNpxgCardView,
                    lineup=LineupPlayerView,
                ),
            )
        )
        fair_probs: dict[str, float] | None = (
            kernel_had
            if kernel_had is not None
            else (
                {
                    k: v
                    for k, v in (
                        ("h", view.model.probability.h),
                        ("d", view.model.probability.d),
                        ("a", view.model.probability.a),
                    )
                    if v is not None
                }
                if view.model is not None
                else None
            )
        )
        if kernel_had is not None:
            view.fair_prob = SelectionTriple(
                h=round(kernel_had["h"], 4) if "h" in kernel_had else None,
                d=round(kernel_had["d"], 4) if "d" in kernel_had else None,
                a=round(kernel_had["a"], 4) if "a" in kernel_had else None,
            )
        pm_raw = pm.read_polymarket_shadow_rows(
            duck_con, fixture_id=fixture_id, as_of=moment
        )
        lag_sec: float | None = None
        lag_status = "no_sharp_jump"
        pm_home_ids = [
            str(r["market_id"])
            for r in pm_raw
            if str(r.get("contract_semantics")) == "90m_3way"
            and r.get("outcome") == "h"
        ]
        if pm_home_ids:
            moment_dt_obj = fx_store.kickoff_to_utc(moment) or datetime.now(tz=UTC)
            pm_hist_map = pm.read_polymarket_orderbook_history(
                duck_con,
                market_ids=pm_home_ids,
                as_of=moment,
                since_utc=(moment_dt_obj - timedelta(hours=24)).isoformat(
                    timespec="seconds"
                ),
            )
            pm_pts: list[tuple[datetime, float]] = []
            for mid in pm_home_ids:
                for snap in pm_hist_map.get(mid, ()):
                    fill = pmr.simulate_vwap_fill(snap.asks, 500.0)
                    if fill.vwap_price is not None:
                        pm_pts.append((snap.observed_at, fill.vwap_price))
            sharp_pts = [
                (t_dt, pt.pinnacle_prob)
                for pt in view.timeline
                if pt.pinnacle_prob is not None
                and (t_dt := fx_store.kickoff_to_utc(pt.captured_at)) is not None
            ]
            lag_sec, lag_status = pmr.compute_sharp_lead_lag(
                sharp_pts, pm_pts, as_of_utc=moment_dt_obj
            )
            if pm_pts:
                pm_sorted = sorted(pm_pts, key=lambda x: x[0])
                pm_idx = 0
                last_pm: float | None = None
                for i, pt in enumerate(view.timeline):
                    pt_dt = fx_store.kickoff_to_utc(pt.captured_at)
                    if pt_dt is None:
                        continue
                    while pm_idx < len(pm_sorted) and pm_sorted[pm_idx][0] <= pt_dt:
                        last_pm = round(pm_sorted[pm_idx][1], 4)
                        pm_idx += 1
                    if last_pm is not None:
                        view.timeline[i] = pt.model_copy(
                            update={"polymarket_prob": last_pm}
                        )
        view.polymarket_synthesis = build_fixture_synthesis_view(
            pm_raw,
            fair_probs_90m=fair_probs,
            lag_seconds=lag_sec,
            lag_status=lag_status,
        )
        view.polymarket_shadow = build_shadow_market_views(
            duck_con,
            fixture_id=fixture_id,
            as_of=moment,
            fair_probs_90m=fair_probs,
            score_matrix=kernel_matrix,
        )
    _attach_research_full_markets_and_schedule(
        db,
        view,
        detail=detail,
        moment=moment,
        as_of_active=as_of is not None,
        fallback_matrix=matrix,
        loaded_calibration=(
            calibrated.load_calibration_artifact(
                settings.calibration_artifact_path, expected_model=calibrated.MODEL
            )
            if settings.calibration_artifact_path is not None
            else None
        ),
    )
    view.endogenous_features = _load_endogenous_features_view(
        db, settings, sid=sid, home_team=str(detail["home_team"])
    )
    return view


def _load_endogenous_features_view(
    db: sqlite3.Connection,
    settings: Settings,
    *,
    sid: str | None,
    home_team: str,
) -> EndogenousFeaturesView | None:
    """Attach venue cluster & PIT endogenous features when available."""
    from goalx_backend.data import venues as venues_mod  # noqa: PLC0415

    venue = venues_mod.resolve_venue(home_team, conn=db)
    travel_km: float | None = None
    h_rest: float | None = None
    a_rest: float | None = None
    rest_diff: float | None = None
    ref_name: str | None = None
    ref_n: int | None = None
    ref_pen: float | None = None
    ref_red: float | None = None
    if sid:
        with corpus_duckdb.reader(settings) as duck_con:
            if duck_con is not None:
                try:
                    row = duck_con.execute(
                        "SELECT away_travel_km, home_rest_hours, away_rest_hours, "
                        "rest_diff_hours, referee_name, referee_prior_matches, "
                        "referee_penalties_per_match, referee_red_cards_per_match "
                        "FROM endogenous_match_features WHERE sid = ? LIMIT 1",
                        [sid],
                    ).fetchone()
                except Exception:
                    row = None
                if row is not None:
                    travel_km = float(row[0]) if row[0] is not None else None
                    h_rest = float(row[1]) if row[1] is not None else None
                    a_rest = float(row[2]) if row[2] is not None else None
                    rest_diff = float(row[3]) if row[3] is not None else None
                    ref_name = str(row[4]) if row[4] is not None else None
                    ref_n = int(row[5]) if row[5] is not None else None
                    ref_pen = float(row[6]) if row[6] is not None else None
                    ref_red = float(row[7]) if row[7] is not None else None
    if venue is None and all(
        v is None for v in (travel_km, rest_diff, ref_pen, ref_red)
    ):
        return None
    return EndogenousFeaturesView(
        venue_name=venue.name if venue is not None else None,
        stadium_cluster=venue.stadium_cluster if venue is not None else None,
        away_travel_km=travel_km,
        home_rest_hours=h_rest,
        away_rest_hours=a_rest,
        rest_diff_hours=rest_diff,
        referee_name=ref_name,
        referee_prior_matches=ref_n,
        referee_penalty_rate=ref_pen,
        referee_red_card_rate=ref_red,
    )


_SHARP_BOOK_TOKENS = (
    "177",
    "104",
    "545",
    "47",
    "pinnacle",
    "crown",
    "sbobet",
    "betfair",
    "平博",
    "皇冠",
    "利记",
)
_MAINSTREAM_BOOK_TOKENS = (
    "281",
    "bet365",
    "williamhill",
    "william hill",
    "bwin",
    "unibet",
    "ladbrokes",
    "interwetten",
    "macauslot",
    "coral",
    "威廉",
    "立博",
    "澳彩",
)


def _classify_book_tier_group(book: str, name: str | None) -> BookGroupTier:
    tail = book.rsplit(":", 1)[-1].strip().lower()
    joined = f"{book} {name or ''}".lower()
    if tail in ("177", "104", "545", "3", "47") or any(
        tok in joined for tok in _SHARP_BOOK_TOKENS
    ):
        return "sharp"
    if tail == "281" or any(tok in joined for tok in _MAINSTREAM_BOOK_TOKENS):
        return "mainstream"
    return "other"


def _compute_rest_days(
    db: sqlite3.Connection,
    team_id: int,
    kickoff_utc: str,
) -> float | None:
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is None:
        return None
    prev_str = fx_store.previous_team_kickoff_utc(db, team_id, kickoff_utc)
    if prev_str is None:
        return None
    prev_dt = fx_store.kickoff_to_utc(prev_str)
    if prev_dt is None or prev_dt >= ko_dt:
        return None
    return round((ko_dt - prev_dt).total_seconds() / 86400.0, 1)


def _attach_research_full_markets_and_schedule(
    db: sqlite3.Connection,
    view: FixtureResearchView,
    *,
    detail: sqlite3.Row,
    moment: str,
    as_of_active: bool,
    fallback_matrix: ScoreMatrix | None,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> None:
    """Attach HHAD/TTG/CRS quotes + EV_lower and schedule rest context (WC-02)."""
    home_rest = _compute_rest_days(
        db, int(detail["home_team_id"]), str(detail["kickoff_utc"])
    )
    away_rest = _compute_rest_days(
        db, int(detail["away_team_id"]), str(detail["kickoff_utc"])
    )
    stage_raw = detail["stage"]
    motivation = (
        f"赛程阶段：{stage_raw}"
        if stage_raw is not None and str(stage_raw).strip()
        else None
    )
    view.half_npxg_card = view.half_npxg_card.model_copy(
        update={
            "home_rest_days": home_rest,
            "away_rest_days": away_rest,
            "motivation_note": motivation,
        }
    )

    active_matrix = fallback_matrix
    if view.kernel_lab is not None and (
        view.kernel_lab.lam_home > 0 and view.kernel_lab.lam_away > 0
    ):
        active_matrix = ScoreMatrix.from_lambdas(
            view.kernel_lab.lam_home,
            view.kernel_lab.lam_away,
            rho=view.kernel_lab.rho,
        )

    ko_dt = fx_store.kickoff_to_utc(view.kickoff_utc)
    moment_dt = fx_store.kickoff_to_utc(moment)
    pre_salestop = False
    if ko_dt is not None and moment_dt is not None:
        stop_ms = sale_clock.sale_stop_ms(int(ko_dt.timestamp() * 1000.0))
        pre_salestop = int(moment_dt.timestamp() * 1000.0) < stop_ms
    if moment_dt is not None:
        book = (
            decision.read_book(
                db, moment_dt, [view.fixture_id], loaded_calibration=loaded_calibration
            )
            if loaded_calibration is not None
            else decision.read_book(db, moment_dt, [view.fixture_id])
        )
        view.valuations = [e.value for e in book.values()]
    priced = [v for v in view.valuations if isinstance(v, Priced)]
    odds_bulk = fx_store.latest_odds_by_selection_bulk(
        db,
        [view.fixture_id],
        ["hhad", "ttg", "crs"],
        "sporttery",
        as_of=moment if as_of_active else None,
    )
    sales = {
        code: fx_store.latest_sale_status_asof(db, view.fixture_id, code, moment)
        for code in ("hhad", "ttg", "crs")
    }

    # HHAD
    hhad_latest = odds_bulk.get((view.fixture_id, "hhad"), {})
    hhad_ev = fx_store.latest_odds_evidence_asof(
        db, view.fixture_id, "hhad", moment, source="sporttery"
    )
    hhad_line = today.extract_goal_line(hhad_ev)
    if hhad_latest:
        hhad_sale = sales["hhad"]
        sale_state = str(hhad_sale["sale_state"]) if hhad_sale is not None else None
        single_el = (
            bool(hhad_sale["single_eligible"])
            if hhad_sale is not None and hhad_sale["single_eligible"] is not None
            else None
        )
        hhad_pickable = (
            bool(view.match_code)
            and pre_salestop
            and sale_state == "on_sale"
            and any(
                not v.reasons and v.market_code == "hhad" and v.goal_line == hhad_line
                for v in priced
            )
            and hhad_line is not None
        )
        hhad_prob: SelectionTriple | None = None
        hhad_ev_low: SelectionTriple | None = None
        if (
            active_matrix is not None
            and hhad_line is not None
            and float(hhad_line).is_integer()
        ):
            probs = active_matrix.hhad(hhad_line)
            hhad_prob = SelectionTriple(**{s: round(probs[s], 4) for s in SELECTIONS})
        vals = {
            v.selection_code: v
            for v in priced
            if v.market_code == "hhad"
            and v.goal_line == hhad_line
            and v.selection_code in hhad_latest
            and hhad_latest[v.selection_code][0] == v.quoted_odds
        }
        if vals:
            hhad_ev_low = SelectionTriple(**{s: v.ev_lower for s, v in vals.items()})
            hhad_prob = SelectionTriple(**{s: v.p_hat for s, v in vals.items()})
        view.hhad_quote = ResearchHhadQuoteView(
            goal_line=hhad_line,
            odds=SelectionTriple(
                **{s: hhad_latest.get(s, (None,))[0] for s in SELECTIONS}
            ),
            probability=hhad_prob,
            ev_lower=hhad_ev_low,
            single_eligible=single_el,
            sale_state=sale_state,
            pickable=hhad_pickable,
            updated_at=max((at for _, at in hhad_latest.values()), default=None),
        )

    # TTG & CRS
    for mkt_code, attr_name in (("ttg", "ttg_quote"), ("crs", "crs_quote")):
        latest = odds_bulk.get((view.fixture_id, mkt_code), {})
        odds_map = {sel: val[0] for sel, val in latest.items()}
        sale_row = sales[mkt_code]
        sale_state = str(sale_row["sale_state"]) if sale_row is not None else None
        single_el = (
            bool(sale_row["single_eligible"])
            if sale_row is not None and sale_row["single_eligible"] is not None
            else None
        )
        mkt_pickable = (
            bool(view.match_code)
            and pre_salestop
            and sale_state == "on_sale"
            and any(not v.reasons and v.market_code == mkt_code for v in priced)
            and bool(odds_map)
        )
        sels = (
            [
                ResearchGoalsSelectionView(**row)
                for row in goals_selection_rows(
                    active_matrix, mkt_code, odds_map, valuations=view.valuations
                )
            ]
            if active_matrix or odds_map
            else []
        )
        if sels:
            setattr(
                view,
                attr_name,
                ResearchGoalsQuoteView(
                    selections=sels,
                    single_eligible=single_el,
                    sale_state=sale_state,
                    pickable=mkt_pickable,
                    updated_at=max((at for _, at in latest.values()), default=None),
                ),
            )


def _build_kernel_lab(
    matrix: ScoreMatrix,
    payload: dict[str, object],
    consensus: ConsensusView | None,
    *,
    hhad_goal_line: float | None = None,
) -> ScoreMatrixLabView:
    raw_rho = payload.get("rho")
    rho = (
        float(raw_rho)
        if not isinstance(raw_rho, bool)
        and isinstance(raw_rho, (int, float))
        and math.isfinite(float(raw_rho))
        else 0.0
    )
    size = len(matrix.grid)
    grid_7x7 = [
        [round(matrix.grid[h][a], 5) for a in range(min(7, len(matrix.grid[h])))]
        for h in range(min(7, size))
    ]
    raw_margins: dict[str, float] = {str(d): 0.0 for d in range(-4, 5)}
    for h in range(size):
        for a in range(len(matrix.grid[h])):
            diff = max(-4, min(4, h - a))
            raw_margins[str(diff)] += matrix.grid[h][a]
    margins = {k: round(v, 5) for k, v in raw_margins.items()}
    lam_h = round(matrix.lam_home, 4)
    lam_a = round(matrix.lam_away, 4)
    log_s = round(
        math.log(max(matrix.lam_home, 1e-6)) - math.log(max(matrix.lam_away, 1e-6)), 4
    )
    log_tau = round(
        math.log(max(matrix.lam_home, 1e-6)) + math.log(max(matrix.lam_away, 1e-6)), 4
    )
    sigma_p = round(
        0.015 if (consensus is not None and not consensus.low_confidence) else 0.028,
        4,
    )
    return ScoreMatrixLabView(
        lam_home=lam_h,
        lam_away=lam_a,
        rho=round(rho, 4),
        alpha_ht=HALF_SPLIT,
        ht_source="prior",
        sigma_p=sigma_p,
        grid_7x7=grid_7x7,
        skellam_margins=margins,
        hhad_goal_line=hhad_goal_line,
        waterfall=[
            KernelWaterfallStep(
                label="模型先验 (ln λ)",
                delta_s=log_s,
                delta_tau=log_tau,
                kind="prior",
            ),
            KernelWaterfallStep(
                label="基本面残差",
                delta_s=0.0,
                delta_tau=0.0,
                kind="fundamental",
            ),
            KernelWaterfallStep(
                label="合计强度 (ln λ)",
                delta_s=log_s,
                delta_tau=log_tau,
                kind="total",
            ),
        ],
    )


_PINNACLE_1X2_IDS = frozenset({"177", "srct:1x2:177", "pinnacle"})
_CROWN_1X2_IDS = frozenset({"545", "srct:1x2:545", "crown"})


def _latest_sharp_probs(
    books: list[BookQuoteView],
) -> tuple[float | None, float | None]:
    pin_prob: float | None = None
    crown_prob: float | None = None
    for b in books:
        h, d, a = b.odds.h, b.odds.d, b.odds.a
        if h is None or d is None or a is None or min(h, d, a) <= 1.0:
            continue
        p_h = om.shin_implied((h, d, a))[0]
        key = b.book.strip().lower()
        if key in _PINNACLE_1X2_IDS:
            pin_prob = round(p_h, 4)
        elif key in _CROWN_1X2_IDS:
            crown_prob = round(p_h, 4)
    return pin_prob, crown_prob


def _build_research_timeline(
    db: sqlite3.Connection,
    fixture_id: int,
    kickoff_utc: str,
    moment: str,
    books: list[BookQuoteView],
) -> tuple[list[MultiMarketTimelinePoint], list[TimelineAnchorEvent]]:
    pin_prob, crown_prob = _latest_sharp_probs(books)
    moment_dt = fx_store.kickoff_to_utc(moment)
    moment_ts = moment_dt.timestamp() if moment_dt is not None else float("inf")
    timeline: list[MultiMarketTimelinePoint] = []
    for row in fx_store.odds_history(db, fixture_id, "had", source="sporttery"):
        if str(row["selection_code"]) != "h":
            continue
        odds_val = float(row["odds"])
        if not math.isfinite(odds_val) or odds_val <= 1.0:
            continue
        obs_str = str(row["observed_at"] or row["captured_at"])
        obs_dt = fx_store.kickoff_to_utc(obs_str)
        if obs_dt is None or obs_dt.timestamp() > moment_ts:
            continue
        # 历史点仅记录真实竞彩轨迹；不将最新尖锐锚平铺回填历史
        timeline.append(
            MultiMarketTimelinePoint(
                captured_at=obs_str,
                pinnacle_prob=None,
                crown_prob=None,
                jc_prob=round(1.0 / odds_val, 4),
            )
        )
    timeline = today.downsample_evenly(timeline, 120)
    # 仅在末点（当前快照时刻）附着当前尖锐锚参考读数
    if timeline and (pin_prob is not None or crown_prob is not None):
        last = timeline[-1]
        timeline[-1] = MultiMarketTimelinePoint(
            captured_at=last.captured_at,
            pinnacle_prob=pin_prob,
            crown_prob=crown_prob,
            jc_prob=last.jc_prob,
        )

    anchors: list[TimelineAnchorEvent] = []
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is not None:
        anchors.append(
            TimelineAnchorEvent(
                at=(ko_dt - timedelta(minutes=75)).isoformat(),
                label="-75m 官方首发",
                kind="lineup_75m",
            )
        )
        stop_ms = sale_clock.sale_stop_ms(int(ko_dt.timestamp() * 1000))
        anchors.append(
            TimelineAnchorEvent(
                at=datetime.fromtimestamp(stop_ms / 1000.0, tz=UTC).isoformat(),
                label="SaleStop 停售锚",
                kind="salestop",
            )
        )
    return timeline, anchors


# ---------------------------------------------------------------------------
# MD-03: 单场人工研判笔记 API（workstation.sqlite, RPO=0, append-only）
# ---------------------------------------------------------------------------


class FixtureNoteView(BaseModel):
    """单场人工研判笔记读模型（严格只读记录，不反向参与概率/资格裁决）。"""

    id: int
    fixture_id: int
    note_kind: Literal["prematch", "postmatch"]
    body: str
    created_at: str


class FixtureNoteCreate(BaseModel):
    """追加单场人工研判笔记输入。"""

    note_kind: Literal["prematch", "postmatch"] = "prematch"
    body: str = Field(min_length=1, max_length=4000)


@router.get(
    "/{fixture_id}/notes",
    summary="单场人工研判笔记列表(支持 as_of PIT 过滤)",
    response_model=list[FixtureNoteView],
    responses={
        404: {"description": "fixture 不存在"},
        422: {"description": "as_of 缺少时区信息或格式非法"},
    },
)
def get_fixture_notes(
    fixture_id: int,
    db: ReadOnlyDbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
) -> list[FixtureNoteView]:
    """返回单场 RPO=0 人工研判笔记（支持 PIT as_of 截断）。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    _, cutoff_iso = _resolve_as_of(as_of)
    rows = bt_store.list_fixture_notes(
        db,
        fixture_id=fixture_id,
        as_of=cutoff_iso if as_of is not None else None,
    )
    return [
        FixtureNoteView(
            id=int(row["id"]),
            fixture_id=int(row["fixture_id"]),
            note_kind="postmatch"
            if str(row["note_kind"]) == "postmatch"
            else "prematch",
            body=str(row["body"]),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


@router.post(
    "/{fixture_id}/notes",
    summary="追加单场人工研判笔记(RPO=0, append-only)",
    response_model=FixtureNoteView,
    status_code=201,
    responses={
        404: {"description": "fixture 不存在"},
        422: {"description": "笔记正文为空或格式非法"},
    },
)
def create_fixture_note(
    fixture_id: int,
    payload: FixtureNoteCreate,
    db: DbDep,
) -> FixtureNoteView:
    """追加一条单场人工研判笔记（append-only，写入工作台 RPO=0 库）。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    cleaned = payload.body.strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="笔记正文不能为空")
    created_at = datetime.now(tz=UTC).isoformat(timespec="seconds")
    with atomic(db):
        row = bt_store.insert_fixture_note(
            db,
            fixture_id=fixture_id,
            note_kind=payload.note_kind,
            body=cleaned,
            created_at=created_at,
        )
    return FixtureNoteView(
        id=int(row["id"]),
        fixture_id=int(row["fixture_id"]),
        note_kind="postmatch" if str(row["note_kind"]) == "postmatch" else "prematch",
        body=str(row["body"]),
        created_at=str(row["created_at"]),
    )


# ---------------------------------------------------------------------------
# PEVE-10 / Ex-E10: 单场「竞彩 vs 传统足彩池 vs Polymarket」三场域策略路由对照
# ---------------------------------------------------------------------------


class JingcaiRoutingCardView(BaseModel):
    """竞彩固定赔率场域路由摘要（只读）。"""

    listed: bool = False
    sale_state: str | None = None
    is_single: bool = False
    business_date: str | None = None
    had_odds: SelectionTriple | None = None
    hhad_goal_line: float | None = None
    hhad_odds: SelectionTriple | None = None
    best_ev_lower: float | None = None
    best_selection: str | None = None
    cross_pool_route: Literal["direct", "dominant_synthetic_route"] | None = None
    cross_pool_advantage_yuan: float | None = None
    parlay_advice: str | None = None
    note: str = ""


class PoolRoutingCardView(BaseModel):
    """传统足彩奖池场域路由摘要（只读，复用 Ticket 07 排平 30 与避鬼判据）。"""

    listed: bool = False
    games: list[str] = Field(default_factory=list)
    period_no: str | None = None
    match_seq: int | None = None
    share_source: str | None = None
    p_over_s: SelectionTriple | None = None
    anti_draw_verdict: (
        Literal["anti_draw_split_30", "anti_draw_shield", "neutral"] | None
    ) = None
    recommended_digit_code: str | None = None
    is_ghost_favorite: bool = False
    advice: str | None = None
    note: str = ""


class PolymarketRoutingCardView(BaseModel):
    """Polymarket 微观结构场域路由摘要（只读，复用 Ticket 08/09）。"""

    listed: bool = False
    market_count: int = 0
    primary_semantics: str | None = None
    comparable_to_90m_had: bool = False
    best_channel: str | None = None
    best_vwap_500: float | None = None
    net_edge_500: float | None = None
    lag_seconds: float | None = None
    lag_status: str = "unavailable"
    maker_status: str = "unavailable"
    merge_arb_edge: float | None = None
    note: str = ""


class ThreeVenueRoutingView(BaseModel):
    """单场三场域博弈策略路由对照视图（严格只读，零下单）。"""

    fixture_id: int
    match_code: str | None = None
    home_team: str
    away_team: str
    competition: str
    kickoff_utc: str
    as_of: str
    recommended_primary_venue: Literal["jingcai", "pool", "polymarket", "none"] = "none"
    summary_reason: str = ""
    jingcai: JingcaiRoutingCardView
    pool: PoolRoutingCardView
    polymarket: PolymarketRoutingCardView


def _build_jingcai_routing_card(
    db: sqlite3.Connection,
    fixture_id: int,
    detail: sqlite3.Row,
    moment: str,
) -> JingcaiRoutingCardView:
    raw_mc = detail["match_code"]
    raw_bdate = detail["business_date"]
    if raw_mc is None:
        return JingcaiRoutingCardView(
            listed=False,
            sale_state="not_listed",
            note="本场未开列竞彩固定赔率",
        )
    is_single = bool(detail["is_single"])
    sale_row = fx_store.latest_sale_status_asof(db, fixture_id, "had", moment)
    sale_state = str(sale_row["sale_state"]) if sale_row is not None else "unknown"
    had_raw = fx_store.latest_odds_by_selection_asof(
        db, fixture_id, "had", "sporttery", moment
    )
    had_map = {sel: val[0] for sel, val in had_raw.items() if sel in SELECTIONS}
    had_odds = (
        SelectionTriple(**{s: had_map.get(s) for s in SELECTIONS}) if had_map else None
    )
    hhad_raw = fx_store.latest_odds_by_selection_asof(
        db, fixture_id, "hhad", "sporttery", moment
    )
    hhad_ev = fx_store.latest_odds_evidence_asof(
        db, fixture_id, "hhad", moment, source="sporttery"
    )
    hhad_line = today.extract_goal_line(hhad_ev)
    hhad_map = {sel: val[0] for sel, val in hhad_raw.items() if sel in SELECTIONS}
    hhad_odds = (
        SelectionTriple(**{s: hhad_map.get(s) for s in SELECTIONS})
        if hhad_map
        else None
    )

    cross_route: Literal["direct", "dominant_synthetic_route"] | None = None
    cross_adv: float | None = None
    if (
        len(had_map) == 3  # noqa: PLR2004
        and len(hhad_map) == 3  # noqa: PLR2004
        and hhad_line in (-1.0, 1.0)
    ):
        gl: parlay_optimizer.CrossPoolGoalLine = -1 if hhad_line == -1.0 else 1
        best_dom: parlay_optimizer.CrossPoolDominanceResult | None = None
        for side in ("h", "a"):
            res = parlay_optimizer.check_cross_pool_dominance(
                fixture_id=fixture_id,
                goal_line=gl,
                direct_side=side,
                had_odds=had_map,
                hhad_odds=hhad_map,
                budget_yuan=100,
            )
            if best_dom is None or res.advantage_yuan > best_dom.advantage_yuan:
                best_dom = res
        if best_dom is not None:
            cross_route = best_dom.recommended_route
            cross_adv = round(best_dom.advantage_yuan, 2)

    if sale_state == "stopped":
        advice = "已过 22:00 SaleStop 停售，竞彩不可交易"
    elif cross_route == "dominant_synthetic_route" and cross_adv is not None:
        advice = f"跨池合成占优（较直购多返 ¥{cross_adv:.2f}/百元）"
    elif is_single:
        advice = "支持单关；仍须以税后 EV_lower > 0 与尖锐盘不逆向恶化为准"
    else:
        advice = "非单固需 2串1 配腿，优先关注跨期免税计税组与错时期权"
    return JingcaiRoutingCardView(
        listed=True,
        sale_state=sale_state,
        is_single=is_single,
        business_date=str(raw_bdate) if raw_bdate is not None else None,
        had_odds=had_odds,
        hhad_goal_line=hhad_line,
        hhad_odds=hhad_odds,
        cross_pool_route=cross_route,
        cross_pool_advantage_yuan=cross_adv,
        parlay_advice=advice,
        note=(
            "在售（对庄固定赔率，严守 SaleStop 与 ¥2 偶数元规则）"
            if sale_state == "on_sale"
            else advice
        ),
    )


def _build_pool_routing_card(
    db: sqlite3.Connection,
    fixture_id: int,
    moment: str,
    *,
    expected_total_goals: float | None = None,
) -> PoolRoutingCardView:
    listings = pool_store.pool_listings_for_fixtures(db, [fixture_id]).get(
        fixture_id, []
    )
    if not listings:
        return PoolRoutingCardView(listed=False, note="未列入当期传统足彩奖池名单")
    games = sorted({str(item["game"]) for item in listings})
    primary = next(
        (item for item in listings if item["game"] in ("pick9", "ttt14")),
        listings[0],
    )
    game = str(primary["game"])
    period_no = str(primary["period"])
    raw_slot = primary["slot_no"]
    if isinstance(raw_slot, bool) or not isinstance(raw_slot, (int, str)):
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            note="已列期但场序无效",
        )
    match_seq = int(raw_slot)
    pid = pool_store.pool_period_id(db, game, period_no)
    if pid is None:
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            note="已列期但期次元数据暂缺",
        )
    views = pool_store.match_views(db, pid, moment)
    target = next((v for v in views if v.match_seq == match_seq), None)
    if target is None:
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            note="已列期但对阵快照暂缺",
        )
    pool_to_had = {"3": "h", "1": "d", "0": "a", "h": "h", "d": "d", "a": "a"}
    shares_map = {
        pool_to_had[sel.code]: float(sel.share)
        for sel in target.selections
        if sel.code in pool_to_had and sel.share is not None and sel.share > 0.0
    }
    probs_map = {
        pool_to_had[sel.code]: float(sel.prob)
        for sel in target.selections
        if sel.code in pool_to_had and sel.prob is not None
    }
    share_source = next(
        (sel.share_source for sel in target.selections if sel.share_source != "none"),
        "none",
    )
    if set(probs_map) != set(SELECTIONS) or set(shares_map) != set(SELECTIONS):
        return PoolRoutingCardView(
            listed=True,
            games=games,
            period_no=period_no,
            match_seq=match_seq,
            share_source=share_source,
            note="公众份额或概率尚未齐备，待实测或 P1 结构份额到位后再作排平判定",
        )
    ann = pool_strategy.classify_anti_draw_split(
        probs_map,
        shares_map,
        match_seq=match_seq,
        expected_total_goals=expected_total_goals,
    )
    return PoolRoutingCardView(
        listed=True,
        games=games,
        period_no=period_no,
        match_seq=match_seq,
        share_source=share_source,
        p_over_s=SelectionTriple(
            h=round(ann.r_h, 3), d=round(ann.r_d, 3), a=round(ann.r_a, 3)
        ),
        anti_draw_verdict=ann.verdict,
        recommended_digit_code=ann.recommended_digit_code,
        is_ghost_favorite=ann.is_ghost_favorite,
        advice=ann.reason,
        note=f"{game} 第 {period_no} 期 #{match_seq}（份额源：{share_source}）",
    )


_VELOCITY_PULL_THRESHOLD_PP = 1.2


def _resolve_maker_status(
    kickoff_utc: str,
    moment_dt: datetime,
    max_abs_velocity_pp_per_15m: float | None,
) -> str:
    has_velocity_pull = (
        max_abs_velocity_pp_per_15m is not None
        and max_abs_velocity_pp_per_15m >= _VELOCITY_PULL_THRESHOLD_PP
    )
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is not None:
        mins_to_ko = (ko_dt - moment_dt).total_seconds() / 60.0
        if 55.0 <= mins_to_ko <= 80.0:  # noqa: PLR2004
            return "lineup_window_pull"
        if mins_to_ko < 0.0:
            return "unavailable"
    return "velocity_pull" if has_velocity_pull else "active_quoting"


def _build_polymarket_routing_card(
    duck_con: quote_evidence.DuckCon | None,
    fixture_id: int,
    kickoff_utc: str,
    moment: str,
    moment_dt: datetime,
    *,
    fair_probs_90m: Mapping[str, float] | None = None,
    max_abs_velocity_pp_per_15m: float | None = None,
) -> PolymarketRoutingCardView:
    raw_rows = pm.read_polymarket_shadow_rows(
        duck_con, fixture_id=fixture_id, as_of=moment
    )
    if not raw_rows:
        return PolymarketRoutingCardView(
            listed=False,
            lag_status="unavailable",
            maker_status="unavailable",
            note="本场尚无已录制 Polymarket 合约快照",
        )
    syn = pmr.synthesize_90m_3way_group(raw_rows, fair_probs_90m=fair_probs_90m)
    merge_edge: float | None = None
    ref_notional = 500.0
    notional_tol = 0.01
    for band in syn.overround_ladder:
        if (
            abs(band.notional_usdc - ref_notional) < notional_tol
            and band.merge_arb_edge is not None
        ):
            merge_edge = band.merge_arb_edge
            break
    maker_status = _resolve_maker_status(
        kickoff_utc, moment_dt, max_abs_velocity_pp_per_15m
    )

    if not syn.comparable_to_90m_had:
        note = f"非 90m_3way（{syn.primary_semantics}）已按语义锁隔离"
        lag_status = "semantic_isolated"
    elif merge_edge is not None and merge_edge > 0.0:
        note = f"检测到三向合并套利空间 +{merge_edge * 100:.2f}pp（扣费后）"
        lag_status = "no_sharp_jump"
    else:
        note = f"已收录 {len(raw_rows)} 条 90m_3way 合约（只读影子监控）"
        lag_status = "no_sharp_jump"
    return PolymarketRoutingCardView(
        listed=True,
        market_count=len(raw_rows),
        primary_semantics=syn.primary_semantics,
        comparable_to_90m_had=syn.comparable_to_90m_had,
        best_channel=syn.best_side_label,
        best_vwap_500=syn.best_vwap_500,
        net_edge_500=syn.best_net_edge_500,
        lag_seconds=None,
        lag_status=lag_status,
        maker_status=maker_status,
        merge_arb_edge=merge_edge,
        note=note,
    )


@router.get(
    "/{fixture_id}/venue-routing",
    summary="单场三场域策略路由对照卡(竞彩/传统足彩池/Polymarket, 只读)",
    response_model=ThreeVenueRoutingView,
    responses={
        404: {"description": "fixture 不存在"},
        422: {"description": "as_of 缺少时区信息或格式非法"},
    },
)
def get_fixture_venue_routing(
    request: Request,
    fixture_id: int,
    db: ReadOnlyDbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
) -> ThreeVenueRoutingView:
    """并列返回同一 Fixture 在三大场域的最优博弈策略路由（严格只读，零下单）。"""
    detail = fx_store.fixture_detail(db, fixture_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    moment_dt, moment = _resolve_as_of(as_of)
    ko_str = str(detail["kickoff_utc"])
    jingcai = _build_jingcai_routing_card(db, fixture_id, detail, moment)
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id, as_of=moment)
    comp_tier = classify_competition_liquidity_tier(str(detail["competition_name"]))
    with corpus_duckdb.reader(settings) as duck_con:
        kernel_had, kernel_matrix, kernel_tau, kernel_vel = (
            live_pricing.solve_fixture_routing_kernel(
                db,
                duck_con,
                fixture_id=fixture_id,
                sid=sid,
                kickoff_utc=ko_str,
                competition_tier=comp_tier,
                as_of=moment_dt,
            )
        )
        sharp_had = kernel_had if kernel_matrix is not None else None
        pm_card = _build_polymarket_routing_card(
            duck_con,
            fixture_id,
            ko_str,
            moment,
            moment_dt,
            fair_probs_90m=sharp_had,
            max_abs_velocity_pp_per_15m=kernel_vel,
        )
    pool_card = _build_pool_routing_card(
        db, fixture_id, moment, expected_total_goals=kernel_tau
    )

    primary: Literal["jingcai", "pool", "polymarket", "none"] = "none"
    reason = "三大场域暂无明显可执行正边际信号，保持观望"
    if pm_card.merge_arb_edge is not None and pm_card.merge_arb_edge > 0.0:
        primary = "polymarket"
        reason = f"Polymarket 三向合并套利 +{pm_card.merge_arb_edge * 100:.2f}pp"
    elif (
        jingcai.listed
        and jingcai.sale_state == "on_sale"
        and jingcai.cross_pool_route == "dominant_synthetic_route"
    ):
        primary = "jingcai"
        reason = "竞彩跨池合成占优，优先评估在售合成通道"
    elif pool_card.listed and (
        pool_card.anti_draw_verdict == "anti_draw_split_30"
        or pool_card.is_ghost_favorite
    ):
        primary = "pool"
        reason = (
            "传统足彩触发排平 30 双选优势"
            if pool_card.anti_draw_verdict == "anti_draw_split_30"
            else "传统足彩提示虚热豪门鬼场，宜弃选或防冷"
        )
    elif pm_card.listed and pm_card.comparable_to_90m_had:
        primary = "polymarket"
        reason = "Polymarket 具备可比 90m_3way 流动性（支持只读影子观察）"
    elif jingcai.listed and jingcai.sale_state == "on_sale":
        primary = "jingcai"
        reason = "仅竞彩在售，按税后 EV_lower 与配腿规则决策"

    raw_mc = detail["match_code"]
    return ThreeVenueRoutingView(
        fixture_id=fixture_id,
        match_code=str(raw_mc) if raw_mc is not None else None,
        home_team=str(detail["home_team"]),
        away_team=str(detail["away_team"]),
        competition=str(detail["competition_name"]),
        kickoff_utc=ko_str,
        as_of=moment,
        recommended_primary_venue=primary,
        summary_reason=reason,
        jingcai=jingcai,
        pool=pool_card,
        polymarket=pm_card,
    )
