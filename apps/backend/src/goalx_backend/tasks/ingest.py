"""External capture, sync, and corpus maintenance tasks."""

from __future__ import annotations

import json
import resource
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import duckdb
import httpx
from loguru import logger

from goalx_backend.betting.funnel import (
    TRACK2_OFFSETS,
    Track2Capture,
    has_track2_snapshot,
    record_track2_snapshot,
    rederive_purchasable,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    coach_changes,
    coach_crosscheck,
    corpus_duckdb,
    formations,
    mapping,
    pedigree,
    quote_evidence,
    reconcile,
    srct_tenure_reconcile,
    srct_tenure_silver,
    tm_player_identity,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    clubelo,
    corpus_diff,
    draw_publish,
    fdhist,
    fotmob,
    guardian,
    held_audit,
    news_pit,
    oddsapi,
    openfootball,
    polymarket,
    propline,
    sporttery,
    srcb,
    srct,
    srct_night,
    srct_prematch,
    srct_results,
    srct_shift,
    srct_silver,
    srct_tenure,
    tm_coach,
    understat,
    uniform,
    weather,
    zucai_official,
)
from goalx_backend.data.ingest.shell import browser_ssl_context, polite_client
from goalx_backend.data.quote_evidence import (
    bind_quote_reads,
)
from goalx_backend.data.team_aliases import (
    alias_index,
    clubelo_alias_for_team,
    sync_tm_club_aliases,
)
from goalx_backend.data.team_aliases import (
    trusted_alias_sets as team_align_trusted_sets,
)
from goalx_backend.db import (
    connect,
    current_version,
    migrate,
    table_exists,
    utc_now_iso,
)
from goalx_backend.evaluation import (
    accuracy,
)
from goalx_backend.llm.collect import collect_pool_intel
from goalx_backend.llm.collect import stats_dict as intel_stats_dict
from goalx_backend.llm.okooo_formation import collect_injury_intel, injury_stats_dict
from goalx_backend.llm.sina_intel import collect_sina_injury_intel, sina_stats_dict
from goalx_backend.tasks._shared import (
    _SENTINEL_BUSY_TIMEOUT_MS,
    _diff_temp_dir,
    _run_segment_in_child,
    _write_jsonl,
    corpus_anchor,
    pkg_attr,
    task_conn,
)
from goalx_backend.tasks.identity import (
    _DEFAULT_MAPPING_SYNC,
    mapping_sync,
)
from goalx_backend.tasks.materialize import (
    _DEFAULT_SRCT_REMAT_RUN,
    srct_remat_run,
)


def jingcai_snapshot(settings: Settings | None = None) -> sporttery.IngestStats:
    """竞彩全玩法快照：原始证据落盘 + append-only 入库（票 35）。"""
    active = settings or pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)(active) as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        return sporttery.capture_jingcai(
            conn, active, client, raw_root=active.observations_dir
        )


def eu_odds_snapshot() -> oddsapi.OddsIngestStats:
    """欧赔采集 + 竞彩 join + 逐请求 credit 记账（超预算抛 CreditBudgetExceeded）。"""
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        return oddsapi.fetch_and_store_odds(
            conn, settings, client, raw_root=settings.observations_dir
        )


def propline_capture() -> propline.ProplineRunStats:
    """
    PropLine 手动快照（2026-11-01 票 06 裁决：留库 + manual CLI 入口）。

    三源停采后无调度入口——本入口保住备用重启能力（美洲/日职覆盖），
    日限额护栏由 provider 侧 429 fail-closed 保证。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        return propline.fetch_and_store_odds(
            conn, settings, client, raw_root=settings.observations_dir
        )


def eu_odds_closing(window_minutes: int = 35) -> dict[str, object]:
    """收盘窗口尽力快照（票 32/35）：与常规采集共享月预算（同一记账路径）。"""
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        stats = oddsapi.fetch_closing_window(
            conn,
            settings,
            client,
            window_minutes=window_minutes,
            raw_root=settings.observations_dir,
        )
    # 三键口径 = 旧 flow 返回面（票 03 不变量：载荷形状不变）
    return {
        "events": stats.events,
        "snapshots": stats.snapshots,
        "credits_used": stats.credits_used,
    }


def fd_history_import() -> fdhist.HistImportStats:
    """导入五大 2023-26 历史底座（幂等可重跑）。"""
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        return fdhist.import_history(conn, settings, client)


def _has_closing_fixture(
    conn: sqlite3.Connection, now_utc: datetime, *, horizon_minutes: int
) -> bool:
    """True if any on-sale fixture is within ``horizon_minutes`` of SaleStop."""
    from goalx_backend.data import sale_clock  # noqa: PLC0415

    kickoffs = fx_store.on_sale_kickoffs(conn)
    now_ms = int(now_utc.timestamp() * 1000)
    horizon_ms = horizon_minutes * 60 * 1000
    for ko_raw in kickoffs:
        try:
            ko = datetime.fromisoformat(ko_raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=UTC)
        stop_ms = sale_clock.sale_stop_ms(int(ko.timestamp() * 1000))
        if 0 <= stop_ms - now_ms <= horizon_ms:
            return True
    return False


def _in_golden_sale_window(conn: sqlite3.Connection, now_utc: datetime) -> bool:
    """True during 19:30–22:05 CST or when any on-sale fixture is ≤90m from SaleStop."""
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    cst = now_utc.astimezone(ZoneInfo("Asia/Shanghai"))
    hm = cst.hour * 60 + cst.minute
    if 19 * 60 + 30 <= hm <= 22 * 60 + 5:
        return True
    return _has_closing_fixture(conn, now_utc, horizon_minutes=90)


def odds_anchor_dense(*, now: datetime | None = None) -> dict[str, object]:
    """
    停售加密探测 + 开售锚轮询（v4 Ticket 02 黄金窗 */2 节能节流）。

    黄金窗（北京时间 19:30–22:05）或任一在售场次距有效 SaleStop ≤ 90m 时
    每 2 分钟执行一拍；空窗仅在 minute % 10 == 0 执行，其余拍跳过零请求。
    """
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    resolved_now = (now or datetime.now(UTC)).astimezone(UTC)
    cst = resolved_now.astimezone(ZoneInfo("Asia/Shanghai"))
    settings = pkg_attr("get_settings", get_settings)()
    with pkg_attr("task_conn", task_conn)() as conn:
        daytime_on_sale_due = cst.minute % 4 == 0 and bool(
            fx_store.on_sale_kickoffs(conn)
        )
        if (
            cst.minute % 10 != 0
            and not daytime_on_sale_due
            and not sporttery.is_official_poll_due(resolved_now)
            and not _in_golden_sale_window(conn, resolved_now)
        ):
            return {
                "skipped": "off_peak_beat",
                "sale_stop_probe": {"candidates": 0, "stopped": 0},
            }
        with pkg_attr("polite_client", polite_client)() as client:
            try:
                probe = sporttery.probe_sale_stops(
                    conn,
                    settings,
                    client,
                    raw_root=settings.observations_dir,
                    now=resolved_now if now is not None else None,
                )
            except (httpx.HTTPError, ValueError, sqlite3.Error) as exc:
                logger.warning(
                    "sale probe degraded（{}）：本拍停售检测/开售轮询让位", exc
                )
                probe = sporttery.SaleStopProbe()
        canonical_frozen = 0
        if _has_closing_fixture(conn, resolved_now, horizon_minutes=10):
            from goalx_backend.tasks.evaluation import (  # noqa: PLC0415
                _freeze_canonical_at_anchor,
            )

            try:
                canonical_stats = _freeze_canonical_at_anchor(
                    conn, cutoff_at=resolved_now.isoformat(timespec="seconds")
                )
                canonical_frozen = canonical_stats["frozen"]
            except (sqlite3.Error, ValueError) as exc:
                logger.warning("pre-SaleStop canonical freeze skipped: {}", exc)
    return {
        "sale_stop_probe": {
            "candidates": probe.candidates,
            "stopped": len(probe.stopped),
        },
        "canonical_frozen": canonical_frozen,
    }


def _isolated_anchor_pull(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    anchor: str,
    targets: list[tuple[str, str]],
) -> oddsapi.OddsIngestStats:
    """
    单腿锚拉取（票 47）：异常降级为零统计不炸整跑（本拍放弃，下拍兜底）。

    已知残留：停售迁移已被消费而锚拉取失败时，该场决策锚缺失（30 分钟
    closing 循环只兜底开球前 35 分钟内的场次）——传输层 3 次重试后仍
    失败属罕见，接受并留痕日志。
    """
    try:
        return oddsapi.fetch_anchor_snapshots(
            conn,
            settings,
            client,
            anchor=anchor,
            targets=targets,
            raw_root=settings.observations_dir,
        )
    except (oddsapi.CreditBudgetExceeded, httpx.HTTPError) as exc:
        logger.warning("anchor pull {} failed (leg degraded): {}", anchor, exc)
        return oddsapi.OddsIngestStats()


def compact_silver(*, today_utc: date | None = None) -> dict[str, object]:
    """Atomically compact completed ``obs_date < today_utc`` Silver partitions."""
    from goalx_backend.data import silver_compaction  # noqa: PLC0415

    settings = pkg_attr("get_settings", get_settings)()
    store = CorpusStore(settings.corpus_root)
    try:
        report = silver_compaction.compact_silver_partitions(store, today_utc=today_utc)
        return report.as_dict()
    finally:
        store.close()


def srcb_collect() -> dict[str, object]:
    """
    源B变化时序采集（票 49 采集先行，2026-09-21 用户裁决）。

    低频回溯式：未开赛彩池场次（36h 窗）× 17 核心 pid，每日两拍；连续
    拉取并集自然积累完整路径。只攒语料不接消费端——mid↔fixture 身份
    绑定与交叉验证属票 49 后半程。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        upcoming = srcb.upcoming_pool_mids(
            conn, now_utc=datetime.now(UTC).isoformat(timespec="seconds")
        )
        stats = srcb.collect_srcb_changes(
            conn, settings, client, mids=[m["mid"] for m in upcoming]
        )
    return {
        "mids": len(stats.mids),
        # infohub 段拒发数（审计批D #8）：>0 即 alias 面仍在窗外流动
        "non_okooo_mids": stats.non_okooo_mids,
        "requests": stats.requests,
        "rows_added": stats.rows_added,
        "rows_absorbed": stats.rows_absorbed,
        "failed": len(stats.failed),
    }


