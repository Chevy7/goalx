"""场次轴 API：竞彩场次对照表、赔率时序与单场研究视图(票 22 / wb-01 / wb-02)。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from datetime import date as date_
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from goalx_backend.api.deps import ReadOnlyDbDep, WritablePeersDbDep, get_db
from goalx_backend.api.fixture_research import (
    build_fixture_research_view,
)
from goalx_backend.api.fixture_routing import (
    _attach_venue_listings,
    _filter_rows_by_venue,
    build_fixture_venue_routing_view,
    build_had_quote_verdict_view,
)
from goalx_backend.api.fixture_schemas import (
    MAX_WINDOW_DAYS,
    DeskWindowMode,
    FixtureNoteCreate,
    FixtureNoteView,
    FixtureResearchView,
    HadQuoteVerdictView,
    HalfNpxgCardView,  # noqa: F401
    KernelWaterfallStep,  # noqa: F401
    LineupPlayerView,  # noqa: F401
    ManualJoinPayload,
    MultiMarketTimelinePoint,  # noqa: F401
    OddsSnapshotView,
    ScoreMatrixLabView,  # noqa: F401
    ThreeVenueRoutingView,
    TimelineAnchorEvent,  # noqa: F401
    VenueFilter,
)
from goalx_backend.betting import (
    bucket_face,
    live_pricing,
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
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data.quote_evidence import (
    DEFAULT_FRESHNESS_SECONDS,
    DEFAULT_PAIR_GAP_SECONDS,
)
from goalx_backend.data.today import (
    NoCandidateAttribution,
    TodayFixtureView,
    build_today_view,
)
from goalx_backend.db import atomic
from goalx_backend.db import connect as db_connect
from goalx_backend.modelling import calibrated, team_align
from goalx_backend.models import IsoTimestamp

router = APIRouter(prefix="/api/v1/fixtures", tags=["fixtures"])


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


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


def _reference_db_path(db: sqlite3.Connection, settings: Settings) -> Path | None:
    """Resolve attached v2 ``reference.sqlite`` path for watermark signatures."""
    for row in db.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "reference" and row[2]:
            return Path(str(row[2]))
    if (
        settings.db_path.name == "workstation.sqlite"
        and settings.db_path.parent.name == "workstation"
    ):
        return settings.db_path.parent.parent / "reference" / "reference.sqlite"
    return None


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
    ref_db_path = _reference_db_path(db, settings)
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
        f"|rf={_db_file_sig(ref_db_path) if ref_db_path is not None else 'none'}"
    )
    adj_db_path = (
        ref_db_path
        if (ref_db_path is not None and ref_db_path.exists())
        else settings.research_db_path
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
                f"{jc_srct_identity.adjudication_watermark(adj_db_path)}"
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
    cal_health = calibrated.inspect_calibration_artifact(
        settings.calibration_artifact_path, now=moment_dt
    )
    blocking_reasons: list[str] = []
    if cal_health.diagnostic_only and cal_health.reason:
        blocking_reasons.append(cal_health.reason)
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
                blocking_reasons=blocking_reasons,
            )
    with corpus_duckdb.reader(settings) as duck_con:
        rows = build_today_view(
            db, start, days=days, as_of=moment, duck_con=duck_con, sporttery_only=True
        )
        loaded_cal = (
            calibrated.load_calibration_artifact(
                settings.calibration_artifact_path, expected_model=calibrated.MODEL
            )
            if settings.calibration_artifact_path is not None
            else None
        )
        live_pricing.enrich_today_fixtures_with_kernel(
            db,
            duck_con,
            rows,
            as_of=moment_dt,
            loaded_calibration=loaded_cal,
            raw_root=settings.observations_dir,
            record_outage_alerts=False,
        )
        return today.no_candidate_attribution(
            db,
            rows,
            start,
            as_of=moment,
            market_code=market_code,
            days=days,
            corpus_reader="ok" if duck_con is not None else "degraded",
            blocking_reasons=blocking_reasons,
        )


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
    return build_had_quote_verdict_view(
        fixture_id,
        db,
        as_of=as_of,
        freshness_seconds=freshness_seconds,
        max_pair_gap_seconds=max_pair_gap_seconds,
    )


@router.get(
    "/{fixture_id}/research",
    summary="单场研究页读模型",
    response_model=FixtureResearchView,
    responses={404: {"description": "fixture 不存在或无竞彩销售编号"}},
)
def get_fixture_research(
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
    return build_fixture_research_view(request, fixture_id, db, as_of)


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
    return build_fixture_venue_routing_view(request, fixture_id, db, as_of)