def srct_night_run(  # noqa: PLR0913 运行旋钮+测试注入口，cli/flow 共用
    *,
    request_cap: int | None = None,
    no_window: bool = False,
    list_mode: bool = False,
    limit: int = 20,
    apac_lookback_days: int = srct.APAC_POSTMATCH_LOOKBACK_DAYS,
    today: date | None = None,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] | None = None,
    seasons: tuple[srct_night.SeasonWindow, ...] | None = None,
    jc_phase: bool = True,
) -> dict[str, object]:
    """
    源T夜班（票 55 切片 13）：窗口内按预算推进 Phase1 回填批。

    窗口外零成本返回（deployment 01:00 触发总在窗内，此判保手工误触）；
    摘要已落 checkpoint 库，这里只回计数（failed 采样防 flow 日志爆量）。
    list_mode=True 只读查最近摘要（不发请求）。settings/client/now_fn/
    sleeper/seasons/jc_phase 注入口只服务测试接缝（cli/flow 共用本函数，
    缺省走真实配置、真实连接、本机墙钟与 Phase1 全表）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        if list_mode:
            return {"nights": store.night_summaries(limit=limit)}
        window = None if no_window else srct_night.NIGHT_WINDOW
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            summary = srct_night.run_night(
                store,
                resolved,
                run_client,
                today=today,
                now_fn=now_fn,
                window=window,
                request_cap=(
                    srct.NIGHT_REQUEST_CAP if request_cap is None else request_cap
                ),
                sleeper=sleeper,
                seasons=seasons,
                jc_phase=jc_phase,
                apac_lookback_days=apac_lookback_days,
            )
        payload = asdict(summary)
        payload["failed"] = dict(
            list(summary.failed.items())[: srct_night.FAILED_SAMPLE_CAP]
        )
        return payload
    finally:
        store.close()


def _linked_players(path: Path, pids: list[str], at: datetime) -> dict[str, str]:
    if not pids or not path.is_file():
        return {}
    try:
        conn = pkg_attr("connect", connect)(path, readonly=True)
        try:
            return tm_player_identity.verified_starters(conn, pids, at.isoformat())
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("starter identity unavailable: {}", exc)
        return {}


def srct_shift_run(
    *,
    request_cap: int | None = None,
    no_window: bool = False,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    listed_pool_sids: frozenset[str] = frozenset(),
    listed_polymarket_sids: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """
    源T 当期班（票 65）：在售清单 → 四类拍决策 → raw+bronze append。

    夜窗让位/预算触顶都正常返回（拍键幂等，下轮自愈）；这里只回计数。
    no_window=True 跳过夜窗让位（白天冒烟/手工回补）。settings/client
    注入口只服务测试接缝（cli/flow 共用本函数，缺省真实装配）。

    赛前拍相位（票 14）：主库解析 JC 板上场已链候选注入 run_shift（同一
    now 钟面）；解析失败降级空候选继续拍班（拍键幂等下轮自愈），payload
    留 prematch_degraded 注记。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    now = datetime.now(UTC)
    prematch: list[tuple[str, datetime]] = []
    listed_sporttery: frozenset[str] = frozenset()
    effective_polymarket: frozenset[str] = listed_polymarket_sids
    prematch_degraded: str | None = None
    try:
        with pkg_attr("task_conn", task_conn)(resolved) as conn:
            prematch = srct_prematch.jc_prematch_candidates(conn, now)
    except (sqlite3.Error, ValueError) as exc:  # I3：坏 kickoff 串只降级本相位
        prematch_degraded = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("prematch 候选解析降级（{}）：本轮赛前拍让位", exc)
    try:
        with pkg_attr("task_conn", task_conn)(resolved) as conn:
            listed_sporttery = srct_prematch.jc_listed_sporttery_sids(conn, now)
            if not effective_polymarket:
                effective_polymarket = mapping.listed_polymarket_srct_sids(conn)
    except (sqlite3.Error, ValueError) as exc:
        logger.warning("listed sporttery/polymarket 扩围集合解析降级（{}）", exc)
    try:
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            decision_conn = None
            try:
                decision_conn = stack.enter_context(
                    pkg_attr("task_conn", task_conn)(resolved)
                )
            except sqlite3.Error as exc:
                prematch_degraded = f"decision supply unavailable: {exc}"[:120]
            stats = srct_shift.run_shift(
                store,
                resolved,
                run_client,
                request_cap=(
                    srct_shift.SHIFT_REQUEST_CAP if request_cap is None else request_cap
                ),
                # Ticket 13 (R3): 24/7 临场拍取消静默窗（no_window 保留兼容 CLI）
                enforce_window=False,
                now_fn=lambda: now,
                prematch_candidates=prematch,
                decision_conn=decision_conn,
                resolve_players=lambda pids, at: _linked_players(
                    resolved.research_db_path, pids, at
                ),
                listed_sporttery_sids=listed_sporttery,
                listed_pool_sids=listed_pool_sids,
                listed_polymarket_sids=effective_polymarket,
            )
    finally:
        store.close()
    payload = srct_shift.stats_dict(stats)
    if prematch_degraded is not None:
        payload["prematch_degraded"] = prematch_degraded
    # 拍后收尾（odds-read-switch 票 01/03）：先映射同步（读侧短连接），
    # 再增量物化（写侧持锁）——顺序不可反，remat 持写锁时映射 reader
    # 会降级空转。各自降级不拖垮拍班本体（同 wrap 流降级哲学）
    # 票 03 C5：EOFError=无锁读者撞拍班并发追加撕裂的 gzip member——
    # remat 全量 3h 不许被它整个炸掉，降级+下轮重试
    _run_srct_shift_post_beat(resolved, payload)
    return payload


def srct_pre_salestop_fastlane(
    *,
    request_cap: int = srct_shift.FASTLANE_REQUEST_CAP,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    jitter: tuple[float, float] | None = srct.JITTER_RANGE,
) -> dict[str, object]:
    """
    Pre-SaleStop 60m fast-lane sharp decision refresh (in-process, ``*/5`` cron).

    Screens candidates purely in SQLite first and only opens an HTTP client
    when at least one eligible ``on_sale ∧ confirmed`` fixture is within 60m
    of effective ``SaleStop`` and stale by ``>= 4m``.
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        with pkg_attr("task_conn", task_conn)(resolved) as conn:
            result = srct_shift.run_pre_salestop_fastlane(
                store,
                resolved,
                client,
                conn,
                request_cap=request_cap,
                now_fn=now_fn,
                sleeper=sleeper,
                jitter=jitter,
                client_factory=(
                    None
                    if client is not None
                    else lambda: httpx.Client(verify=browser_ssl_context())
                ),
            )
            raw_new_val = result.get("raw_new")
            if isinstance(raw_new_val, int) and raw_new_val > 0:
                _notify_fastlane_admitted_safe(
                    conn,
                    resolved,
                    now=(now_fn() if now_fn is not None else datetime.now(UTC)),
                )
            return result
    finally:
        store.close()


def _notify_fastlane_admitted_safe(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
) -> None:
    """Fault-isolated hook sending cooldown-deduped alerts for admitted +EV picks."""
    try:
        from goalx_backend.data import ops_alerts  # noqa: PLC0415

        admitted = _collect_fastlane_admitted_candidates(conn, settings, now=now)
        if admitted:
            ops_alerts.notify_fastlane_admitted_candidates(
                conn, settings, admitted, now=now
            )
    except Exception as exc:
        logger.warning("fastlane admitted notification degraded: {}", exc)


def _collect_fastlane_admitted_candidates(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
) -> list[Any]:
    """Read-only scan of upcoming on-sale fixtures for newly admitted +EV picks."""
    from goalx_backend.data import ops_alerts, sale_clock, today  # noqa: PLC0415
    from goalx_backend.data.selection import (  # noqa: PLC0415
        CanonicalSelectionValuation,
    )
    from goalx_backend.modelling import calibrated  # noqa: PLC0415

    if not settings.alert_macos_enabled:
        return []
    cal = calibrated.inspect_calibration_artifact(
        settings.calibration_artifact_path, now=now
    )
    if cal.diagnostic_only:
        return []
    bdate = fx_store.beijing_business_date(
        now - timedelta(days=1)
        if now.astimezone(sale_clock.BEIJING).hour < 6  # noqa: PLR2004
        else now
    )
    with corpus_duckdb.reader(settings) as duck_con:
        if duck_con is None:
            return []
        rows = today.build_today_view(
            conn,
            bdate,
            days=2,
            as_of=now.isoformat(timespec="seconds"),
            duck_con=duck_con,
            sporttery_only=True,
        )
        from goalx_backend.betting import live_pricing  # noqa: PLC0415

        loaded_cal = calibrated.load_calibration_artifact(
            settings.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        live_pricing.enrich_today_fixtures_with_kernel(
            conn,
            duck_con,
            rows,
            as_of=now,
            loaded_calibration=loaded_cal,
            raw_root=settings.observations_dir,
            record_outage_alerts=False,
        )
    out: list[ops_alerts.FastlaneAdmittedCandidate] = []
    for row in rows:
        for val in row.valuations or ():
            if not (
                isinstance(val, CanonicalSelectionValuation)
                and (val.single_eligible or val.parlay_eligible)
                and not val.reasons
                and val.ev_lower > 0.0
                and val.p_lower > 0.0
            ):
                continue
            rem_s = (val.effective_salestop_utc - now).total_seconds()
            if not (0.0 < rem_s <= 3600.0):  # noqa: PLR2004
                continue
            from goalx_backend.betting import tax_cliff  # noqa: PLC0415

            floor = tax_cliff.walk_away_odds_floor(val.p_lower)
            if floor is None:
                continue
            ttl_s = max(1, int(rem_s))
            out.append(
                ops_alerts.FastlaneAdmittedCandidate(
                    fixture_id=row.fixture_id,
                    match_label=f"{row.home_team} vs {row.away_team}",
                    market=val.market_code,
                    selection=val.selection_code,
                    odds=val.quoted_odds,
                    walk_away_floor=floor,
                    ev_lower=val.ev_lower,
                    ttl_seconds=ttl_s,
                    goal_line=val.goal_line,
                )
            )
    return out


def _run_srct_shift_post_beat(resolved: Settings, payload: dict[str, object]) -> None:
    if (
        pkg_attr("mapping_sync", mapping_sync) is _DEFAULT_MAPPING_SYNC
        and pkg_attr("srct_remat_run", srct_remat_run) is _DEFAULT_SRCT_REMAT_RUN
    ):
        try:
            payload.update(
                pkg_attr("_run_segment_in_child", _run_segment_in_child)(
                    _srct_shift_post_beat_worker, resolved
                )
            )
        except BrokenProcessPool as exc:
            note = f"post_beat_child_lost: {exc}"
            logger.warning("post-beat subprocess failed: {}", note)
            payload["mapping_sync"] = {"degraded": note}
            payload["remat"] = {"degraded": note}
        return
    try:
        payload["mapping_sync"] = pkg_attr("mapping_sync", mapping_sync)()
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat mapping sync degraded: {}", exc)
        payload["mapping_sync"] = {"degraded": str(exc)}
    try:
        payload["remat"] = pkg_attr("srct_remat_run", srct_remat_run)(allow_full=False)
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat remat degraded: {}", exc)
        payload["remat"] = {"degraded": str(exc)}


def _srct_shift_post_beat_worker(settings: Settings) -> dict[str, object]:
    """Run post-beat mapping_sync + incremental remat in an isolated spawn child."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = 32768
    desired = target if hard == resource.RLIM_INFINITY else min(target, hard)
    if desired > soft:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
        except (ValueError, OSError):
            pass
    out: dict[str, object] = {}
    try:
        out["mapping_sync"] = pkg_attr("mapping_sync", mapping_sync)(settings=settings)
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat mapping sync degraded: {}", exc)
        out["mapping_sync"] = {"degraded": str(exc)}
    try:
        out["remat"] = pkg_attr("srct_remat_run", srct_remat_run)(
            allow_full=False, settings=settings
        )
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat remat degraded: {}", exc)
        out["remat"] = {"degraded": str(exc)}
    return out


def draw_results_sync(settings: Settings | None = None) -> dict[str, object]:
    """
    赛果自动同步（票 76 切换：源T 日页物化落事实，官方 uniform 兜底+审计）。

    链序即分工：映射链刷新（票 77，kickoff canonical 顺带校准）→ 源T
    物化（零请求，已覆盖场落事实）→ uniform 同步（no-冲正规则天然把它
    限制在差集场与官方 void 观测——审计源顺手救兜底）。语料桥缺席 →
    源T 段降级跳过，uniform 独走（票 44 行为不变）。无待出赛果时
    uniform 零请求跳过（零成本，与 eu-odds-closing 同模式）。
    """
    active = settings or pkg_attr("get_settings", get_settings)()
    conn_cm = (
        pkg_attr("task_conn", task_conn)(settings)
        if settings is not None
        else pkg_attr("task_conn", task_conn)()
    )
    anchor_cm = (
        pkg_attr("corpus_anchor", corpus_anchor)(settings)
        if settings is not None
        else pkg_attr("corpus_anchor", corpus_anchor)()
    )
    with (
        conn_cm as conn,
        anchor_cm as duck_con,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        links: mapping.MappingSyncStats | None = None
        if duck_con is not None:
            links = mapping.sync_fixture_links(
                conn, duck_con, team_aliases=team_align_trusted_sets(conn)
            )
        srct_stats = srct_results.materialize_results(conn, duck_con)
        if conn.in_transaction:
            conn.commit()
        stats, rec = uniform.sync_uniform_results(conn, active, client)
        # 批 1：赛果落定即核——独立来源（体彩官方完场/非源T 正式赛果）佐证
        # 候选；同 sid 派生的源T 赛果不作数（候选不自证）
        evidence = mapping.verify_link_evidence(
            conn, duck_con, official_finals=uniform.final_scores(conn)
        )
        # 赛果落定后自动评分（auto-paper 票 02，prereg acc-v1）：幂等，
        # 同结果重跑被 UNIQUE 吸收；结果更正走 fingerprint 覆盖重评
        accuracy_stats = accuracy.score_settled_fixtures(conn)
    return {
        "links": links.as_dict() if links else None,
        "srct": srct_stats.as_dict(),
        "link_evidence": evidence,
        "uniform": asdict(stats),
        "uniform_reconcile": reconcile.stats_dict(rec),
        "accuracy": asdict(accuracy_stats),
    }


def draw_results_publish_time_audit(
    *, apply: bool = False, settings: Settings | None = None
) -> dict[str, Any]:
    """
    DrawResult 源发布时刻提取（quant-data-repair 票 05；零外呼）。

    逐条按官方 MatchCode 对齐证据并提取（见 data/ingest/draw_publish.py）：各来源
    能取到源发布时刻的条数与精度分布入汇总，逐键「库内现值 / 拟回填值」随报告
    落盘。缺省只读试跑；``apply`` 才把拟回填值与现值不同的行写回三列元数据
    （发布时刻/精度/证据引用，见 data/results.backfill_publish_time——事实列、
    首见与修订表不动），同一份提取结果既是回填前的证据也是回填时的输入。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    if apply:
        conn = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
        migrate(conn)  # 回填写的是 v78 两列：与 task_conn 同款壳（connect → migrate）
    else:
        conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    try:
        items = draw_publish.audit_publish_times(
            conn, store, draw_publish.load_draw_results(conn)
        )
        report = draw_publish.summarize_publish_times(items)
        report["schema_version"] = current_version(conn)
        if apply:
            todo = [item for item in items if draw_publish.needs_backfill(item)]
            attempted, updated = rs.backfill_publish_time(
                conn, [_backfill_row(item) for item in todo]
            )
            report["backfill"] = {
                "attempted": attempted,
                "updated": updated,
                "unchanged": len(items) - len(todo),
            }
    finally:
        conn.close()
        store.close()
    return {
        "snapshot_at": utc_now_iso(),
        "apply": apply,
        **report,
        "rows": items,
    }


def _backfill_row(
    item: dict[str, object],
) -> tuple[int, int, int, bool, str | None, str, str]:
    """逐键提取结果 → 回填行（事实列做乐观核对；已有的非空发布时刻不被空值覆盖）。"""
    stored = cast("dict[str, object]", item["stored"])
    proposed = cast("dict[str, object]", item["proposed"])
    return (
        int(cast("int", item["fixture_id"])),
        int(cast("int", item["home_goals"])),
        int(cast("int", item["away_goals"])),
        bool(item["void"]),
        cast("str | None", stored["published_at"])
        or cast("str | None", proposed["published_at"]),
        str(proposed["precision"]),
        json.dumps(proposed["evidence"], ensure_ascii=False, sort_keys=True),
    )


def srct_held_classify(
    *, out_dir: str | Path, settings: Settings | None = None
) -> dict[str, Any]:
    """
    已持有项逐键分类（quant-data-repair 票 04；只读、零外呼）。

    15 项母体（完赛语料 ∪ 轻量赛程补集）上，源T 分析页/详情页/盘口/xG/赛程目录按
    (sid, 数据集, 键) 分入转正/未解析/有冲突/只适合赛后/缺原件（判据见
    data/ingest/held_audit.TIME_CRITERIA）。``out_dir`` 落三份：汇总 json、逐键
    jsonl、真正缺原件 jsonl（交票 05 补采）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    duck = held_audit.open_duck(store.root)
    try:
        universe = held_audit.load_universe(
            duck, held_audit.silver_glob(store, srct_silver.FIXTURE_DATASET)
        )
    finally:
        duck.close()
    faces, population = held_audit.load_corpus_faces(store, universe)
    keys = held_audit.classify_held(population, faces, set(universe))
    missing = held_audit.missing_raw_rows(keys)
    report = held_audit.summarize_held(keys, len(population), faces)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    files = {
        "summary": str(target / "held-classification.json"),
        "keys": str(target / "held-classification.jsonl"),
        "missing_raw": str(target / "held-missing.jsonl"),
    }
    (target / "held-classification.json").write_text(
        json.dumps(
            {
                **report,
                "snapshot_at": utc_now_iso(),
                "universe": len(universe),
                "light_only": len(population) - len(universe),
                "missing_raw_rows": len(missing),
                "files": files,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _write_jsonl(Path(files["keys"]), keys)
    _write_jsonl(Path(files["missing_raw"]), missing)
    return {**report, "missing_raw_rows": len(missing), "files": files}


def srct_endpoint_census(
    *,
    competition: str,
    out: str | Path,
    expected_missing: int | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    单项赛事端点盘点（quant-data-repair 票 05；只读、零外呼）。

    该赛事完赛语料逐 sid 盘 亚盘/大小/赛后技统/xG 的 日页声明 → 原件 → bronze →
    银层；逐 sid 三态落 ``out`` 同名 jsonl，汇总（含与 ``expected_missing`` 的对账）
    落 ``out``。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    duck = held_audit.open_duck(store.root)
    try:
        universe = held_audit.load_universe(
            duck, held_audit.silver_glob(store, srct_silver.FIXTURE_DATASET)
        )
    finally:
        duck.close()
    members = {
        sid: member for sid, member in universe.items() if member[0] == competition
    }
    faces, _population = held_audit.load_corpus_faces(store, universe)
    lines = held_audit.day_page_lines(store, set(members))
    states = held_audit.endpoint_states(members, lines, faces)
    report = held_audit.summarize_endpoints(states, competition, expected_missing)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    states_path = target.with_suffix(".jsonl")
    _write_jsonl(states_path, states)
    report = {
        **report,
        "snapshot_at": utc_now_iso(),
        "bronze_index_fresh": dict(sorted(faces.bronze_fresh.items())),
        "files": {"summary": str(target), "states": str(states_path)},
    }
    target.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def corpus_layer_diff(
    *,
    layer: str,
    before: str | Path,
    after: str | Path,
    out: str | Path,
    chunk_sids: int = corpus_diff.DEFAULT_CHUNK_SIDS,
) -> dict[str, Any]:
    """
    两层语料前后差分（quant-data-repair 票 04；只读、零外呼）。

    ``--layer odds``：Silver 欧赔逐 sid 指纹预筛 + 变了的场行级全外连接（重定年/
    价格水位/观测/归属/新增/删除分计，远期行前后对照）；``gold``/``elo``：逐场
    入样变动与逐列变动。汇总落 ``out``，逐 sid/键明细落同名 ``.detail.jsonl``。
    """
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    summary, detail = corpus_diff.diff_layer(
        layer,
        before,
        after,
        temp_dir=_diff_temp_dir(Path(after)),
        chunk_sids=chunk_sids,
    )
    detail_path = target.with_suffix(".detail.jsonl")
    _write_jsonl(detail_path, detail)
    summary = {
        **summary,
        "snapshot_at": utc_now_iso(),
        "files": {"summary": str(target), "detail": str(detail_path)},
    }
    target.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return summary


def official_results_reconcile() -> dict[str, object]:
    """
    赛果日终审计（票 76 收敛）：openfootball 比分对账，不落事实。

    审计面收敛史：票 44 起 uniform 落事实 + 源D(caiguo)/openfootball 双
    审计；票 76 起源T 物化落事实，uniform 转审计（对账段随
    draw-results-sync 内联运行，draw_sync_runs 留痕），源D 退役——与
    uniform 同属官方发布族，第三份对账冗余（模块留档作备用源）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
    ):
        of_rec = openfootball.reconcile_openfootball(
            conn, settings, client, alias_index=alias_index(conn)
        )
    return {"openfootball": reconcile.stats_dict(of_rec)}


def understat_sync(
    seasons: tuple[str, ...] | None = None,
    *,
    leagues: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """
    Understat xG 特征同步（票 45）。

    默认五大当前季（6 请求/日 ≤10 上限）；seasons 显式传入即回填历史
    赛季（一次性，不进调度）；leagues 缺省五大（俄超 rfpl 按需）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with pkg_attr("task_conn", task_conn)() as conn:
        if not table_exists(conn, "understat_matches") or not table_exists(
            conn, "understat_sync_runs"
        ):
            return {
                **understat.stats_dict(
                    understat.UnderstatSyncStats(observed_at=utc_now_iso())
                ),
                "status": "retired_v2",
            }
        with pkg_attr("polite_client", polite_client)() as client:
            stats = understat.sync_understat(
                conn,
                settings,
                client,
                alias=alias_index(conn),
                seasons=seasons,
                leagues=leagues or rs.UNDERSTAT_DEFAULT_LEAGUES,
            )
    return understat.stats_dict(stats)


def clubelo_elo_for_team(canonical_name: str, on_date: date) -> dict[str, object]:
    """
    点时 Elo 查询按中文 canonical 队名走通（票 77 验收）：别名桥 → 评级区间。

    未接通（无 clubelo 别名/区间不覆盖）各态诚实返回，不猜值。
    """
    with pkg_attr("task_conn", task_conn)() as conn:
        team = fx_store.find_team_by_name(conn, canonical_name)
        if team is None:
            return {"team": canonical_name, "status": "team_unknown"}
        alias = clubelo_alias_for_team(conn, int(team["id"]))
        if alias is None:
            return {"team": canonical_name, "status": "alias_unmapped"}
        elo = clubelo.rating_at(conn, alias, on_date)
        return {
            "team": canonical_name,
            "club": alias,
            "date": on_date.isoformat(),
            "elo": elo,
            "status": "ok" if elo is not None else "rating_uncovered",
        }


def guardian_sync(*, request_cap: int | None = None) -> dict[str, object]:
    """卫报新闻语料同步（票 79）：回填翻页/日增量，断点续跑幂等（直连）。"""
    settings = pkg_attr("get_settings", get_settings)()
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(verify=browser_ssl_context()) as client:
            stats = guardian.sync_guardian(
                store, settings, client, request_cap=request_cap
            )
    finally:
        store.close()
    return guardian.stats_dict(stats)


def news_pit_beat(*, request_cap: int | None = None) -> dict[str, object]:
    """
    新闻/伤停 PIT 前向夜拍（autoresearch 票 17，§4.1#11）。

    daily-wrap 23:30 deployment 内定拍（零新增 cron）：当日窗文章以拍纪元
    observed_at 落 ``news_article_pit`` 专表（append-only，晚到不回灌）；
    共享卫报 500/日请求账本（语料轨同 ledger，防双花）。手动触发=同命令
    cli（``goalx news-pit-beat``，冒烟/手工回补）。settings 注入口只服务
    测试接缝。
    """
    settings = pkg_attr("get_settings", get_settings)()
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(verify=browser_ssl_context()) as client:
            stats = news_pit.run_news_pit_beat(
                store, settings, client, request_cap=request_cap
            )
    finally:
        store.close()
    return news_pit.stats_dict(stats)


def guardian_status() -> dict[str, object]:
    """卫报双轨报告（票 17）：回填存量清单 + 增量通道（夜拍）只读面。"""
    settings = pkg_attr("get_settings", get_settings)()
    store = CorpusStore(settings.corpus_root)
    try:
        return news_pit.dual_track_face(store, settings)
    finally:
        store.close()


def clubelo_sync(*, backfill: bool = False) -> dict[str, object]:
    """
    Clubelo Elo 评级同步（票 74）。

    日拍 = 单请求当日全量快照（09:10 调度）；backfill=True 在快照后逐队
    拉全历史区间（一次性，不进调度）。站点不可达时抛出由调用方处置。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with pkg_attr("task_conn", task_conn)() as conn:
        if not table_exists(conn, "elo_ratings"):
            return {
                **clubelo.stats_dict(clubelo.EloSyncStats()),
                "status": "retired_v2",
            }
        with pkg_attr("polite_client", polite_client)() as client:
            if backfill:
                stats = clubelo.backfill_history(conn, settings, client, date.today())
            else:
                stats = clubelo.sync_snapshot(conn, settings, client, date.today())
    return clubelo.stats_dict(stats)


def srct_tenure_sync(
    seasons: tuple[str, ...] | None = None,
    *,
    request_cap: int | None = None,
    no_window: bool = False,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict[str, object]:
    """
    源T 任期/队籍班（票 08）：matchResult 逐季 → tdl 现任 → coach 两步。

    语料树 raw+bronze only（主库零触碰）；raw 键幂等，周末班只补增量。
    seasons 显式传即回填指定季（一次性运维步）；no_window=True 供白天
    手工回补（缺省让位 01:00-08:00 夜窗）。settings/client 注入口只服务
    测试接缝（cli/flow 共用本函数，缺省真实装配）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            stats = srct_tenure.run_tenure_shift(
                store,
                resolved,
                run_client,
                seasons=seasons if seasons else srct_tenure.TENURE_SEASONS,
                request_cap=(
                    srct_tenure.TENURE_REQUEST_CAP
                    if request_cap is None
                    else request_cap
                ),
                enforce_window=not no_window,
            )
    finally:
        store.close()
    return srct_tenure.stats_dict(stats)


def srct_tenure_silver_rebuild() -> dict[str, object]:
    """
    源T 任期/队籍 silver 两表全量重建（票 09；运维步，不进调度）。

    语料 bronze → srct_coach_tenures / srct_club_seasons（v61，DELETE+
    INSERT 幂等）。采集班只写语料，本函数只写两表——互不直写。
    """
    store = CorpusStore(pkg_attr("get_settings", get_settings)().corpus_root)
    try:
        with pkg_attr("task_conn", task_conn)() as conn:
            return srct_tenure_silver.rebuild_srct_tenure_silver(conn, store)
    finally:
        store.close()


def srct_tenure_two_source_report(*, db_path: str | None = None) -> dict[str, object]:
    """
    两源对账报告（票 09；只读，ADR-0012：报告不硬配）。

    源T 侧=语料 bronze 直接解析（对账校验采集数据本身，非物化副本）；
    TM 侧=运行面库只读（db_path 覆盖供工作树指生产库，connect readonly
    URI 模式永不写）。语料 duckdb 视图缺席 → 观测面降级 corpus_available=
    False（不发请求，coach_crosscheck 先例）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    resolved = db_path or str(settings.db_path)
    store = CorpusStore(settings.corpus_root)
    try:
        conn = pkg_attr("connect", connect)(resolved, readonly=True)
        try:
            with corpus_duckdb.reader(settings, attach_sqlite=False) as duck_con:
                return srct_tenure_reconcile.reconcile_report(conn, store, duck_con)
        finally:
            conn.close()
    finally:
        store.close()


def srct_tenure_coach_replay(
    *,
    db_path: str | None = None,
    season_from: str = srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[0],
    season_to: str = srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[1],
    competitions: tuple[str, ...] = ("E0", "E1"),
) -> dict[str, object]:
    """
    教练面映射率内存重放（票 11；只读，零请求零主库写）。

    语料 bronze → silver 纯函数 → 六轴教练缝逻辑重放 hist 季窗——主库
    srct 两表物化前后的同一可复算读数（research/10 §3 面的 CLI 化；
    run_params 留痕，spec story 14）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    resolved = db_path or str(settings.db_path)
    store = CorpusStore(settings.corpus_root)
    try:
        conn = pkg_attr("connect", connect)(resolved, readonly=True)
        try:
            return srct_tenure_reconcile.coach_mapping_replay_report(
                conn,
                store,
                season_from=season_from,
                season_to=season_to,
                competitions=competitions,
            )
        finally:
            conn.close()
    finally:
        store.close()


def tm_coach_sync(
    seasons: tuple[str, ...] | None = None,
    *,
    leagues: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """
    TM 教练任职同步（autoresearch 票 18）+ 换帅派生面重建。

    周拍 = 当前季 11 联赛（保鲜在任右端）；seasons 显式传
    tm_coach.backfill_seasons() 即十年回填（一次性运维步，不进调度）。
    采集后接别名桥（TM 英文名 → canonical，唯一命中落 transfermarkt 别名）
    与事件/样本派生重建——桥先于派生（派生的 team_id 解析可用新锚）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        httpx.Client(verify=browser_ssl_context()) as client,
    ):
        stats = tm_coach.sync_tm_coach(
            conn, settings, client, leagues=leagues, seasons=seasons
        )
        alias_report = sync_tm_club_aliases(conn, tm_coach.distinct_clubs(conn))
        derive_stats = coach_changes.derive_coach_changes(conn)
    return {
        **tm_coach.stats_dict(stats),
        "aliases": alias_report.as_dict(),
        "derived": derive_stats,
    }


def tm_coach_report() -> dict[str, object]:
    """TM 教练层只读报告：联赛×赛季覆盖 + 派生面现计数（晨检/验收面）。"""
    with pkg_attr("task_conn", task_conn)() as conn:
        return coach_changes.coverage_report(conn)


def tm_coach_crosscheck(*, window_days: int = 45) -> dict[str, object]:
    """交叉核验（只读，票 18 验收②；srct 教练名，诚实小样本）。"""
    with pkg_attr("task_conn", task_conn)() as conn:
        return coach_crosscheck.srct_coach_agreement(conn, window_days=window_days)


def six_axes_derive() -> dict[str, object]:
    """
    六轴 ②④ 两面重建（vision-build 票 09；运维步，不进调度）。

    ② 阵型族条件面要语料桥（corpus match_detail×universe），桥缺席/被写方
    锁占 → degraded 零动作（04:10 物化互斥先例）；④ 底蕴硬层纯主库输入，
    桥缺席照常重建。先 ④ 后 ②（② 持 duckdb 读锁时长最小化）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with pkg_attr("task_conn", task_conn)() as conn:
        pedigree_stats = pedigree.derive_club_pedigree(conn)
        with corpus_duckdb.reader(settings) as duck_con:
            if duck_con is None:
                formation_stats: dict[str, object] = {"degraded": "corpus unavailable"}
            else:
                formation_stats = formations.derive_formation_family_facet(
                    conn, duck_con
                )
    return {"formations": formation_stats, "pedigree": pedigree_stats}


def six_axes_report() -> dict[str, object]:
    """六轴只读报告：② 覆盖（全联赛+英超/英冠切片）+ ④ 派生现态（验收面）。"""
    with pkg_attr("task_conn", task_conn)() as conn:
        return {
            "formations": formations.coverage_report(conn),
            "pedigree": pedigree.derive_state(conn),
        }


def pool_snapshot() -> dict[str, object]:
    """彩池同步（票 68 官方化）：体彩官方在售对阵+上期彩果 → pool 域表。"""
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        httpx.Client(verify=browser_ssl_context()) as client,
    ):
        stats = zucai_official.sync_current(conn, settings, client)
    return zucai_official.stats_dict(stats)


def pool_backfill(periods: int = 20) -> dict[str, object]:
    """彩池历史彩果回填（票 68）：V2 逐期倒查官方注数/奖池/销量。"""
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        httpx.Client(verify=browser_ssl_context()) as client,
    ):
        stats = zucai_official.backfill_draws(conn, settings, client, periods=periods)
    return zucai_official.stats_dict(stats)


def intel_collection() -> dict[str, object]:
    """
    情报采集（票 09）：内部推导 + 澳客伤停 + 新浪伤停。

    幂等；单一源故障不阻塞其余。
    """
    with pkg_attr("task_conn", task_conn)() as conn:
        stats = collect_pool_intel(conn)
    injury: dict[str, object] = {}
    if pkg_attr("get_settings", get_settings)().okooo_formation_enabled:
        try:
            with (
                pkg_attr("task_conn", task_conn)() as conn,
                httpx.Client(verify=browser_ssl_context()) as client,
            ):
                injury = injury_stats_dict(collect_injury_intel(conn, client))
        except httpx.HTTPError as exc:
            logger.warning("澳客伤停采集整体失败（推导情报不受影响）: {}", exc)
            injury = {"error": str(exc)}
    else:
        injury = {"status": "disabled"}
    sina: dict[str, object] = {}
    try:
        with (
            pkg_attr("task_conn", task_conn)() as conn,
            httpx.Client(verify=browser_ssl_context()) as client,
        ):
            sina = sina_stats_dict(collect_sina_injury_intel(conn, client))
    except httpx.HTTPError as exc:
        logger.warning("新浪伤停采集整体失败（其余情报不受影响）: {}", exc)
        sina = {"error": str(exc)}
    return {**intel_stats_dict(stats), "injury": injury, "sina": sina}


def scout_line() -> dict[str, object]:
    """Retired probability sweep. Structured evidence comes from the news jobs."""
    return {"status": "observer_only", "calls": 0, "fusion": "retired"}


TRACK2_CATCHUP_HOURS = 6  # 拍点错过后的迟到补拍视界（迟到旗如实记）


def _capture_track2_fixture(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    offset: timedelta,
    snap_type: str,
    decision: datetime,
    duck_con: quote_evidence.DuckCon | None = None,
) -> str:
    """
    单场拍点采集（票 05，逐场隔离单元）：'ok' | 'no_anchor' | 'identity_<状态>'。

    ``identity_<状态>``=候选/拒绝/歧义（批 1 身份边界：不落快照）。
    四时钟（measure-04）：任务时刻（窗口计算，不落行）/ 目标拍点
    target_instant / 实际决策时刻 decision（拉取完成后，判定 as-of 与
    captured_at 同源）/ 响应观测时刻（证据表 observed_at，PIT 上界=
    决策时刻）——本拍新抓的报价不再被任务时刻滤掉。
    锚缺失不落库（留给 6h 视界下拍补采——空快照会锁死补拍窗口）；
    停售边界按拍点时点：stopped→不可购；无观测→不可购；存储 unknown
    值（SELL_STATUS_MAP 兜底产物）→ 同样不可购——非 on_sale 一律不
    冒充可购（measure-03）。
    """
    fid = int(row["id"])
    target_instant = (
        datetime.fromisoformat(str(row["kickoff_utc"])) - offset
    ).isoformat(timespec="seconds")
    decision_iso = decision.isoformat(timespec="seconds")
    # 身份边界（批 1）：决策时刻未确认的身份（候选/拒绝/歧义）具名返回——
    # 不落快照、不取同主队另一场的价；确认晚到也不倒填前向记录。缺链
    # （unlinked）不是拒绝：odds_api 历史锚场照走 legacy 行源
    identity = mapping.srct_identity(conn, fid, as_of=decision_iso)
    if identity.sid is None and identity.state != mapping.STATE_UNLINKED:
        return f"identity_{identity.state}"
    # 票 07：班域构造 reader（sid 解析注入），单参调用
    reader = bind_quote_reads(
        conn, duck_con, mapping.confirmed_sid_resolver(conn, as_of=decision_iso)
    )
    verdict = reader.adjudicate_had_quote(fid, decision_iso)
    sharp = reader.sharp_probs_asof(fid, decision_iso)
    if sharp is None:
        return "no_anchor"
    sale = fx_store.latest_sale_status_asof(conn, fid, "had", target_instant)
    if sale is None:
        purchasable, reason = False, "sale_status_unknown"
    elif str(sale["sale_state"]) == "on_sale":
        purchasable, reason = True, None
    elif str(sale["sale_state"]) == "stopped":
        purchasable, reason = False, "sale_stopped"
    elif str(sale["sale_state"]) == "not_on_sale":
        purchasable, reason = False, "sale_not_on_sale"
    else:
        purchasable, reason = False, "sale_status_unknown_value"
    record_track2_snapshot(
        conn,
        Track2Capture(
            fixture_id=fid,
            snap_type=snap_type,
            target_instant=target_instant,
            captured_at=decision_iso,
            purchasable=purchasable,
            purchasable_reason=reason,
            jc_odds=dict(verdict.jc_odds),
            jc_age_seconds=verdict.jc_age_seconds,
            p_sharp=sharp[0],
            anchor_ref=sharp[1],
        ),
    )
    return "ok"


_AnchorPull = Callable[..., "oddsapi.OddsIngestStats"]


def _gate_track2_pulls(
    settings: Settings, pulls: list[tuple[str, str]]
) -> tuple[list[tuple[str, str]], int]:
    """轨二定向拉取闸（批 3 主源职责）：默认关=零 Odds API 外呼。"""
    if pulls and not settings.track2_odds_api_pull:
        return [], len(pulls)
    return pulls, 0


def track2_snapshots(  # noqa: C901 身份具名跳过分支随四态累加（审计面，同 _sync_one_fixture 先例）
    *,
    now: datetime | None = None,
    pull: _AnchorPull | None = None,
    decision_at: datetime | None = None,
) -> dict[str, object]:
    """
    轨二拍点采样（caliber-loop 票 05）：开球前 24h/12h 整点两源快照。

    候选面=广义 joined（odds_api 历史链 ∪ srct 链，票 01 单一出处语义；
    odds-read-switch 小账：原 odds_api 单一过滤 9-25 后结构性零候选）。
    窗口=拍点已过且在 6h 迟到视界内（kickoff ∈ [now+offset−6h, now+offset]）；
    锚书=拍点定向拉取（仅 odds_api 链场；corpus 链场证据直读源T 免拉取，
    零候选零请求；批 3 起定向拉取受 settings.track2_odds_api_pull 闸——
    默认关=常态零 Odds API 外呼，跳过数入 anchor_pulls_skipped_disabled）；
    竞彩=拍点时点最新 as-of 读（调盘面，龄如实记）；停售
    边界 purchasable=拍点时点（target_instant）停售状态；迟到补拍
    late_flag。now/pull/decision_at 注入点供测试（缺省=当前时刻/真锚拉取/
    拉取后取当前时刻）——判定 as-of 用 decision_at（拉取后），任务时刻只管
    窗口（measure-04：本拍新抓报价不再被任务时刻滤掉）。
    """
    settings = pkg_attr("get_settings", get_settings)()
    anchor_pull = pull or _isolated_anchor_pull
    out: dict[str, object] = {}
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("polite_client", polite_client)() as client,
        corpus_duckdb.reader() as duck_con,
    ):
        moment = now or datetime.now(UTC)
        for offset_h, label in TRACK2_OFFSETS:
            offset = timedelta(hours=offset_h)
            horizon = timedelta(hours=TRACK2_CATCHUP_HOURS)
            start = (moment + offset - horizon).isoformat(timespec="seconds")
            end = (moment + offset).isoformat(timespec="seconds")
            in_window = fx_store.fixtures_in_window(conn, start, end)
            joined = mapping.joined_fixture_ids(conn, [int(r["id"]) for r in in_window])
            targets = [row for row in in_window if int(row["id"]) in joined]
            fresh: list[int] = []
            for row in targets:
                fid = int(row["id"])
                if not has_track2_snapshot(conn, fid, label):
                    fresh.append(fid)
            pulls: list[tuple[str, str]] = [
                (
                    str(row["odds_api_event_id"]),
                    str(row["odds_api_sport_key"]),
                )
                for row in targets
                if int(row["id"]) in fresh and row["odds_api_event_id"] is not None
            ]
            # 批 3 主源职责：定向锚拉取=显式备用口径（默认关）——闸在
            # _gate_track2_pulls（常态零 Odds API 外呼，跳过数如实入账）
            pulls, pulls_skipped_disabled = _gate_track2_pulls(settings, pulls)
            if pulls:
                anchor_pull(
                    conn, settings, client, anchor=f"track2_{label}", targets=pulls
                )
            decision = decision_at or datetime.now(UTC)
            captured = skipped_no_anchor = errors = 0
            identity_skipped: dict[str, int] = {}
            for row in targets:
                fid = int(row["id"])
                if int(row["id"]) not in fresh:
                    continue
                try:
                    outcome = _capture_track2_fixture(
                        conn,
                        row,
                        offset=offset,
                        snap_type=label,
                        decision=decision,
                        duck_con=duck_con,
                    )
                except (ValueError, LookupError) as exc:
                    # 逐场隔离（锚腿先例）：单场毒数据不炸整拍，后续场照拍
                    errors += 1
                    logger.warning(
                        "track2 {} 拍点 {} 采集失败: {}", label, row["id"], exc
                    )
                    continue
                if outcome == "ok":
                    captured += 1
                elif outcome == "no_anchor":
                    skipped_no_anchor += 1
                elif outcome.startswith("identity_"):
                    kind = outcome.removeprefix("identity_")
                    identity_skipped[kind] = identity_skipped.get(kind, 0) + 1
            out[label] = {
                "candidates": len(targets),
                "captured": captured,
                "skipped_no_anchor": skipped_no_anchor,
                "identity_skipped": identity_skipped,
                "errors": errors,
                "anchor_pulls": len(pulls),
                "anchor_pulls_skipped_disabled": pulls_skipped_disabled,
            }
        out["purchasable_corrected"] = rederive_purchasable(conn)
    return out


def anchor_sentinel_capture(
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """
    断点哨兵采集面（票 34 设计稿 §二）：窄化 propline 拉取。

    仅 pinnacle（服务端 bookmakers 过滤，~50-200 请求/日，护栏 900 原样
    复用）仅活跃 sport（已链 36h ∪ JC FD 待链 7d，零请求选择）；滚中行
    写侧防护（commence 已过只入观察不入对账）。零候选零请求空转正常。
    落库等写锁最长 ``_SENTINEL_BUSY_TIMEOUT_MS``：请求已发出的额度花了，
    记账与快照不能因别的大拍持锁而丢。settings/client/now 注入口只服务
    测试接缝。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    moment = now or datetime.now(UTC)
    with ExitStack() as stack:
        conn = stack.enter_context(
            pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
        )
        # 只放宽这一拍的连接：别的写者照缺省快速失败，不跟着一起等。
        # 前提：这一拍每段写都从事务外起步（或 BEGIN IMMEDIATE）——WAL 下
        # 「先读后写」的事务升写遇他方持写锁立即 locked、不等 busy_timeout；
        # 日后给这一拍包上读写事务，这条 PRAGMA 就失效
        busy_timeout_ms = pkg_attr(
            "_SENTINEL_BUSY_TIMEOUT_MS", _SENTINEL_BUSY_TIMEOUT_MS
        )
        conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
        migrate(conn)
        run_client = (
            client
            if client is not None
            else stack.enter_context(pkg_attr("polite_client", polite_client)())
        )
        sports = propline.sentinel_sport_keys(conn, moment)
        stats = propline.fetch_and_store_odds(
            conn,
            resolved,
            run_client,
            raw_root=resolved.observations_dir,
            now=now,
            sport_keys=sports,
            books=(propline.SENTINEL_BOOK,),
            skip_commenced=True,
        )
    return {
        "sports": sports,
        "requests": stats.requests_used,
        "snapshots": stats.ingest.snapshots,
        "duplicate_snapshots": stats.ingest.duplicate_snapshots,
        "post_commence": stats.post_commence,
        "skipped_no_books": stats.skipped_no_books,
        "unavailable_sports": stats.unavailable_sports,
        "daily_remaining": stats.daily_remaining,
    }


def polymarket_shadow_sync(
    *,
    limit: int = 30,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict[str, object]:
    """Read-only public Polymarket soccer directory & L2 top-5 shadow recorder."""
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    linked: dict[str, tuple[int, polymarket.MarketOutcome | None]] = {}
    try:
        with pkg_attr("task_conn", task_conn)() as conn:
            raw_links = mapping.confirmed_polymarket_links(conn)
            for market_id, (fid, _sem) in raw_links.items():
                linked[market_id] = (fid, None)
    except sqlite3.Error as exc:
        logger.warning("polymarket link lookup degraded: {}", exc)
    try:
        pm_datasets = (
            (polymarket.POLYMARKET_PROVIDER, polymarket.MARKETS_DATASET),
            (polymarket.POLYMARKET_PROVIDER, polymarket.ORDERBOOK_DATASET),
            (polymarket.POLYMARKET_PROVIDER, polymarket.TRADES_DATASET),
        )
        missing_before = [
            pair
            for pair in pm_datasets
            if not corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            stats = polymarket.collect_public_polymarket_snapshots(
                store,
                resolved,
                run_client,
                linked_markets=linked,
                limit=limit,
            )
        transitioned = [
            pair
            for pair in missing_before
            if corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        corpus_duckdb.maybe_init_persistent_views(
            store, transitioned_datasets=transitioned
        )
        return stats
    finally:
        store.close()


def fotmob_sync(
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Supplemental FotMob schedule auto-link + lineup/injury/xG fetch + Silver."""
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    current = now if now is not None else datetime.now(UTC)
    store = CorpusStore(resolved.corpus_root)
    schedule_dates: list[str] = []
    try:
        with pkg_attr("task_conn", task_conn)(resolved) as conn:
            schedule_dates = mapping.unlinked_fotmob_schedule_dates(conn, at=current)
    except sqlite3.Error as exc:
        logger.warning("fotmob schedule date lookup degraded: {}", exc)
    auto_link_stats: dict[str, int] = {
        "linked": 0,
        "ambiguous": 0,
        "skipped_existing": 0,
        "unmatched": 0,
    }
    match_ids: list[str] = []
    sid_map: dict[str, str] = {}
    try:
        fm_datasets = (
            (fotmob.FOTMOB_PROVIDER, fotmob.EXPECTED_LINEUPS_DATASET),
            (fotmob.FOTMOB_PROVIDER, fotmob.INJURIES_DATASET),
            (fotmob.FOTMOB_PROVIDER, fotmob.XG_DATASET),
        )
        missing_before = [
            pair
            for pair in fm_datasets
            if not corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            schedule_items: list[dict[str, str]] = []
            if resolved.fotmob_enabled and schedule_dates:
                for day_str in schedule_dates:
                    try:
                        schedule_items.extend(
                            fotmob.fetch_daily_schedule(run_client, resolved, day_str)
                        )
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.warning(
                            "fotmob schedule fetch degraded for {}: {}", day_str, exc
                        )
            try:
                with pkg_attr("task_conn", task_conn)(resolved) as conn:
                    if schedule_items:
                        auto_link_stats = mapping.auto_link_fotmob_schedule(
                            conn,
                            schedule_items,
                            now=current.isoformat(timespec="seconds"),
                        )
                        conn.commit()
                    match_ids, sid_map = mapping.confirmed_fotmob_targets(
                        conn, at=current
                    )
            except sqlite3.Error as exc:
                logger.warning("fotmob link lookup/auto-link degraded: {}", exc)
            fetch_stats = fotmob.collect_match_details(
                store,
                resolved,
                run_client,
                match_ids,
                sid_map=sid_map,
            )
        silver_report = fotmob.build_fotmob_silver(store, sid_map=sid_map)
        transitioned = [
            pair
            for pair in missing_before
            if corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        corpus_duckdb.maybe_init_persistent_views(
            store, transitioned_datasets=transitioned
        )
        return {
            "auto_link": auto_link_stats,
            "fetch": asdict(fetch_stats),
            "silver": asdict(silver_report),
        }
    finally:
        store.close()


def weather_sync(
    *,
    horizon_hours: int = 48,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict[str, object]:
    """Collect strict pre-match Open-Meteo forecasts for upcoming fixtures."""
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    now = datetime.now(UTC)
    end = now + timedelta(hours=horizon_hours)
    requests: list[tuple[str, str, str]] = []
    try:
        with pkg_attr("task_conn", task_conn)() as conn:
            for row in fx_store.upcoming_fixtures_within(
                conn,
                now.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
            ):
                requests.append(
                    (
                        str(row["fixture_id"]),
                        str(row["home_team"]),
                        str(row["kickoff_utc"]),
                    )
                )
    except sqlite3.Error as exc:
        logger.warning("weather upcoming fixture lookup degraded: {}", exc)
    try:
        wx_datasets = ((weather.WEATHER_PROVIDER, weather.FORECAST_DATASET),)
        missing_before = [
            pair
            for pair in wx_datasets
            if not corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        with ExitStack() as stack:
            run_client = (
                client
                if client is not None
                else stack.enter_context(httpx.Client(verify=browser_ssl_context()))
            )
            report = weather.collect_prematch_weather(
                store, resolved, run_client, requests
            )
        transitioned = [
            pair
            for pair in missing_before
            if corpus_duckdb.has_dataset_parquet(store, pair[0], pair[1])
        ]
        corpus_duckdb.maybe_init_persistent_views(
            store, transitioned_datasets=transitioned
        )
        return asdict(report)
    finally:
        store.close()
