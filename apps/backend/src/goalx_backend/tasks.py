"""
共享任务体：cli 与 Prefect flows 调用同一实现（ADR-0005）。

背景：cli ingest-jingcai 曾绕过 capture_jingcai 静默丢失证据存证——同一
任务两份实现必然漂移（2026-09 架构评审候选 4）。Prefect flow、cli 命令
与 api 触发端点是同一任务的三个 adapter；本模块是任务实现的唯一住所。

不含调度的运维命令（backtest/校准/报表等）只有 cli 一个 adapter，仍直接
使用 task_conn 壳。
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import multiprocessing
import resource
import sqlite3
import sys
import tempfile
import time
import zlib
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures.process import BrokenProcessPool
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Never, cast

import duckdb
import httpx
from loguru import logger

from goalx_backend.betting import auto_strategy as au
from goalx_backend.betting import frozen as frozen_mod
from goalx_backend.betting import funnel as funnel_mod
from goalx_backend.betting import probes
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.funnel import (
    TRACK2_OFFSETS,
    Track2Capture,
    funnel_liveness,
    has_track2_snapshot,
    record_funnel_day,
    record_track2_snapshot,
    rederive_purchasable,
    track2_srct_consumptions,
    track2_srct_fixture_ids,
)
from goalx_backend.betting.settle import evaluate_bet, run_settlement
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    coach_changes,
    coach_crosscheck,
    corpus_duckdb,
    cutover_recompute,
    duck_limits,
    far_rows,
    formations,
    gold,
    gold_reader,
    identity_audit,
    identity_ledger,
    identity_repair,
    jc_hhad_gold,
    jc_menu,
    jc_srct_identity,
    mapping,
    ops_alerts,
    pedigree,
    player_impact,
    prematch_standings,
    price_ledger,
    publications,
    quote_evidence,
    read_manifest,
    reconcile,
    srct_tenure_reconcile,
    srct_tenure_silver,
    tm_player_identity,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data import results as rs
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    clubelo,
    corpus_diff,
    coverage_reads,
    draw_publish,
    elo_silver,
    fdhist,
    fotmob,
    guardian,
    held_audit,
    jc,
    jc_silver,
    lottery_gov,
    news_pit,
    oddsapi,
    openfootball,
    polymarket,
    propline,
    sporttery,
    srcb,
    srct,
    srct_asof,
    srct_deep,
    srct_market,
    srct_night,
    srct_odds,
    srct_prematch,
    srct_remat,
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
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES, RAW_LABEL_TO_SCOPE
from goalx_backend.data.quote_evidence import (
    bind_quote_reads,
)
from goalx_backend.db import (
    atomic,
    connect,
    connect_research,
    current_version,
    migrate,
    readonly_sqlite_uri,
    table_exists,
    utc_now_iso,
)
from goalx_backend.evaluation import (
    accuracy,
    anchor_sentinel,
    contraction,
    core15_coverage,
    edge_scan,
    h8_drift,
    isolated_recompute,
    jc_overround,
    league_mix,
    lessons,
    monthly_read,
    rag,
    shadow,
    ticket_funnel,
    weekly_agent,
)
from goalx_backend.evaluation import backtest as bt_mod
from goalx_backend.evaluation import baseline_freeze as baseline_freeze_mod
from goalx_backend.evaluation import clv as clv_mod
from goalx_backend.evaluation import (
    odds_time_audit as ota_mod,
)
from goalx_backend.evaluation.baseline_freeze import (
    anchor_label_at,
    effective_cutoff,
    freeze_anchor_baselines,
)
from goalx_backend.evaluation.replay_clock import sale_stop_ms
from goalx_backend.llm.client import ModelTier, Purpose, glm_chat
from goalx_backend.llm.collect import collect_pool_intel
from goalx_backend.llm.collect import stats_dict as intel_stats_dict
from goalx_backend.llm.m3_report import m3_protocol_report
from goalx_backend.llm.okooo_formation import collect_injury_intel, injury_stats_dict
from goalx_backend.llm.review import enqueue_post_settle
from goalx_backend.llm.sina_intel import collect_sina_injury_intel, sina_stats_dict
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling.dc_model import TIER1_COMPETITIONS, train_competition
from goalx_backend.modelling.forecast import (
    forecasts_for_fixture_between,
    generate_forecasts,
    record_coverage,
)
from goalx_backend.modelling.team_align import (
    alias_index,
    clubelo_alias_for_team,
    english_alias_census,
    nonself_srct_aliases,
    record_srct_aliases,
    record_srct_en_aliases,
    srct_alias_rows_for_teams,
    srct_en_team_ids,
    sync_clubelo_aliases,
    sync_tm_club_aliases,
)
from goalx_backend.modelling.team_align import (
    trusted_alias_sets as team_align_trusted_sets,
)
from goalx_backend.models import BetMode
from goalx_backend.settlement import ResultFacts
from goalx_backend.storage_backup import (
    BackupPolicy,
    backup_legacy_active_dbs,
    backup_workstation,
)
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    CORE_BACKUP_DOMAINS,
    StorageLayout,
    infer_domain_layout,
)


@contextmanager
def task_conn(settings: Settings | None = None) -> Generator[sqlite3.Connection]:
    """任务壳：connect → migrate → finally close（cli/flows/api 共享）。"""
    conn = (
        connect(settings.db_path, writable_peers=True)
        if settings is not None
        else connect(writable_peers=True)
    )
    try:
        migrate(conn)
        yield conn
    finally:
        conn.close()


def jingcai_snapshot(settings: Settings | None = None) -> sporttery.IngestStats:
    """竞彩全玩法快照：原始证据落盘 + append-only 入库（票 35）。"""
    active = settings or get_settings()
    with task_conn(active) as conn, polite_client() as client:
        return sporttery.capture_jingcai(
            conn, active, client, raw_root=active.observations_dir
        )


def eu_odds_snapshot() -> oddsapi.OddsIngestStats:
    """欧赔采集 + 竞彩 join + 逐请求 credit 记账（超预算抛 CreditBudgetExceeded）。"""
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
        return oddsapi.fetch_and_store_odds(
            conn, settings, client, raw_root=settings.observations_dir
        )


def propline_capture() -> propline.ProplineRunStats:
    """
    PropLine 手动快照（2026-11-01 票 06 裁决：留库 + manual CLI 入口）。

    三源停采后无调度入口——本入口保住备用重启能力（美洲/日职覆盖），
    日限额护栏由 provider 侧 429 fail-closed 保证。
    """
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
        return propline.fetch_and_store_odds(
            conn, settings, client, raw_root=settings.observations_dir
        )


def eu_odds_closing(window_minutes: int = 35) -> dict[str, object]:
    """收盘窗口尽力快照（票 32/35）：与常规采集共享月预算（同一记账路径）。"""
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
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
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
        return fdhist.import_history(conn, settings, client)


def weekly_train(
    competitions: tuple[str, ...] = TIER1_COMPETITIONS,
    *,
    half_life_days: float | None = None,
    n_boot: int | None = None,
) -> dict[str, int]:
    """DC 分池周训练（基准 + bootstrap CI 工件，票 26）；缺省参数取 settings。"""
    settings = get_settings()
    matches: dict[str, int] = {}
    with task_conn() as conn:
        for competition in competitions:
            run = train_competition(
                conn,
                competition,
                models_dir=settings.models_dir,
                half_life_days=(
                    settings.dc_half_life_days
                    if half_life_days is None
                    else half_life_days
                ),
                n_boot=settings.bootstrap_samples if n_boot is None else n_boot,
                seed=settings.bootstrap_seed,
            )
            matches[competition] = run.base.n_matches
    return matches


def forecast_daily(business_date: str | None = None) -> dict[str, int]:
    """每日在售竞彩场次 ML Forecast 生成（幂等，票 27；五大附 xG blend 票 47）。"""
    settings = get_settings()
    resolved = business_date or fx_store.beijing_business_date()
    with task_conn() as conn, corpus_duckdb.reader(settings) as process_con:
        stats = generate_forecasts(
            conn,
            process_con=process_con,
            business_date=resolved,
            models_dir=str(settings.models_dir),
        )
        # auto-paper 票 01：skip 三因逐场落覆盖账（普查 REPLACE，幂等）
        coverage = record_coverage(conn, business_date=resolved, skipped=stats.skipped)
    return {
        "generated": stats.generated,
        "duplicates": stats.duplicates,
        "xg_blended": stats.xg_blended,
        "xg_unresolved": stats.xg_unresolved,
        "skipped": len(stats.skipped),
        "covered": coverage["covered"],
    }


#: 源T 欧赔 Silver 数据集名（语料树 ``silver/srct/odds_change_event``）
_SRCT_ODDS_SILVER = "odds_change_event"
#: 源T 比赛全集 Silver 数据集名（语料树 ``silver/srct/fixture_universe``）
_SRCT_UNIVERSE_SILVER = "fixture_universe"


def baseline_freeze() -> dict[str, int]:
    """
    三锚市场基准冻结（auto-paper 票 01）：读库 as-of 冻结，无采集副作用。

    锚标签取当前北京时之前最近的冻结锚（12:30/16:30/21:00；定拍 cron 在
    锚后 3 分钟）。cutoff 封顶锚+30min 窗——晚到补跑不把补跑时刻当截止，
    锚后 >30min 的价不倒灌该锚。语料缺席降级——欧赔共识走 legacy 行源
    （通常空，eu_absent 计数），JC 面照冻不阻断。
    """
    settings = get_settings()
    label = anchor_label_at()
    if label is None:
        raise RuntimeError("当前北京时早于首锚 12:30，无锚可冻（误拍防护）")
    business_date = fx_store.beijing_business_date()
    cutoff = effective_cutoff(label, business_date)
    # 读数时源T 欧赔 Silver 数据集的构建戳（产物标识，随证据落账；读不到不伪造）
    store = CorpusStore(settings.corpus_root)
    try:
        silver_built_at = (
            str(
                publications.dataset_meta(
                    store, srct.SRCT_PROVIDER, _SRCT_ODDS_SILVER
                ).get("built_at")
                or ""
            )
            or None
        )
    finally:
        store.close()
    with task_conn() as conn:
        duck_con = None
        try:
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
        except Exception:
            logger.warning("corpus duckdb 缺席：eu_consensus 降级 legacy 行源")
        try:
            stats = freeze_anchor_baselines(
                conn,
                anchor_label=label,
                cutoff_at=cutoff,
                business_date=business_date,
                duck_con=duck_con,
                silver_built_at=silver_built_at,
            )
        finally:
            if duck_con is not None:
                duck_con.close()
    return {
        "fixtures": stats.fixtures,
        "jc_frozen": stats.jc_frozen,
        "eu_frozen": stats.eu_frozen,
        "jc_absent": stats.jc_absent,
        "eu_absent": stats.eu_absent,
        "duplicates": stats.duplicates,
    }


def auto_paper() -> dict[str, int]:
    """
    auto-v2 探针阵列落注（edge-program 票 01）。

    auto-v1 引擎已于 2026-11-11 人裁退役（v2 唯一现役——史行结算/台账照读）。

    锚后 1 分钟跑当前锚的探针组合+落注。校准探针（常亮）：claimed-EV
    每场最优 top-3 全四玩法平注 ¥2（¥6/晚），edge_source=calibration_probe；
    陈盘/滚存/价格带探针熄灯记零注留痕（点亮=扫描器晋升+人裁改参数升
    版本）；彩池三玩法期次一票随本引擎落（source=auto-v2，¥20/晚测量帽
    内）；官方性同比对与台账沿用 v1 通道。语料缺席降级 legacy reads
    （与 freeze 同款）。
    """
    label = anchor_label_at()
    if label is None:
        raise RuntimeError("当前北京时早于首锚 12:30，无锚可跑（误拍防护）")
    settings = get_settings()
    with task_conn() as conn:
        reads = None
        try:
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
        except Exception:
            duck_con = None
            logger.warning("corpus duckdb 缺席：auto-v2 资格校验降级 legacy reads")
        run_at = datetime.now(UTC)
        try:
            if duck_con is not None:
                reads = bind_quote_reads(
                    conn,
                    duck_con,
                    # 身份边界（批 1）：只认决策时刻已确认的身份（as-of）
                    mapping.confirmed_sid_resolver(
                        conn, as_of=run_at.isoformat(timespec="seconds")
                    ),
                )
            stats = probes.run_auto_v2(
                conn, run_at=run_at, anchor_label=label, reads=reads
            )
        finally:
            if duck_con is not None:
                duck_con.close()
    logger.info("auto-v2 anchor: {}", stats)
    return stats


def odds_anchor_dense() -> dict[str, object]:
    """
    停售加密探测 + 开售锚轮询（票 47/04；feed-cutover 票 01 收窄）。

    原双锚的 odds_api 拉取双腿已拔（2026-11-07）：三源停采后零候选
    零产出空转，锚真值已由源T as-of 永久承担（CLV=srct_closing_prob、
    陈盘=sharp as-of，2026-09-25 裁决）。本任务唯一活腿=探针——候选面
    已切广义已链（odds_api ∪ 源T 链），停售加密采样与显式 stopped
    迁移检测自此复活。零候选零请求（开售轮询带内除外，票 04）；探测
    异常降级留痕不炸拍（票 04 F1：让位一拍，不丢跨拍状态）。
    """
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
        try:
            probe = sporttery.probe_sale_stops(
                conn, settings, client, raw_root=settings.observations_dir
            )
        except (httpx.HTTPError, ValueError, sqlite3.Error) as exc:
            logger.warning("sale probe degraded（{}）：本拍停售检测/开售轮询让位", exc)
            probe = sporttery.SaleStopProbe()
    return {
        "sale_stop_probe": {
            "candidates": probe.candidates,
            "stopped": len(probe.stopped),
        },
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


def srcb_collect() -> dict[str, object]:
    """
    源B变化时序采集（票 49 采集先行，2026-09-21 用户裁决）。

    低频回溯式：未开赛彩池场次（36h 窗）× 17 核心 pid，每日两拍；连续
    拉取并集自然积累完整路径。只攒语料不接消费端——mid↔fixture 身份
    绑定与交叉验证属票 49 后半程。
    """
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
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
    resolved = settings if settings is not None else get_settings()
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
                now_fn=now_fn,
                window=window,
                request_cap=(
                    srct.NIGHT_REQUEST_CAP if request_cap is None else request_cap
                ),
                sleeper=sleeper,
                seasons=seasons,
                jc_phase=jc_phase,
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
        conn = connect(path, readonly=True)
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
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    now = datetime.now(UTC)
    prematch: list[tuple[str, datetime]] = []
    listed_sporttery: frozenset[str] = frozenset()
    effective_polymarket: frozenset[str] = listed_polymarket_sids
    prematch_degraded: str | None = None
    try:
        with task_conn(resolved) as conn:
            prematch = srct_prematch.jc_prematch_candidates(conn, now)
    except (sqlite3.Error, ValueError) as exc:  # I3：坏 kickoff 串只降级本相位
        prematch_degraded = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("prematch 候选解析降级（{}）：本轮赛前拍让位", exc)
    try:
        with task_conn(resolved) as conn:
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
                decision_conn = stack.enter_context(task_conn(resolved))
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
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with task_conn(resolved) as conn:
            return srct_shift.run_pre_salestop_fastlane(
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
    finally:
        store.close()


def _run_srct_shift_post_beat(resolved: Settings, payload: dict[str, object]) -> None:
    if (
        mapping_sync is _DEFAULT_MAPPING_SYNC
        and srct_remat_run is _DEFAULT_SRCT_REMAT_RUN
    ):
        try:
            payload.update(
                _run_segment_in_child(_srct_shift_post_beat_worker, resolved)
            )
        except BrokenProcessPool as exc:
            note = f"post_beat_child_lost: {exc}"
            logger.warning("post-beat subprocess failed: {}", note)
            payload["mapping_sync"] = {"degraded": note}
            payload["remat"] = {"degraded": note}
        return
    try:
        payload["mapping_sync"] = mapping_sync()
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat mapping sync degraded: {}", exc)
        payload["mapping_sync"] = {"degraded": str(exc)}
    try:
        payload["remat"] = srct_remat_run(allow_full=False)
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
        out["mapping_sync"] = mapping_sync(settings=settings)
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat mapping sync degraded: {}", exc)
        out["mapping_sync"] = {"degraded": str(exc)}
    try:
        out["remat"] = srct_remat_run(allow_full=False, settings=settings)
    except (sqlite3.Error, duckdb.Error, OSError, EOFError) as exc:
        logger.warning("post-beat remat degraded: {}", exc)
        out["remat"] = {"degraded": str(exc)}
    return out


_SRCT_REMAT_CRON = "10 8 * * *"
_GOLD_REBUILD_CRON = "40 8 * * *"
_SRCT_DEEP_SILVER_CRON = "55 8 * * *"
_PLAYER_IMPACT_REMAT_CRON = "5 8 * * *"
_MORNING_MATERIALIZE_CRON = "5 8 * * *"


def _maybe_silver_lock(
    store: CorpusStore, *, lock_held: bool
) -> AbstractContextManager[None]:
    """Acquire ``silver_build_lock`` unless caller already holds it."""
    if lock_held:
        return nullcontext()
    return srct_remat.silver_build_lock(store)


def _in_child_process() -> bool:
    """True when executing inside a spawned worker process (never nest pools)."""
    return multiprocessing.current_process().name != "MainProcess"


def srct_remat_run(
    *,
    full: bool = False,
    allow_full: bool = True,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """
    源T silver 增量物化（票 11）：夜班后定拍，A 线参考链保鲜。

    fixture/xg 按水位门控全量；odds 水位增量（触及分区重写）；护栏命中
    自动全量兜底。full=True 强制全量（维护口径）。allow_full=False 用于
    拍后增量钩子（遇全量护栏直接让位，避免在 worker-1 内触发全量重建）。
    lock_held=True 时调用方已持有 ``silver_build_lock``（早间六段编排流）。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        if lock_held:
            report = srct_remat.run_remat(
                store, full=full, allow_full=allow_full, lock_held=True
            )
        elif allow_full:
            report = srct_remat.run_remat(store, full=full)
        else:
            report = srct_remat.run_remat(store, full=full, allow_full=False)
    except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
        _record_publication(
            resolved,
            publications.SRCT_REMAT_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={"next_run_at": _next_run(_SRCT_REMAT_CRON)},
        )
        raise
    finally:
        store.close()
    if (
        not allow_full
        and report.mode == "deferred"
        and any(
            d.startswith(srct_remat.FULL_DEFERRED_POST_BEAT_PREFIX)
            for d in report.degraded
        )
    ):
        return asdict(report)
    # 发布账（续修批 3）：每拍一行——日报据「当日有无此账」判定拍是否漏跑
    status = (
        publications.STATUS_FAILED
        if report.mode == "degraded"
        else (
            publications.STATUS_DEFERRED
            if report.mode == "deferred" or report.busy
            else publications.STATUS_BUILT
        )
    )
    reads, new = _remat_counts(report)
    _record_publication(
        resolved,
        publications.SRCT_REMAT_DATASET,
        status=status,
        note=report.busy or "; ".join(report.degraded)[:160],
        inputs={
            "mode": report.mode,
            "built_at": report.built_at,
            "repaired_raw": report.repaired_raw,
            "next_run_at": _next_run(_SRCT_REMAT_CRON),
        },
        reads=reads,
        new=new,
    )
    return asdict(report)


_DEFAULT_SRCT_REMAT_RUN = srct_remat_run


def settlement_sweep(settings: Settings | None = None) -> dict[str, int]:
    """结算批跑（配合开奖导入；paper/live 统一引擎）。"""
    with task_conn(settings) as conn:
        return run_settlement(conn)


def _gold_rebuild_market_worker(
    settings: Settings,
) -> srct_market.SilverMarketReport:
    """段体（market）：子进程内自建 store，退出即由 OS 全额回收。"""
    store = CorpusStore(settings.corpus_root)
    try:
        return srct_market.build_market_quotes(store)
    finally:
        store.close()


def _gold_rebuild_gold_worker(settings: Settings) -> gold.GoldBuildReport:
    """段体（gold）：face 迁移 + 语料桥连接 + 全量重算，全在子进程内。"""
    store = CorpusStore(settings.corpus_root)
    try:
        face = connect(settings.db_path, writable_peers=True)
        try:
            migrate(face)  # admin_match_exclusions 缺表即 fail-closed 的前提
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=True)
            duck_limits.apply_build_limits(duck_con)
            try:
                return gold.build_match_features(store, face, duck_con)
            finally:
                duck_con.close()
        finally:
            face.close()
    finally:
        store.close()


def _gold_rebuild_derivations_worker(settings: Settings) -> dict[str, object]:
    """段体（派生）：自算 Elo 与赛前积分榜——各自输入（完赛语料/热身赛果）变了才重算。"""
    store = CorpusStore(settings.corpus_root)
    try:
        face = connect(settings.db_path, writable_peers=True)
        try:
            migrate(face)
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
            duck_limits.apply_build_limits(duck_con)
            try:
                out: dict[str, object] = {}
                if elo_silver.elo_stale_reason(store, face) is not None:
                    out["elo"] = asdict(
                        elo_silver.build_elo_self(store, face, duck_con)
                    )
                if prematch_standings.standings_stale_reason(store, face) is not None:
                    out["standings"] = prematch_standings.rebuild_prematch_standings(
                        face, store, duck_con
                    )
                return out
            finally:
                duck_con.close()
        finally:
            face.close()
    finally:
        store.close()


def _rebuild_stale_derivations(
    store: CorpusStore,
    settings: Settings,
    payload: dict[str, object],
    *,
    spawn_segments: bool = True,
) -> tuple[dict[str, object], dict[str, object] | None, dict[str, object] | None]:
    """
    派生保鲜段：(落后原因, 重算报告, 让位报告)。

    两路输入都没变=不跑；有落后即在子进程重算，硬死 → 让位报告（明日自愈）；
    一般异常上抛=整轮失败，不拿旧派生面出新特征。
    """
    face = connect(settings.db_path, readonly=True)
    try:
        stale: dict[str, object] = {
            "elo": elo_silver.elo_stale_reason(store, face),
            "standings": prematch_standings.standings_stale_reason(store, face),
        }
    finally:
        face.close()
    if not any(stale.values()):
        return {}, None, None
    logger.info("gold-rebuild derivations stale ({}), rebuilding", stale)
    built, deferred = (
        _segment_in_child_or_defer(
            _gold_rebuild_derivations_worker,
            settings,
            "derivations",
            {**payload, "stale": stale},
        )
        if spawn_segments
        else _segment_in_child_or_defer(
            _gold_rebuild_derivations_worker,
            settings,
            "derivations",
            {**payload, "stale": stale},
            spawn_segments=False,
        )
    )
    if deferred is not None:
        return {"stale": stale}, None, deferred
    return {"stale": stale}, cast("dict[str, object]", built), None


def _run_segment_in_child[T](func: Callable[[Settings], T], settings: Settings) -> T:
    """
    段级进程隔离（gold-rebuild 内存收口票 04，票 03 裁决 P2）。

    重段各起独立 spawn 子进程：段退出 OS 全额回收，Python arena 高水位
    残留根治（gunicorn max_requests 同哲学；2026-11-06 晨间 30GB swap
    实录的挤压根因）。ProcessPoolExecutor 会复用 worker，必须**每段独立
    with 块**——段末 shutdown 退出进程才回收。子进程不持锁：父进程全程
    独占 silver_build_lock，窗口语义不变。
    """
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=ctx) as ex:
        return ex.submit(func, settings).result()


def _segment_in_child_or_defer[T](
    func: Callable[[Settings], T],
    settings: Settings,
    tag: str,
    payload: dict[str, object],
    *,
    spawn_segments: bool = True,
) -> tuple[T | None, dict[str, object] | None]:
    """
    段子进程执行；硬死（OOM 等）→（None, deferred 报告）让位明日自愈。

    当 ``spawn_segments=False`` 或已运行在 spawn 子进程内时直接同进程执行，
    严禁嵌套派生孙级 ``ProcessPoolExecutor``。

    只捕 BrokenProcessPool：spawn 基建本身失败（executor 信号量 OSError
    等）不转 deferred 而硬闯 Crashed——环境级故障需人眼，静默让位会把
    每日定拍变成永久跳过（correctness 2026-11-06 裁决=fail-loud）。
    """
    if not spawn_segments or _in_child_process():
        return func(settings), None
    try:
        return _run_segment_in_child(func, settings), None
    except BrokenProcessPool as exc:
        note = f"deferred_segment_child_lost_{tag}: {exc}"
        logger.warning("gold-rebuild {}", note)
        return None, {**payload, "deferred": note}


def gold_rebuild(
    *,
    settings: Settings | None = None,
    lock_held: bool = False,
    spawn_segments: bool = True,
) -> dict[str, object]:
    """
    Gold 日频重算（misprice 票 03①）+ 发布账（续修批 2d）。

    段体结果无论建成/让位/失败都落 ``build_publications``：让位记原因
    （锁忙/余量不足）与此刻 Gold 缺口（深度完场未进 match_features 的场），
    旧好产物仍在盘上可读；下一可运行时点=次日 08:40 定拍。
    """
    resolved = settings if settings is not None else get_settings()
    try:
        # 构建前盘上 Gold 的行数：新增计数的基线（构建会改写它，须在读段体之前取）
        prior = _prior_gold_rows(resolved)
        result = _gold_rebuild_segments(
            settings=resolved,
            lock_held=lock_held,
            spawn_segments=spawn_segments,
        )
    except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
        _record_publication(
            resolved,
            publications.GOLD_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={"next_run_at": _next_run(_GOLD_REBUILD_CRON)},
        )
        raise
    note = str(result.get("deferred") or "")
    gold = cast("dict[str, object] | None", result.get("gold"))
    duck_note = str(gold.get("duckdb") or "") if gold is not None else ""
    if not note and duck_note.startswith("view_refresh_"):
        note = duck_note
    # 产物已重建即发布成功；段后让位（只是视图刷新被跳过）进 note，不改记让位
    built = "gold" in result
    reads, new = _gold_counts(gold, prior)
    _record_publication(
        resolved,
        publications.GOLD_DATASET,
        status=publications.STATUS_BUILT
        if built
        else (publications.STATUS_DEFERRED if note else publications.STATUS_FAILED),
        note=note,
        inputs={
            **_gold_inputs(result.get("gold")),
            **_gold_elo_inputs(result),
            "next_run_at": _next_run(_GOLD_REBUILD_CRON),
        },
        backlog=_duck_backlog(resolved),
        reads=reads,
        new=new,
    )
    return result


def _gold_elo_inputs(result: dict[str, object]) -> dict[str, object]:
    """发布账输入水位：自算 Elo 本轮是否重算及原因/版本（未重算=输入未变）。"""
    report = result.get("elo")
    stale = cast("dict[str, object]", result.get("stale") or {})
    if report is None:
        return {"elo_rebuilt": False, "elo_stale": stale.get("elo")}
    built = cast("dict[str, object]", report)
    return {
        "elo_rebuilt": True,
        "elo_stale": stale.get("elo"),
        "elo_built_at": built.get("built_at"),
        "elo_rows": built.get("written"),
    }


def _prior_gold_rows(resolved: Settings) -> tuple[bool, int | None]:
    """
    构建前盘上 Gold 的 ``(是否有 _meta 文件, 行数)``。

    文件在而行数读不出（坏体/降级态的 ``_meta`` 没有 rows）=行数 ``None``——
    与「盘上原本没有」分开，后者才谈得上「写出的行全是新增」。
    """
    store = CorpusStore(resolved.corpus_root)
    try:
        path = store.gold_path(gold_reader.GOLD_PROVIDER, publications.GOLD_DATASET)
        return path.joinpath("_meta.json").exists(), (
            publications.io_count(gold_reader.read_gold_meta(store).get("rows"))
        )
    finally:
        store.close()


def _gold_counts(
    gold: object, prior: tuple[bool, int | None]
) -> tuple[int | None, int | None]:
    """
    Gold 一拍的读/新增计数：``(读入的全集行数, 相对构建前盘上行数的新增)``。

    ``reads``取产出行数——构建器一场一行，``fixture_universe`` 读入多少行就写出
    多少行（``gold.build_match_features`` 现行实现）。``new``=行数相对构建前盘上
    那版的增量；盘上原本没有 ``_meta``（首次构建）即写出的行全是新增；盘上行数
    读不出、或行数不增反减（输入回缩）记未知。
    """
    rows = publications.io_count(_gold_inputs(gold).get("gold_rows"))
    if rows is None:
        return None, None
    existed, prior_rows = prior
    new = rows if not existed else (None if prior_rows is None else rows - prior_rows)
    return rows, new if new is not None and new >= 0 else None


def _gold_inputs(gold: object) -> dict[str, object]:
    """段体报告 → 发布账输入水位（非 dict 形态如实为空）。"""
    report = cast("dict[str, object]", gold) if isinstance(gold, dict) else {}
    return {
        "gold_built_at": report.get("built_at"),
        "gold_rows": report.get("rows"),
        # 实际读入清单摘要（五个 Silver 数据集逐文件 + 运行面三表行集）
        "gold_read_manifest": report.get("read_manifest"),
    }


def _duck_backlog(resolved: Settings) -> dict[str, object]:
    """Gold 缺口（只读 duck）；桥缺席降级如实标注。"""
    try:
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    except (duckdb.Error, OSError):
        return {"degraded": True}
    try:
        return publications.gold_backlog(duck_con)
    finally:
        duck_con.close()


def _record_publication(  # noqa: PLR0913 读/新增计数是一对具名关键字，不并成元组
    resolved: Settings,
    dataset: str,
    *,
    status: str,
    note: str = "",
    inputs: dict[str, object] | None = None,
    backlog: dict[str, object] | None = None,
    reads: int | None = None,
    new: int | None = None,
) -> None:
    """
    发布账落行（运行面库；独立短连接，不复用段体连接）。

    ``reads``/``new``=这一拍读了多少输入、产生了多少新增（非负整数；没读、
    读不到或不适用一律不传——账上落 ``null``，日账据此标 ``reads_unknown``，
    不拿 0 冒充「读到了零个」）。坏值降级成未知、不抛：计数出不了错把一次
    已建成的发布变成任务失败。
    """
    conn = connect(resolved.db_path, writable_peers=True)
    try:
        migrate(conn)
        publications.record_publication(
            conn,
            dataset,
            status=status,
            note=note,
            inputs={**publications.io_counts(reads, new), **(inputs or {})},
            backlog=backlog,
        )
    finally:
        conn.close()


def _remat_counts(report: srct_remat.RematReport) -> tuple[int | None, int | None]:
    """
    源T silver 增量物化一拍的读/新增计数：``(自水位起读到的新工件数, 新增行数)``。

    ``reads``=各数据集自上次水位起的新工件数之和——增量物化这一拍真正取用的
    输入（``skip``=零新工件，如实记 0；``busy``=没读，记未知；全量兜底同口径，
    不计全量重读）。``new``：``skip``=零写入即 0；其余模式（增量/全量）报告里
    只有重写行的总数、没有相对上一版的增量——如实记未知，不由总数反推。
    """
    if report.busy:
        return None, None
    reads = sum(report.new_raw.values()) + sum(report.repaired_raw.values())
    return reads, 0 if report.mode == "skip" else None


def _jc_silver_kickoff_degraded(reason: str) -> dict[str, object]:
    """
    五玩法 Silver 段体的让位载荷：开球覆写降级（票 11），``reason`` 具名。

    与段体硬死的让位载荷同形（``{"deferred": note}``，见
    ``_segment_in_child_or_defer``）——父进程据此记发布账 ``deferred``。note 是
    操作者读的那一句：前缀点名是开球覆写降级，后接 mapping 给出的原因（桥缺席 /
    全集读不出 / 全集读空可区分）。
    """
    return {"deferred": f"kickoff overrides degraded: {reason}"[:200]}


def _jc_silver_worker(
    settings: Settings,
) -> jc_silver.SilverJcSpReport | dict[str, object]:
    """
    段体（五玩法 Silver）：子进程内自建 store，退出即由 OS 全额回收。

    开球覆写**降级**时不构建，返回让位载荷（:func:`_jc_silver_kickoff_degraded`）：
    回落到台账开球等于拿降级的输入发布（历史回填场为 NULL）。判断留在子进程里
    ——护栏与覆写出自对全集的同一次读，父进程不另读一遍。
    """
    store = CorpusStore(settings.corpus_root)
    try:
        face = connect(settings.db_path, writable_peers=True)
        try:
            migrate(face)
            try:
                duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
            except (duckdb.Error, OSError) as exc:
                logger.warning("jc-silver-rebuild 语料桥缺席：{}", exc)
                return _jc_silver_kickoff_degraded(mapping.BRIDGE_UNAVAILABLE)
            try:
                kickoffs = mapping.srct_kickoff_overrides(face, duck_con)
            finally:
                duck_con.close()
            if kickoffs.degraded is not None:
                return _jc_silver_kickoff_degraded(kickoffs.degraded)
            return jc_silver.build_sp_change_events(
                store, kickoff_overrides=kickoffs.overrides
            )
        finally:
            face.close()
    finally:
        store.close()


def jc_silver_rebuild(*, settings: Settings | None = None) -> dict[str, object]:
    """
    五玩法 Silver 周定拍（续修批 2d）：新 Bronze 进 ``jc_sp_change_event``。

    与 remat/gold 共用 ``silver_build_lock`` 与内存护栏（锁内测余量）；全量
    重读 Bronze 在 spawn 子进程内跑。发布账带**逐玩法待同步场数**（最新
    Bronze 里该玩法有清单却零事件——区分缺数据与加工延迟；具体 ID 清单见
    身份日账）与实际输入的 Bronze 锚；让位/失败同样留账并记下一可运行时点
    （下周二 03:40）。

    让位（票 11）：开球覆写降级（语料桥缺席 / 全集读不出、读空而库里有依赖
    它的链）时这一拍不发布——与 HHAD Gold 在目录降级时同一处置：发布账记
    ``deferred``、note 具名，盘上的上一份好银层保持可读，输入恢复后的下一次
    重建照常。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)

    def deferred_row(note: str) -> dict[str, object]:
        logger.warning("jc-silver-rebuild {}", note)
        _record_publication(
            resolved,
            publications.JC_SILVER_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={"next_run_at": _next_run(_JC_SILVER_CRON)},
        )
        return {"deferred": note}

    try:
        try:
            with srct_remat.silver_build_lock(store):
                headroom = srct_remat.headroom_bytes()
                if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                    return deferred_row(
                        f"deferred_low_headroom: {headroom / 1024**3:.1f}GiB"
                    )
                try:
                    # 构建前盘上银层的事件行数：新增计数的基线（锁内读——构建会改写它）
                    prior = _jc_silver_prior(store)
                    report, deferred = _segment_in_child_or_defer(
                        _jc_silver_worker, resolved, "jc_silver", {}
                    )
                except read_manifest.InputDrift as exc:
                    # 构建期间上游更新（读前清单与读后复核对不上）：让位不发布
                    return deferred_row(str(exc)[:200])
                except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
                    _record_publication(
                        resolved,
                        publications.JC_SILVER_DATASET,
                        status=publications.STATUS_FAILED,
                        note=f"{type(exc).__name__}: {exc}"[:200],
                        inputs={"next_run_at": _next_run(_JC_SILVER_CRON)},
                    )
                    raise
                if deferred is None and isinstance(report, dict):
                    # 段体输入降级（开球覆写读不出）：段体自己给出的让位载荷，
                    # 与子进程硬死同一条通道——不发布
                    deferred = report
                if deferred is not None:
                    return deferred_row(str(deferred.get("deferred") or ""))
                silver_report = cast("jc_silver.SilverJcSpReport", report)
                view_refresh = ""
                for attempt in range(3):
                    try:
                        corpus_duckdb.build_corpus_duckdb(store)
                        view_refresh = "ok"
                        break
                    except duckdb.Error as exc:
                        view_refresh = f"{type(exc).__name__}: {exc}"[:160]
                        logger.warning(
                            "corpus.duckdb 视图刷新锁占（第 {} 次）：{}",
                            attempt + 1,
                            exc,
                        )
                        time.sleep(10)
                else:
                    view_refresh = f"view_refresh_failed: {view_refresh}"
        except srct_remat.RematLockBusy as exc:
            return deferred_row(f"deferred_silver_build_lock_busy: {exc}")
    finally:
        store.close()
    payload = asdict(silver_report)
    _record_publication(
        resolved,
        publications.JC_SILVER_DATASET,
        status=publications.STATUS_BUILT,
        # Silver 已建成=发布成功；视图刷新失败（读口仍用旧视图）如实进 note
        note="" if view_refresh == "ok" else view_refresh,
        inputs={
            "built_at": silver_report.built_at,
            "bronze_anchor": silver_report.bronze_anchor,
            # 实际读入清单摘要（读了哪个 Bronze 前缀、目录面哪一版）
            "read_manifest": silver_report.read_manifest,
            "next_run_at": _next_run(_JC_SILVER_CRON),
        },
        backlog={"pending_match_counts": dict(silver_report.pending_match_counts)},
        reads=silver_report.matches,
        new=_jc_silver_new(silver_report, prior),
    )
    return payload


def _jc_silver_events(meta: Mapping[str, object]) -> int | None:
    """五玩法 Silver ``_meta`` 的总事件行数（各玩法事件数齐才加总；缺任一=None）。"""
    total = 0
    for play in jc.PLAYTYPES:
        count = publications.io_count(meta.get(f"events_{play}"))
        if count is None:
            return None
        total += count
    return total


def _jc_silver_prior(store: CorpusStore) -> tuple[bool, int | None]:
    """构建前盘上五玩法 Silver 的 ``(是否有 _meta 文件, 事件行数)``。"""
    root = store.silver_path(jc.JC_PROVIDER, publications.JC_SILVER_DATASET)
    return root.joinpath("_meta.json").exists(), _jc_silver_events(
        publications.dataset_meta(store, jc.JC_PROVIDER, publications.JC_SILVER_DATASET)
    )


def _jc_silver_new(
    report: jc_silver.SilverJcSpReport, prior: tuple[bool, int | None]
) -> int | None:
    """
    五玩法 Silver 一拍的新增：事件行数相对构建前盘上那版的增量。

    盘上原本没有 ``_meta``（首次构建）即写出的行全是新增；盘上行数读不出、或
    不增反减（latest 行被更短的收口行顶替）记未知——不取绝对值冒充新增。
    """
    total = sum(getattr(report, f"events_{play}") for play in jc.PLAYTYPES)
    existed, prior_events = prior
    new = (
        total
        if not existed
        else (None if prior_events is None else total - prior_events)
    )
    return new if new is not None and new >= 0 else None


def _gold_rebuild_segments(  # noqa: PLR0911, C901 deferred 状态机：锁忙/三探/派生保鲜/两段子进程硬死，线性分支即审计面
    *,
    settings: Settings | None = None,
    lock_held: bool = False,
    spawn_segments: bool = True,
) -> dict[str, object]:
    """
    Gold 日频重算（misprice 票 03①）：market_quote 保鲜 + gold 全量重建。

    remat 08:10 只物化 odds/fixture/xg——market_quote（gold 收盘族输入）
    曾停摆月余无任何红面（2026-10-07 后 ou_line_drift 对当月全缺，票 03④
    根因坐实）。本任务银段先重物化 market_quote（asian_odds+over_down
    bronze 幂等全量）再 gold 全量重算，08:40 定拍赶在 09:05 晨检 gold
    新鲜度面前。settings 注入口只服务测试接缝。

    内存护栏（票 03 运行实录 2026-11-02 首班；票 04 内存收口）：market/
    gold 两重段各起 spawn 子进程执行——段退出 OS 全额回收，arena 残留
    根治；子进程硬死（OOM 等）→ BrokenProcessPool → deferred 让位明日
    自愈，不硬闯 Crashed。

    构建互斥（boundary-hardening 票 02）：market_quote 面与手工
    srct-market/srct-odds 同走 silver_build_lock（同一把 srct_remat_lock）
    ——撞锁（如 08:10 全量 remat 未收班）即 deferred 让位，不并行重建。

    余量探测在预算内（票 07③）：先持 silver_build_lock（重任务并发
    预算=1），锁内测余量——"通过余量检查"即蕴含"独占预算"，启动瞬间
    两任务同时通过检查后各自分配内存的窗口被关死。口径/下限与 remat
    全量同源（srct_remat.headroom_bytes / FULL_REMAT_MIN_HEADROOM_BYTES）。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    store = CorpusStore(resolved.corpus_root)
    derivations: dict[str, object] = {}
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = f"deferred_low_headroom: {headroom / 1024**3:.1f}GiB"
                logger.warning("gold-rebuild {}", note)
                return {"deferred": note}  # with 出口释放预算，明日定拍自愈
            market_report, deferred = (
                _segment_in_child_or_defer(
                    _gold_rebuild_market_worker, resolved, "market", {}
                )
                if spawn_segments
                else _segment_in_child_or_defer(
                    _gold_rebuild_market_worker,
                    resolved,
                    "market",
                    {},
                    spawn_segments=False,
                )
            )
            if deferred is not None:
                return deferred
            market_report = cast(
                "srct_market.SilverMarketReport", market_report
            )  # helper 契约：二者恰一非 None，cast 仅收窄
            # 段间余量复探（2026-11-05 OOM 收口）：子进程退出=OS 全额回收，
            # 复探见真值；不足即 deferred（明日自愈）不硬闯 Crashed
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = (
                    f"deferred_midrun_low_headroom_before_gold:"
                    f" {headroom / 1024**3:.1f}GiB"
                )
                logger.warning("gold-rebuild {}", note)
                return {"deferred": note, "market": asdict(market_report)}
            # 自算 Elo 保鲜（quant-data-repair 票 04 / 用户故事 18）：elo_self 不是
            # 任何定拍的产物，完赛语料扩了它不会自己跟——旧特征因此被用到新比赛
            # 切片（11-28 复审 2,782 场缺 Elo）。输入摘要变了才重算。
            derivations, rebuilt, deferred = _rebuild_stale_derivations(
                store,
                resolved,
                {"market": asdict(market_report)},
                spawn_segments=spawn_segments,
            )
            if deferred is not None:
                return deferred
            # 派生段已重算即进账：后续任一段让位时发布账也要记到（correctness I3）
            elo_block: dict[str, object] = {**derivations, **(rebuilt or {})}
            try:
                report, deferred = (
                    _segment_in_child_or_defer(
                        _gold_rebuild_gold_worker,
                        resolved,
                        "gold",
                        {"market": asdict(market_report), **elo_block},
                    )
                    if spawn_segments
                    else _segment_in_child_or_defer(
                        _gold_rebuild_gold_worker,
                        resolved,
                        "gold",
                        {"market": asdict(market_report), **elo_block},
                        spawn_segments=False,
                    )
                )
            except read_manifest.InputDrift as exc:
                # 构建期间上游更新（读前清单与读后复核对不上）：让位不发布，
                # 盘上一份好 Gold 保持可读；已经重算的派生段照常进账
                note = str(exc)[:200]
                logger.warning("gold-rebuild {}", note)
                return {
                    "deferred": note,
                    "market": asdict(market_report),
                    **elo_block,
                }
            if deferred is not None:
                return deferred
            report = cast("gold.GoldBuildReport", report)  # 同上
            # correctness F3：API 只读连接短暂持锁会让视图刷新（写开库）
            # IOException——gold/meta 已落盘，视图路径绑定刷新本近幂等，
            # 短重试后仍占则记账跳过（明日自愈），不让日频面假红
            # 桥重建段前同探（本段只 CREATE OR REPLACE VIEW=元数据级，
            # 廉价；探的是后续首个消费方进场前的系统余量水位）
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = (
                    f"deferred_midrun_low_headroom_before_duckdb:"
                    f" {headroom / 1024**3:.1f}GiB"
                )
                logger.warning("gold-rebuild {}", note)
                return {
                    "deferred": note,
                    "market": asdict(market_report),
                    "gold": asdict(report),
                    **elo_block,
                }
            duckdb_note = "view_refresh_skipped:duck-lock"
            for attempt in range(3):
                try:
                    duckdb_note = str(corpus_duckdb.build_corpus_duckdb(store))
                    break
                except duckdb.Error as exc:
                    logger.warning(
                        "corpus.duckdb 视图刷新锁占（第 {} 次）：{}", attempt + 1, exc
                    )
                    time.sleep(10)
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        logger.warning("gold-rebuild {}", note)
        return {"deferred": note}
    finally:
        store.close()
    return {
        "market": asdict(market_report),
        "gold": {**asdict(report), "duckdb": duckdb_note},
        **elo_block,
    }


def draw_results_sync(settings: Settings | None = None) -> dict[str, object]:
    """
    赛果自动同步（票 76 切换：源T 日页物化落事实，官方 uniform 兜底+审计）。

    链序即分工：映射链刷新（票 77，kickoff canonical 顺带校准）→ 源T
    物化（零请求，已覆盖场落事实）→ uniform 同步（no-冲正规则天然把它
    限制在差集场与官方 void 观测——审计源顺手救兜底）。语料桥缺席 →
    源T 段降级跳过，uniform 独走（票 44 行为不变）。无待出赛果时
    uniform 零请求跳过（零成本，与 eu-odds-closing 同模式）。
    """
    active = settings or get_settings()
    conn_cm = task_conn(settings) if settings is not None else task_conn()
    anchor_cm = corpus_anchor(settings) if settings is not None else corpus_anchor()
    with (
        conn_cm as conn,
        anchor_cm as duck_con,
        polite_client() as client,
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
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    if apply:
        conn = connect(resolved.db_path, writable_peers=True)
        migrate(conn)  # 回填写的是 v78 两列：与 task_conn 同款壳（connect → migrate）
    else:
        conn = connect(resolved.db_path, readonly=True)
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


def _write_jsonl(path: Path, rows: Sequence[dict[str, object]]) -> None:
    """逐键清单落盘（一行一 JSON；确定序由调用方保证）。"""
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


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
    resolved = settings if settings is not None else get_settings()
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
    resolved = settings if settings is not None else get_settings()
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


def _diff_temp_dir(after: Path) -> Path:
    """差分 spill 目录：数据集所属语料树的 tmp（找不到树形则退回系统临时目录）。"""
    for parent in Path(after).resolve().parents:
        if parent.name in {"silver", "gold"}:
            return parent.parent / "tmp"
    return Path(tempfile.gettempdir())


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
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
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
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
        stats = understat.sync_understat(
            conn,
            settings,
            client,
            alias=alias_index(conn),
            seasons=seasons,
            leagues=leagues or rs.UNDERSTAT_DEFAULT_LEAGUES,
        )
    return understat.stats_dict(stats)


@contextmanager
def corpus_anchor(
    settings: Settings | None = None,
) -> Generator[duckdb.DuckDBPyConnection | None]:
    """Srct 收盘锚连接统一开关（票 75）：无锁 Parquet 内存视图，缺席降级 None。"""
    try:
        con = corpus_duckdb.connect_lockfree(settings or get_settings())
    except (duckdb.Error, OSError) as exc:
        logger.warning("clv srct anchor unavailable, degraded: {}", exc)
        con = None
    try:
        yield con
    finally:
        if con is not None:
            con.close()


def mapping_sync(*, settings: Settings | None = None) -> dict[str, object]:
    """
    跨源映射同步（票 77）：链物化 + kickoff 校准 + 别名补源。

    物化 fixture↔源T sid 链、kickoff canonical 校准、srct/clubelo 别名
    补源。语料桥缺席（首夜 silver 落地前/库未建）降级零动作不抛错——
    与 CLV 收盘锚同款降级哲学。别名落库走属主（modelling/team_align）。

    live 兜底（odds-read-switch 票 01）：当期班 srct_shift_matches 行
    （checkpoint 缺席降级空表）参与在售场解析——universe 优先、开球
    ±10min 硬门。

    英文别名活水（identity-alias 票 01）：已链场次重解析归档 odds 原页
    取源T英文名 → srct_en 别名（队级幂等门兜常态成本）；clubelo 桥以
    srct_en 解饿；尾附竞彩 universe 英文可解析普查。
    """
    conn_cm = task_conn(settings) if settings is not None else task_conn()
    anchor_cm = corpus_anchor(settings) if settings is not None else corpus_anchor()
    corpus_root = settings.corpus_root if settings is not None else None
    with conn_cm as conn, anchor_cm as duck_con:
        trusted_aliases = team_align_trusted_sets(conn)
        # 生产同步要写：当期班库/表缺席照旧建出来、读成已知空（缺省不建）
        live_rows = _live_mapping_rows(corpus_root=corpus_root, allow_create=True)
        controlled_created = 0
        if live_rows:
            pm_sids = mapping.listed_polymarket_srct_sids(conn)
            controlled_created = mapping.materialize_controlled_shift_fixtures(
                conn,
                live_rows,
                team_aliases=trusted_aliases,
                listed_polymarket_sids=pm_sids,
            )
        stats = mapping.sync_fixture_links(
            conn,
            duck_con,
            team_aliases=trusted_aliases,
            live_rows=live_rows,
            # 存量复核（批 1）：已有链行（含活窗外）每拍按当前可信别名与对阵
            # 重解析；从未链过的历史场仍冻结
            recheck_linked=True,
        )
        aliases = record_srct_aliases(conn, stats.srct_alias_pairs)
        en_pairs, en_raw_misses = _srct_en_alias_pairs(conn, corpus_root=corpus_root)
        en_added, en_conflicts = record_srct_en_aliases(conn, en_pairs)
        clubelo_report = sync_clubelo_aliases(conn, clubelo.distinct_clubs(conn))
        census = english_alias_census(conn)
    return {
        **stats.as_dict(),
        "controlled_fixtures_created": controlled_created,
        "srct_aliases_added": aliases,
        "srct_en_aliases_added": en_added,
        "srct_en_raw_misses": en_raw_misses,
        "srct_en_conflicts": en_conflicts,
        "clubelo": clubelo_report.as_dict(),
        "english_alias_census": census,
    }


_DEFAULT_MAPPING_SYNC = mapping_sync


def _srct_en_alias_pairs(
    conn: sqlite3.Connection, *, corpus_root: Path | None = None
) -> tuple[list[tuple[int, str]], int]:
    """
    已链场次 → (team_id, 源T英文名) 对子（identity-alias 票 01）。

    按 sid 读归档 odds_1x2d 原页重解析（零网络）；缺原页/坏档（截断 gz
    抛 EOFError·zlib.error，非 OSError 子类）/页在而英文名缺（形态漂移）
    一律计数进 misses 不抛错——该队留普查未解析清单，晨检守门兜底。
    队级幂等门=已持 srct_en 别名的队跳过——首拍回填历史面，此后每拍
    近零读。``corpus_root`` 显式参数供测试隔离（缺省=运行 settings）。
    """
    store = CorpusStore(corpus_root or get_settings().corpus_root)
    skip = srct_en_team_ids(conn)
    pairs: list[tuple[int, str]] = []
    misses = 0
    try:
        for row in mapping.linked_sid_teams(conn, skip):
            body: bytes | None = None
            for candidate_key in (row.sid, srct_shift.open_key(row.sid)):
                try:
                    body = store.read_raw(
                        srct.SRCT_PROVIDER,
                        srct.ODDS_DATASET,
                        candidate_key,
                        ext=".js",
                    )
                    break
                except FileNotFoundError:
                    continue
                except (OSError, EOFError, zlib.error):
                    break
            if body is None:
                misses += 1
                continue
            home_en, away_en = srct.parse_odds_page_names(body)
            for team_id, name in (
                (row.home_team_id, home_en),
                (row.away_team_id, away_en),
            ):
                if team_id in skip:
                    continue
                if name:
                    pairs.append((team_id, name))
                else:
                    misses += 1
    finally:
        store.close()
    return pairs, misses


def _live_mapping_rows(
    corpus_root: Path | None = None, *, allow_create: bool = False
) -> list[mapping.UniverseRow] | None:
    """
    当期班 srct_shift_matches → 映射 live 行（``corpus_root`` 缺省=默认库）。

    checkpoint 读不到返回 None（=未知，空≠无：同步侧不撤现有 live 链）；
    正常返回投影行（含空表——已知空走镜像真值撤链）。

    缺省**不建**（安全缺省）：只读调用方什么都不用传，checkpoint 库文件或
    当期班表缺席都当场返回 None，不去建——底层 ``CorpusStore._checkpoint``
    会 mkdir 并建表，只读命令不该在语料树里留下目录、库文件或 DDL（探查不带
    DDL）。只有确实要写的调用方才显式传 ``allow_create=True``：生产同步
    ``mapping_sync`` 与审计 ``--apply``。
    """
    root = corpus_root or get_settings().corpus_root
    store = CorpusStore(root)
    try:
        rows = (
            store.shift_matches() if allow_create else store.shift_matches_if_present()
        )
        if rows is None:
            logger.warning(
                "live mapping rows unavailable: checkpoint/table absent (read-only)"
            )
            return None
    except (sqlite3.Error, OSError) as exc:
        logger.warning("live mapping rows unavailable, degraded: {}", exc)
        return None
    finally:
        store.close()
    return list(mapping.live_universe_rows(rows.values()))


def identity_inventory_audit(*, apply: bool = False) -> identity_audit.InventoryReport:
    """
    存量身份复核（srct-identity-followup 批 1）：按证据逐链判定 + 出证。

    ``apply=True`` 先按当前可信别名**全量**重解析并做独立结算核验（写链面
    与版本留痕——库存旧链接同样接受独立核验），再出报告；缺省只读。
    当期班行读一次交给同步与复核（在售链的 sid 尚未进已物化全集，复核得看
    到生产同步用的同一份行才重解析得出来）。只读路径不在语料树里建库建表：
    checkpoint 库文件或当期班表缺席时当期班按未知处理（报告 ``degraded``），
    不像 ``--apply`` 那样建出来。
    报告附「影响读口」：判定为隔离候选/待核/拒绝的链上，严格消费者
    （CLV 收盘/轨二快照/冻结决策）确曾取用源T 身份的场次。
    """
    with task_conn() as conn, corpus_anchor() as duck_con:
        trusted = team_align_trusted_sets(conn)
        live_rows = _live_mapping_rows(allow_create=apply)
        applied: dict[str, object] | None = None
        if apply and duck_con is not None:
            applied = {
                "sync": mapping.sync_fixture_links(
                    conn,
                    duck_con,
                    team_aliases=trusted,
                    live_rows=live_rows,
                    scan_all=True,
                ).as_dict(),
                "evidence": mapping.verify_link_evidence(
                    conn, duck_con, official_finals=uniform.final_scores(conn)
                ),
            }
        report = identity_audit.review_links(
            conn,
            duck_con,
            trusted_aliases=trusted,
            official_finals=uniform.final_scores(conn),
            alias_rows=nonself_srct_aliases(conn),
            live_rows=live_rows,
        )
        consumed = {
            "clv_close": clv_mod.srct_close_fixture_ids(conn),
            "frozen_decision": frozen_mod.frozen_srct_fixture_ids(conn),
            "track2_snapshot": track2_srct_fixture_ids(conn),
        }
    report["applied"] = applied
    report["affected_read_ports"] = [
        identity_audit.AffectedReadPort(
            fixture_id=link["fixture_id"],
            verdict=link["verdict"],
            read_ports=sorted(
                name for name, fids in consumed.items() if link["fixture_id"] in fids
            ),
        )
        for link in report["links"]
        if link["verdict"] in ("disputed", "unverified", "candidate", "rejected")
        and any(link["fixture_id"] in fids for fids in consumed.values())
    ]
    return report


def mapping_audit() -> dict[str, object]:
    """映射审计报告（票 77）：分桶未映射/歧义率 + 歧义队列 + 起步门。"""
    with task_conn() as conn:
        return mapping.audit_mapping(conn)


def clubelo_elo_for_team(canonical_name: str, on_date: date) -> dict[str, object]:
    """
    点时 Elo 查询按中文 canonical 队名走通（票 77 验收）：别名桥 → 评级区间。

    未接通（无 clubelo 别名/区间不覆盖）各态诚实返回，不猜值。
    """
    with task_conn() as conn:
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
    settings = get_settings()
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
    settings = get_settings()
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
    settings = get_settings()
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
    settings = get_settings()
    with task_conn() as conn, polite_client() as client:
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
    resolved = settings if settings is not None else get_settings()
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
    store = CorpusStore(get_settings().corpus_root)
    try:
        with task_conn() as conn:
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
    settings = get_settings()
    resolved = db_path or str(settings.db_path)
    store = CorpusStore(settings.corpus_root)
    try:
        conn = connect(resolved, readonly=True)
        try:
            with corpus_duckdb.reader(settings, attach_sqlite=True) as duck_con:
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
    settings = get_settings()
    resolved = db_path or str(settings.db_path)
    store = CorpusStore(settings.corpus_root)
    try:
        conn = connect(resolved, readonly=True)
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
    settings = get_settings()
    with (
        task_conn() as conn,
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
    with task_conn() as conn:
        return coach_changes.coverage_report(conn)


def tm_coach_crosscheck(*, window_days: int = 45) -> dict[str, object]:
    """交叉核验（只读，票 18 验收②；srct 教练名，诚实小样本）。"""
    with task_conn() as conn:
        return coach_crosscheck.srct_coach_agreement(conn, window_days=window_days)


def six_axes_derive() -> dict[str, object]:
    """
    六轴 ②④ 两面重建（vision-build 票 09；运维步，不进调度）。

    ② 阵型族条件面要语料桥（corpus match_detail×universe），桥缺席/被写方
    锁占 → degraded 零动作（04:10 物化互斥先例）；④ 底蕴硬层纯主库输入，
    桥缺席照常重建。先 ④ 后 ②（② 持 duckdb 读锁时长最小化）。
    """
    settings = get_settings()
    with task_conn() as conn:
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
    with task_conn() as conn:
        return {
            "formations": formations.coverage_report(conn),
            "pedigree": pedigree.derive_state(conn),
        }


def pool_snapshot() -> dict[str, object]:
    """彩池同步（票 68 官方化）：体彩官方在售对阵+上期彩果 → pool 域表。"""
    settings = get_settings()
    with task_conn() as conn, httpx.Client(verify=browser_ssl_context()) as client:
        stats = zucai_official.sync_current(conn, settings, client)
    return zucai_official.stats_dict(stats)


def pool_backfill(periods: int = 20) -> dict[str, object]:
    """彩池历史彩果回填（票 68）：V2 逐期倒查官方注数/奖池/销量。"""
    settings = get_settings()
    with task_conn() as conn, httpx.Client(verify=browser_ssl_context()) as client:
        stats = zucai_official.backfill_draws(conn, settings, client, periods=periods)
    return zucai_official.stats_dict(stats)


def intel_collection() -> dict[str, object]:
    """
    情报采集（票 09）：内部推导 + 澳客伤停 + 新浪伤停。

    幂等；单一源故障不阻塞其余。
    """
    with task_conn() as conn:
        stats = collect_pool_intel(conn)
    injury: dict[str, object] = {}
    if get_settings().okooo_formation_enabled:
        try:
            with (
                task_conn() as conn,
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
            task_conn() as conn,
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


_CONTROL_CATEGORY = "m3_control"


def record_control_events(conn: sqlite3.Connection, settings: Settings) -> list[str]:
    """M3 证伪控制事件（票 13）：关闭的开关每日记一行（同 note 24h 内不重复）。"""
    events: list[str] = []
    disabled: list[str] = []
    if not settings.m3_analyst_enabled:
        disabled.append("analyst_disabled")
    if not settings.m3_fusion_enabled:
        disabled.append("fused_disabled")
    day_start = utc_now_iso()[:11] + "00:00:00+00:00"
    for note in disabled:
        if not rs.category_note_count(conn, _CONTROL_CATEGORY, note, day_start):
            # 记账须 atomic（票 02 correctness）：record_cost 裸 INSERT 无
            # commit——task_conn close 即回滚，控制事件从未落账（glm_chat
            # 记账同族坑，caliber-loop 2026-10-16 实锤先例）
            with atomic(conn):
                rs.record_cost(
                    conn, _CONTROL_CATEGORY, units=0.0, amount_cny=0.0, note=note
                )
            events.append(note)
    return events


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


# 锚拉取缝协议：与 _isolated_anchor_pull 同签名（anchor/targets 关键字）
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
    settings = get_settings()
    anchor_pull = pull or _isolated_anchor_pull
    out: dict[str, object] = {}
    with (
        task_conn() as conn,
        polite_client() as client,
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


def funnel_day() -> dict[str, object]:
    """机会漏斗日拍（票 04+06）：五级分母+轨一估值+冻结决策。"""
    # EU 行源（票 05）：漏斗判定的共识/锚读 corpus（日拍一次短连接）
    moment = datetime.now(UTC).isoformat(timespec="seconds")
    with task_conn() as conn, corpus_duckdb.reader() as duck_con:
        report = record_funnel_day(
            conn,
            reads=bind_quote_reads(
                conn, duck_con, mapping.confirmed_sid_resolver(conn, as_of=moment)
            ),
        ).as_dict()
        bdate = str(report["business_date"])
        report["frozen"] = frozen_mod.record_frozen_decisions(
            conn, business_date=bdate
        ).as_dict()
        report["liveness"] = funnel_liveness(conn)
    return report


def freshness_shadow_day(business_date: str | None = None) -> dict[str, object]:
    """
    新鲜度双口径影子日拍（票 08）：五时钟+规则/观测双结论落库。

    复用今日读模型（sid/corpus 同层解析）；观测口径窗宽=同 300s（人
    裁决最尖对照）。仅记录——读数与票 09 预注册检查点对齐（11-13 首读）。
    过去日拒绝重放（correctness F2）：无冻结 as_of 的回放会把当日读成
    kickoff_passed→REPLACE 无声销毁原始快照——回放须带冻结时点另开
    通道；未来日允许（预拍当日晚场）。
    """
    bdate = business_date or fx_store.beijing_business_date()
    today_bdate = fx_store.beijing_business_date()
    if bdate < today_bdate:
        raise ValueError(
            f"拒绝重放过去日 {bdate}：无冻结 as_of 的回放会销毁当日原始"
            + "快照（REPLACE）；当日补拍直接跑不带 --date"
        )
    with task_conn() as conn, corpus_duckdb.reader() as duck_con:
        rows = today.build_today_view(conn, bdate, duck_con=duck_con)
        first_quote = rows[0].had_quote if rows else None
        counts = quote_evidence.record_freshness_shadow(
            conn, rows, bdate, as_of=first_quote.as_of if first_quote else utc_now_iso()
        )
        return {
            "business_date": bdate,
            "counts": counts,
            "summary": quote_evidence.freshness_shadow_summary(conn, bdate),
        }


def edge_scan_day(business_date: str | None = None) -> dict[str, object]:
    """
    探索轨日扫（autoresearch 票 01/04）：wrap 收尾后跑全部在册扫描器。

    观察日=北京业务日昨日（昨日场已结算）；S4 sharp 锚走 corpus 桥，
    库缺席降级 None（drift 不可算→有分辨记零不冒充）。读写同 task_conn。
    票 19：S4 sharp 端点双端历史时点走青铜重放（srct_asof 注入缝——
    silver 最新视图回答不了夜扫查昨日决策时点，§4.1#7 接线债）。
    """
    with task_conn() as conn, corpus_anchor() as duck_con:
        store = (
            CorpusStore(get_settings().corpus_root) if duck_con is not None else None
        )
        try:
            return edge_scan.edge_scan_day(
                conn,
                business_date=business_date,
                duck_con=duck_con,
                # 身份按决策时刻判：夜扫查的是昨日决策，其后才确认的链当时不可用
                resolve_sid_asof=lambda fid, at: mapping.srct_sid_for_fixture_strict(
                    conn, fid, as_of=at
                ),
                asof_resolver=(
                    partial(srct_asof.asof_rows, store, duck_con)
                    if store is not None and duck_con is not None
                    else None
                ),
            )
        finally:
            if store is not None:
                store.close()


def edge_digest_week() -> dict[str, object]:
    """
    探索轨周报（票 04）：各扫描器窗口统计+新台账行+晋升建议。

    票 19：加锚书当季入库节奏节（duck 桥缺席=节 None，不冒充）。
    """
    with task_conn() as conn, corpus_anchor() as duck_con:
        store = CorpusStore(get_settings().corpus_root)
        try:
            report = edge_scan.build_edge_digest(
                conn,
                week_end=edge_scan.yesterday_business_date(),
                store=store,
                duck_con=duck_con,
            )
        finally:
            store.close()
    return report


# 周批提案层 LLM 预算：analyst 档（glm-5.3）首跑实测推理面先吃满 4000 撞顶
# 截断（2026-11-11 首拍 completion=4000 恰满帽、parse_note=无 JSON 数组），
# 上限提到 16000 保 JSON 完整落地；短回文模型不受影响
_WEEKLY_MAX_TOKENS = 16000
_WEEKLY_TEMPERATURE = 0.4


def weekly_agent_batch() -> dict[str, object]:
    """
    周批 agent 心跳（vision-build 票 03）：读面→提案→对抗质疑→人审交接。

    evaluation 低于 llm 层（importlinter）：本适配器把 llm.client.glm_chat
    （analyst 档、purpose=weekly、80% 熔断档不放行）适配成 ChatFn 注入
    run_weekly_batch——每次调用独立 messages=fresh-context 新会话。
    花费双账：cost_ledger（glm_chat 通用账）+ llm_proposal_costs（提案层
    逐调用账，票 04 月读消费）。
    """
    settings = get_settings()
    with task_conn() as conn:
        store = CorpusStore(settings.corpus_root)
        # 票 06 语义查重缝：真 embedder 注入（教训索引空=零嵌入降级，
        # 见 rag.LessonDeduper._index_ready）；duck 只读 ATTACH 失败=回
        # 票 03 精确面（黄口可见，不炸周拍）。active 集构造时快照
        # （correctness F1：检索只认当前 active 教训面，归档不拦新提案；
        # 教训库不可读=空集降级回精确面）
        embedder = rag.FastembedEmbedder()
        active_ids: frozenset[str]
        try:
            active_ids = rag.active_lesson_ids()
        except (lessons.LessonFormatError, OSError, RuntimeError) as exc:
            logger.warning("weekly 语义查重缝降级（教训库不可读）：{}", exc)
            active_ids = frozenset[str]()
        duck_con: duckdb.DuckDBPyConnection | None = None
        try:
            duck_con = rag.connect_rag(settings.db_path)
        except (duckdb.Error, OSError) as exc:
            # corpus_duckdb.reader 同款降级面（缺席/被锁占不炸周拍）
            logger.warning("weekly 语义查重缝降级（duck attach 失败）：{}", exc)
        deduper = (
            rag.LessonDeduper(
                embedder=embedder, duck_con=duck_con, active_ids=active_ids
            )
            if duck_con is not None
            else None
        )

        def chat(prompt: str) -> weekly_agent.ChatOutcome:
            result = glm_chat(
                conn,
                settings,
                ModelTier.ANALYST,
                [{"role": "user", "content": prompt}],
                purpose=Purpose.WEEKLY,
                max_tokens=_WEEKLY_MAX_TOKENS,
                temperature=_WEEKLY_TEMPERATURE,
            )
            return weekly_agent.ChatOutcome(
                content=result.content,
                model=result.model,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                cost_cny=result.estimated_cny,
            )

        try:
            return weekly_agent.run_weekly_batch(
                conn, store=store, chat=chat, lesson_deduper=deduper
            )
        finally:
            if duck_con is not None:
                duck_con.close()
            store.close()


def monthly_read_run() -> dict[str, object]:
    """
    月读报告生成器（vision-build 票 04）：八节只读报告 + 票 08 缝落账。

    每月 1 日 09:35 deployment（datasets 注册面 monthly-read；首读
    2026-12-01 部署注册后自然到点）。语料 duck 桥可用即进 ② 节副锚
    （欧共识）读面；缺席如实降级（覆盖率 0，不伪造）。报告落语料树
    reports/monthly/（JSON+MD），人裁定走 CLI——报告不写任何决策状态。
    """
    settings = get_settings()
    with task_conn() as conn, corpus_anchor() as duck_con:
        store = CorpusStore(settings.corpus_root)
        try:
            return monthly_read.run_monthly_read(conn, store=store, duck_con=duck_con)
        finally:
            store.close()


def shadow_retrain_beat(*, settings: Settings | None = None) -> dict[str, object]:
    """
    影子重训拍（vision-build 票 07）。

    漂移即时+月度兜底→重训→注册 shadow→同流量双写→触发落账。

    每日 10:35 deployment（datasets 注册面 shadow-retrain；daily-capture
    10:00 首拍后——champion 当日 ml 流量就位，双算有同流量可对）。重训写
    独立 challenger 模型目录（settings.shadow_models_dir），生产 ml 轨
    工件不动。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    with task_conn() as conn:
        return shadow.run_shadow_retrain_beat(
            conn, challenger_models_dir=resolved.shadow_models_dir
        )


# 这一拍的落库等写锁上限：大拍（daily-capture 等）持写锁可达数十秒，sqlite 缺省 5 秒不够
_SENTINEL_BUSY_TIMEOUT_MS = 90_000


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
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    moment = now or datetime.now(UTC)
    with ExitStack() as stack:
        conn = stack.enter_context(connect(resolved.db_path, writable_peers=True))
        # 只放宽这一拍的连接：别的写者照缺省快速失败，不跟着一起等。
        # 前提：这一拍每段写都从事务外起步（或 BEGIN IMMEDIATE）——WAL 下
        # 「先读后写」的事务升写遇他方持写锁立即 locked、不等 busy_timeout；
        # 日后给这一拍包上读写事务，这条 PRAGMA 就失效
        conn.execute(f"PRAGMA busy_timeout = {_SENTINEL_BUSY_TIMEOUT_MS}")
        migrate(conn)
        run_client = (
            client if client is not None else stack.enter_context(polite_client())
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


def _resolve_week_args(
    iso_year: int | None, iso_week: int | None, now: datetime | None
) -> tuple[int, int]:
    """
    周读任务共用的 ISO 周实参解析（anchor-sentinel/h8-drift 同规则）。

    成对校验 + 缺省=最近完整周 + 未来周拒收（未来周行会钉死晨检面）。
    """
    if (iso_year is None) != (iso_week is None):
        msg = "--iso-year 与 --iso-week 须成对给出（缺省=最近完整周）"
        raise ValueError(msg)
    latest_year, latest_week = anchor_sentinel.latest_complete_iso_week(now)
    if iso_year is None or iso_week is None:
        return latest_year, latest_week
    if (iso_year, iso_week) > (latest_year, latest_week):
        msg = (
            f"拒绝未来 ISO 周 {iso_year}-W{iso_week:02d}"
            f"（最近完整周={latest_year}-W{latest_week:02d}；未来周行会钉死晨检面）"
        )
        raise ValueError(msg)
    return iso_year, iso_week


def anchor_sentinel_weekly(
    *,
    iso_year: int | None = None,
    iso_week: int | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    srct_reader: anchor_sentinel.SrctReader | None = None,
) -> dict[str, object]:
    """
    断点哨兵对账面（票 34 设计稿 §四）：周一 08:50 三轴计算+留痕+周报 md。

    缺省=最近完整 ISO 周（晚于它的周拒收——未来周行会钉死晨检面，
    独立复核 F3）；srct 腿只读消费 srct_pinnacle_closing_triplet（与
    生产 CLV 锚同一函数=同一语义，生产第一锚零改动）。语料桥缺席/视图
    缺（金丝雀读）=deferred 不落行（防"全覆盖塌缩"假 alert 留痕；晨检
    8 天无新周行条款兜底可见）。iso_year/iso_week/settings/now/srct_reader
    注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    iso_year, iso_week = _resolve_week_args(iso_year, iso_week, now)
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        # 桥连接活到 compute 结束（独立复核 F1：srct 腿闭包在 compute 期逐场
        # 查询，提前 close=逐场降级 None=整周假 1b alert）
        duck_con = None
        srct_line_reader: anchor_sentinel.SrctLineReader | None = None
        try:
            if srct_reader is None:
                try:
                    duck_con = corpus_duckdb.connect_lockfree(
                        resolved, attach_sqlite=False
                    )
                    quote_evidence.assert_odds_change_event_view(duck_con)
                except (duckdb.Error, OSError) as exc:
                    note = f"corpus_anchor_unavailable: {exc}"
                    logger.warning("anchor-sentinel-weekly {}", note)
                    return {
                        "deferred": note,
                        "iso_year": iso_year,
                        "iso_week": iso_week,
                    }
                srct_reader = anchor_sentinel.make_srct_reader(conn, duck_con)
                srct_line_reader = anchor_sentinel.make_srct_line_reader(conn, duck_con)
            report = anchor_sentinel.compute_week(
                conn,
                iso_year,
                iso_week,
                srct_reader=srct_reader,
                srct_line_reader=srct_line_reader,
                now=now,
                raw_root=resolved.observations_dir,
            )
        finally:
            if duck_con is not None:
                duck_con.close()
        store = CorpusStore(resolved.corpus_root)
        try:
            path = anchor_sentinel.write_week_report(store, report)
        finally:
            store.close()
    finally:
        conn.close()
    return {**report, "md_path": str(path)}


def h8_drift_weekly(
    *,
    iso_year: int | None = None,
    iso_week: int | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    close_rows: h8_drift.CloseRows | None = None,
    jc_face: h8_drift.JcFace | None = None,
) -> dict[str, object]:
    """
    H8 漂移监测周读（edge-frontier-20261113 票 01，prereg-h8 含修订 1）。

    周一 09:10（anchor-sentinel 08:50 后）三读数位移计算+留痕。缺省=
    最近完整 ISO 周（晚于它的周拒收——未来周行会钉死晨检面）；R2 收盘面
    经 corpus duckdb 只读桥（gold_reader 单一读数口）；桥缺席/视图缺
    （金丝雀读 close1x2_cons 列）=deferred 不落行——系统故障不冒充
    「供给不足-黄」（anchor-sentinel F2 先例）。R1/R3=bronze JC 十年
    自包含面（修订 1：SP 末笔×官方比分同源行，窗与基线同口径）；bronze
    缺席/损坏=R1/R3 黄（基线源不可读）而 R2 照算。iso_year/iso_week/
    settings/now/close_rows/jc_face 注入口只服务测试接缝。红态=漂移事件
    触发 prereg-h8 §4 重扫协议（人裁执行，本任务无自动重扫接线）。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    iso_year, iso_week = _resolve_week_args(iso_year, iso_week, now)
    if jc_face is None:
        bronze = resolved.corpus_root.joinpath(*h8_drift.BRONZE_JC_REL)

        def _bronze_face() -> tuple[
            list[Any], list[tuple[float, float, float]], list[Any], dict[str, int]
        ]:
            window_from, _window_end = h8_drift.week_window(iso_year, iso_week)
            payloads = h8_drift.load_bronze_jc_payloads(str(bronze))
            return h8_drift.jc_face_from_payloads(
                payloads.values(), window_from=window_from, window_end=_window_end
            )

        def _jc_face() -> tuple[
            list[Any], list[tuple[float, float, float]], list[Any], dict[str, int]
        ]:
            try:
                return _bronze_face()
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, KeyError) as exc:
                logger.warning("h8-drift-weekly bronze JC 面不可读: {}", exc)
                return [], [], [], {"n_win": 0, "n_base": 0, "bronze_error": 1}

        jc_face = _jc_face
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        # 桥连接活到 compute 结束（anchor-sentinel F1 先例：提前 close=
        # 读面塌缩）；close_rows 注入时免桥（测试接缝）
        duck_con = None
        try:
            if close_rows is None:
                try:
                    duck_con = corpus_duckdb.connect_lockfree(
                        resolved, attach_sqlite=False
                    )
                    gold_reader.assert_close_cons_face(duck_con)
                except (duckdb.Error, OSError) as exc:
                    note = f"corpus_close_face_unavailable: {exc}"
                    logger.warning("h8-drift-weekly {}", note)
                    return {
                        "deferred": note,
                        "iso_year": iso_year,
                        "iso_week": iso_week,
                    }
                bridge = duck_con

                def _bridge_rows() -> list[dict[str, Any]]:
                    return gold_reader.fetch_market_face_rows(bridge)

                close_rows = _bridge_rows
            report = h8_drift.compute_h8_week(
                conn, iso_year, iso_week, close_rows=close_rows, jc_face=jc_face
            )
        finally:
            if duck_con is not None:
                duck_con.close()
    finally:
        conn.close()
    return report


def lottery_ann_weekly(
    *,
    iso_year: int | None = None,
    iso_week: int | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    client: httpx.Client | None = None,
    payloads: list[dict[str, Any]] | None = None,
) -> dict[str, object]:
    """
    U11 监测周拍（edge-deep 票 13，E-49）：信号②③读数 + 公告爬拍一拍。

    周二 09:30（避开周一 09 点晨检拥挤带）。三件套：① jc-overround 分
    玩法 overround 周读（bronze 十年面派生，缺省=最近完整 ISO 周；bronze
    缺席/损坏=insufficient+成因注记不冒充供给黄）；② league-mix 联赛构成
    周读（JC∩CorpusScope 13 周窗 vs corpus 基期，fixtures 只读）；③
    lottery.gov.cn 两列表页字节快照+新条目 diff（薄面：不进详情页）。
    读数落 edge_observations（observations-only 红线——永不写 findings）；
    爬拍产物落语料树 raw+checkpoint（不进主库业务表）。
    iso_year/iso_week/settings/now/client/payloads 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    iso_year, iso_week = _resolve_week_args(iso_year, iso_week, now)
    if payloads is None:
        bronze = resolved.corpus_root.joinpath(*h8_drift.BRONZE_JC_REL)
        try:
            payloads = list(h8_drift.load_bronze_jc_payloads(str(bronze)).values())
            bronze_error = False
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, KeyError) as exc:
            logger.warning("lottery-ann-weekly bronze JC 面不可读: {}", exc)
            payloads = []
            bronze_error = True
    else:
        bronze_error = False
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        overround = jc_overround.compute_overround_week(
            payloads, iso_year, iso_week, bronze_error=bronze_error
        )
        jc_overround.land_week(conn, overround)
        mix = league_mix.compute_league_mix_week(conn, iso_year, iso_week)
        league_mix.land_week(conn, mix)
    finally:
        conn.close()
    store = CorpusStore(resolved.corpus_root)
    try:
        if client is None:
            with httpx.Client(
                verify=browser_ssl_context(),
                timeout=lottery_gov.REQUEST_TIMEOUT_SECONDS,
                follow_redirects=True,
            ) as own:
                crawl = lottery_gov.run_lottery_gov_beat(store, own, now=now)
        else:
            crawl = lottery_gov.run_lottery_gov_beat(store, client, now=now)
    finally:
        store.close()
    return {
        "face": "lottery-ann-weekly",
        "iso_year": iso_year,
        "iso_week": iso_week,
        "window_key": f"{iso_year}-W{iso_week:02d}",
        "overround": {"status": overround["status"], "note": overround.get("note")},
        "league_mix": {"status": mix["status"], "note": mix.get("note")},
        "crawl": lottery_gov.stats_dict(crawl),
    }


def quarterly_light_sweep(
    *, settings: Settings | None = None, now: datetime | None = None
) -> dict[str, object]:
    """
    U11 信号④轻扫执行载体（edge-deep 票 13，E-49）。

    季度定拍跑一次四信号读数并落 ``rescan_signal_events``：1/4/7/10 月
    1 日 09:30（月读 09:35 前）。E-36 四信号脱离纸面的落点：
    contraction.record_rescan_signals 记 signal①②③④ 到 v55 表（UNIQUE
    (signal, period) 吸收同季重跑；period=北京墙钟 "{YYYY}Q{q}"）。信号
    触发只告警不自动恢复（人裁执行重扫——红线：监测不作搜索手段）。
    settings/now 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    resolved_now = now or datetime.now(UTC)
    beijing = resolved_now.astimezone(fx_store.CST)
    period = f"{beijing.year}Q{(beijing.month - 1) // 3 + 1}"
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        faces = contraction.record_rescan_signals(conn, period=period, now=resolved_now)
    finally:
        conn.close()
    return {
        "face": "quarterly-sweep",
        "period": period,
        "signals": [
            {"name": face.name, "status": face.status, "detail": face.detail}
            for face in faces
        ],
    }


def frozen_reconcile() -> dict[str, object]:
    """冻结决策执行对账（票 06）：结算面+源T 收盘锚+锁后漂移。"""
    with task_conn() as conn, corpus_anchor() as anchor:
        if anchor is None:
            return {
                "considered": 0,
                "settled": 0,
                "closed": 0,
                "close_backfilled": 0,
                "still_pending": 0,
                "funnel_close_healed": 0,
                "paper_profit_flat": 0.0,
                "missing_close_total": frozen_mod.missing_close_total(conn),
                "note": "corpus anchor 不可用，本拍跳过",
            }
        provider = _srct_close_provider(anchor, conn)
        stats = frozen_mod.reconcile_frozen_decisions(conn, provider)
    logger.info("frozen reconcile: {}", stats)
    return stats


def _srct_close_provider(
    duck_con: duckdb.DuckDBPyConnection, conn: sqlite3.Connection
) -> frozen_mod.CloseProvider:
    """
    收盘概率提供方（clv.srct_closing_prob 同口径；注入缝供测试）。

    身份边界（批 1）：只认已确认链——纸面决策的源T 锚不得走桥内单侧
    兜底；候选/拒绝/歧义场返回 None（缺收盘如实留待）。
    """

    def provide(
        home: str, away: str, kickoff_utc: str, selection: str
    ) -> tuple[float, str, str] | None:
        return clv_mod.srct_closing_prob(
            duck_con,
            home,
            away,
            kickoff_utc,
            selection,
            sid=mapping.confirmed_sid_for_fixture_key(conn, home, away, kickoff_utc),
        )

    return provide


def m3_evaluation() -> dict[str, object]:
    """
    M3 评测协议（票 13）：三列报告 + 赛后复核入队 + 控制事件。

    票 05：市场基准 corpus 行源，与验证 API 同口径——定时面不接会让
    corpus-only 场次在 API 进评分集合、在本拍落 no_market_baseline。
    """
    with task_conn() as conn, corpus_duckdb.reader() as duck_con:
        report = m3_protocol_report(
            conn,
            duck_con=duck_con,
            asof_batch=(
                # 请求域 resolver：内部多次样本构建共享青铜扫 memo
                srct_asof.batch_asof_resolver(
                    CorpusStore(get_settings().corpus_root), duck_con
                )
                if duck_con is not None
                else None
            ),
        )
        review = enqueue_post_settle(conn)
        record_control_events(conn, get_settings())
    return {
        "tier_a": report.tier_a.verdict,
        "tier_b": report.tier_b.verdict,
        "paired": report.paired_fused_vs_ml.pairs,
        "post_settle_enqueued": review.enqueued,
    }


_IDENTITY_RECONCILE_CRON = "15 8,13 * * *"


def _next_run(cron: str) -> str | None:
    """该定拍的下一个可运行时点（让位/失败时随发布账留痕）。"""
    return identity_ledger.next_cron_after(cron, datetime.now(UTC))


def identity_reconcile_run(
    *, settings: Settings | None = None, lock_held: bool = False
) -> dict[str, object]:
    """
    批 4 在售发现接线（spec story 6）：day_catalog 重建 + 目录身份面物化。

    未预期的异常同样先落 ``failed`` 账（HHAD Gold 记让位：本拍没拿新桥重算）
    再原样上抛——失败不得记成「没跑」。
    """
    resolved = settings if settings is not None else get_settings()
    try:
        return _identity_reconcile_run(resolved, lock_held=lock_held)
    except Exception as exc:
        note = f"{type(exc).__name__}: {exc}"[:200]
        for dataset, status, prefix in (
            (publications.IDENTITY_DATASET, publications.STATUS_FAILED, ""),
            (
                publications.HHAD_GOLD_DATASET,
                publications.STATUS_DEFERRED,
                "identity reconcile failed: ",
            ),
        ):
            _record_publication(
                resolved,
                dataset,
                status=status,
                note=f"{prefix}{note}"[:200],
                inputs={"next_run_at": _next_run(_IDENTITY_RECONCILE_CRON)},
            )
        raise


def _identity_reconcile_run(
    resolved: Settings, *, lock_held: bool = False
) -> dict[str, object]:
    """
    批 4 在售发现接线（spec story 6）：day_catalog 重建 + 目录身份面物化。

    新销售比赛当日进待核队列（在售未完赛 league_day_empty → 完赛日页
    到达自然收编；materialize 指纹 noop=零写入）。随车运行侧结算核对
    （``mapping.verify_link_evidence``）与 HHAD Gold 重建（续修批 2d：紧随
    同批身份面——保证用的是**这一版**桥）。silver 构建互斥与 remat/gold
    共用 ``silver_build_lock``，被占=deferred 让位。

    发布账（续修批 3）：建成/让位/身份面降级都各落一行——日报按
    「当日有没有发布账行」判关键定拍是否漏跑，不再读会被下一拍覆盖的
    最新状态戳（那会把每天都误报成漏跑）。身份面本拍没建成时 HHAD Gold
    不拿旧桥重算（否则发布账会显示「用了这一版」）。
    """
    store = CorpusStore(resolved.corpus_root)
    try:
        try:
            with _maybe_silver_lock(store, lock_held=lock_held):
                catalog_report = srct_silver.build_day_catalog(store)
                # correctness F5（gold 同款护栏）：API 只读连接短暂持锁会让
                # 写开库 IOException——短重试后仍占则记账跳过（面物化照跑，
                # 读旧视图=指纹锚旧输入，下一轮收敛），不丢整个定拍槽
                duckdb_note = "view_refresh_skipped:duck-lock"
                for attempt in range(3):
                    try:
                        duckdb_note = str(corpus_duckdb.build_corpus_duckdb(store))
                        break
                    except duckdb.Error as exc:
                        logger.warning(
                            "identity-reconcile 视图刷新锁占（第 {} 次）：{}",
                            attempt + 1,
                            exc,
                        )
                        time.sleep(10)
        except srct_remat.RematLockBusy as exc:
            note = f"deferred_silver_build_lock_busy: {exc}"
            logger.warning("identity-reconcile {}", note)
            _record_publication(
                resolved,
                publications.IDENTITY_DATASET,
                status=publications.STATUS_DEFERRED,
                note=note,
                inputs={"next_run_at": _next_run(_IDENTITY_RECONCILE_CRON)},
            )
            return {"mode": "deferred", "detail": str(exc), "at": utc_now_iso()}
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
        rconn = connect_research(resolved.research_db_path)
        run_conn = connect(resolved.db_path, writable_peers=True)
        migrate(run_conn)  # 发布账表（v74）在位才落账
        try:
            official_finals = uniform.final_scores(run_conn)
            build_report, reads, new = _materialize_catalog(
                rconn, store, duck_con, official_finals
            )
            evidence = mapping.verify_link_evidence(
                run_conn, duck_con, official_finals=official_finals
            )
            consistency = mapping.jc_identity_consistency(
                run_conn, jc_srct_identity.catalog_face_sids(rconn)
            )
            bridge_state = jc_srct_identity.catalog_state(rconn)
            degraded = str(build_report.get("degraded") or "")
            publications.record_publication(
                run_conn,
                publications.IDENTITY_DATASET,
                status=publications.STATUS_FAILED
                if degraded
                else publications.STATUS_BUILT,
                note=degraded or str(build_report.get("mode") or ""),
                inputs={
                    **bridge_state,
                    **publications.io_counts(reads, new),
                    "next_run_at": _next_run(_IDENTITY_RECONCILE_CRON),
                    **(
                        {"day_catalog_degraded": catalog_report.degraded}
                        if catalog_report.degraded
                        else {}
                    ),
                },
                backlog={
                    "linked": build_report.get("linked"),
                    "miss": build_report.get("miss"),
                },
            )
            if degraded:
                hhad_report: dict[str, object] = {
                    "status": publications.STATUS_DEFERRED,
                    "note": f"catalog degraded: {degraded}",
                }
                hhad_report = _record_hhad_publication(
                    run_conn, bridge_state, hhad_report
                )
            else:
                # 读 Silver 版本 → 构建 → 记账同在构建锁内：与五玩法 Silver 重建
                # 互斥，账上记的 Silver 版本就是这次构建读到的那版（复审
                # Standards P2：锁外记账会把构建后才换上的版本记成输入）
                try:
                    with _maybe_silver_lock(store, lock_held=lock_held):
                        hhad_report = _rebuild_hhad_gold(store, duck_con, resolved)
                        hhad_report = _record_hhad_publication(
                            run_conn, bridge_state, hhad_report
                        )
                except srct_remat.RematLockBusy as exc:
                    note = f"deferred_silver_build_lock_busy: {exc}"
                    logger.warning("identity-reconcile HHAD Gold {}", note)
                    hhad_report = _record_hhad_publication(
                        run_conn,
                        bridge_state,
                        {"status": publications.STATUS_DEFERRED, "note": note},
                    )
        finally:
            duck_con.close()
            rconn.close()
            run_conn.close()
        return {
            "mode": "build",
            "day_catalog": {
                "rows": catalog_report.rows,
                "day_pages": catalog_report.day_pages,
                "degraded": catalog_report.degraded,
            },
            "duckdb_views": duckdb_note,
            "hhad_gold": hhad_report,
            "catalog": {
                "mode": build_report.get("mode"),
                "linked": build_report.get("linked"),
                "miss": build_report.get("miss"),
                "adjudicated_rows": build_report.get("adjudicated_rows"),
            },
            "link_evidence": evidence,
            "run_face_consistency": {
                "shared": consistency["shared"],
                "conflicts": consistency["conflicts"],
            },
            "at": utc_now_iso(),
        }
    finally:
        store.close()


def _materialize_catalog(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: duckdb.DuckDBPyConnection,
    official_finals: Mapping[int, tuple[int, int]],
) -> tuple[dict[str, Any], int | None, int | None]:
    """
    物化目录身份面，并给出这一拍的读/新增计数 ``(报告, reads, new)``。

    ``reads``=本拍从 Bronze 读到的官方 ID 数：物化报告 ``jc_rows.bronze_matches``
    （latest-per-matchId 去重后的场数）。``noop`` 报告复读的是上次构建的 stats：
    能 noop 是因为输入指纹相等——Bronze 锚（size:mtime）相同即同一份字节，本拍
    读到的官方 ID 数与上次构建相同，所以取它；不另读一遍 Bronze 取数（那会混进
    指纹判定之后才追加的行）。``new``：``noop``=零写入即 0；``build``=相对本拍
    之前的面（构建整面重写，须在物化之前读），新增或 ``(sid, 状态, strict, 比分
    核对, 确认时刻)`` 变了的行数。降级或报告里读不出=未知。
    """
    prior_face = jc_srct_identity.catalog_rows(rconn)
    build_report = jc_srct_identity.materialize_jc_srct_catalog(
        rconn, store, duck_con, uniform_finals=official_finals
    )
    mode = build_report.get("mode")
    if mode not in ("noop", "build"):
        return build_report, None, None
    rows = build_report.get("jc_rows")
    reads = (
        publications.io_count(cast("Mapping[str, object]", rows).get("bronze_matches"))
        if isinstance(rows, Mapping)
        else None
    )
    if mode == "noop":
        return build_report, reads, 0
    face = jc_srct_identity.catalog_rows(rconn)
    changed = sum(
        1
        for key in prior_face.keys() | face.keys()
        if prior_face.get(key) != face.get(key)
    )
    return build_report, reads, changed


def _record_hhad_publication(
    run_conn: sqlite3.Connection,
    bridge_state: dict[str, Any],
    hhad_report: dict[str, object],
) -> dict[str, object]:
    """
    HHAD Gold 发布账（身份定拍内、身份面账之后）。

    输入版本只取自 ``hhad_report``（构建前读到的 Silver 版本随报告带来），不在
    记账时另读盘上的 ``_meta``。记账自身出任何异常都只落在 HHAD 名下：身份面
    本拍已发布留账，不得让外层把刚发布的身份面记成 failed。返回最终生效的
    HHAD 报告。
    """
    try:
        publications.record_publication(
            run_conn,
            publications.HHAD_GOLD_DATASET,
            status=str(hhad_report["status"]),
            note=str(hhad_report["note"] or ""),
            inputs={
                **{k: v for k, v in hhad_report.items() if k not in ("status", "note")},
                "bridge_built_at": bridge_state.get("built_at"),
            },
        )
        return hhad_report
    except Exception as exc:
        note = f"{type(exc).__name__}: {exc}"[:200]
        logger.warning("identity-reconcile HHAD Gold 发布账失败: {}", note)
        try:
            publications.record_publication(
                run_conn,
                publications.HHAD_GOLD_DATASET,
                status=publications.STATUS_FAILED,
                note=note,
                inputs={"next_run_at": _next_run(_IDENTITY_RECONCILE_CRON)},
            )
        except Exception:
            logger.exception("HHAD Gold 失败账落账失败（身份面账不受影响）")
        return {"status": publications.STATUS_FAILED, "note": note}


def _rebuild_hhad_gold(
    store: CorpusStore, duck_con: duckdb.DuckDBPyConnection, resolved: Settings
) -> dict[str, object]:
    """
    HHAD Gold 重建（只读 Silver/桥/开球，写 gold parquet）；失败留账不炸定拍。

    构建与随后的报告整理一并包住：这一段的任何异常都只算 HHAD 失败——身份面
    在它之前已经发布留账，不能被外层改记成 failed。

    输入版本钉在构建**之前**：五玩法 Silver 的 ``_meta`` 先读一次并随报告带走
    （``jc_silver_built_at``），发布账据此记这次构建读到的那版。带降级标记的
    Silver（开球覆写降级时显式越过护栏建的，``kickoff_overrides_degraded``）、
    或读不到构建戳（``_meta`` 缺席，没有可核的输入版本）都不拿它重算——让位，
    盘上一份好 Gold 保持可读。
    """
    silver_meta: dict[str, Any] = {}
    try:
        silver_meta = publications.dataset_meta(
            store, "jc", publications.JC_SILVER_DATASET
        )
        degraded = str(silver_meta.get("kickoff_overrides_degraded") or "")
        if degraded:
            logger.warning("jc-hhad-gold 让位：五玩法 Silver 自称降级：{}", degraded)
            return {
                "status": publications.STATUS_DEFERRED,
                "note": f"jc silver degraded: {degraded}"[:200],
                "jc_silver_built_at": silver_meta.get("built_at"),
            }
        if not silver_meta.get("built_at"):
            # 读不到构建戳=没有可核的输入版本（半成品/从未建成）：不拿它发布
            logger.warning("jc-hhad-gold 让位：五玩法 Silver 无构建戳（_meta 缺席）")
            return {
                "status": publications.STATUS_DEFERRED,
                "note": "jc silver meta missing: no built_at",
                "jc_silver_built_at": None,
            }
        report = jc_hhad_gold.build_jc_hhad_gold(
            store, duck_con, resolved.research_db_path
        )
        audit = cast("dict[str, object]", report.get("audit") or {})
        return {
            "status": publications.STATUS_BUILT,
            "note": "",
            "built_at": report.get("built_at"),
            "rows": report.get("rows"),
            "bridge_face": report.get("bridge_face"),
            "face_digest": report.get("face_digest"),
            "orientation_flips": audit.get("orientation_flips"),
            "jc_silver_built_at": silver_meta.get("built_at"),
            # Gold 还读比赛全集的开球与体彩原件的单关旗（face_digest 不覆盖这两路）
            "fixture_universe_built_at": publications.dataset_meta(
                store, srct.SRCT_PROVIDER, _SRCT_UNIVERSE_SILVER
            ).get("built_at"),
            "jc_bronze_anchor": store.bronze_anchor(
                jc_srct_identity.JC_PROVIDER, jc_srct_identity.JC_SP_DATASET
            ),
            # 实际读入清单摘要（三路 Silver 逐文件、Bronze 前缀、身份面行集）
            "read_manifest": report.get("read_manifest"),
        }
    except read_manifest.InputDrift as exc:
        # 构建期间上游更新：读前清单与读后复核对不上——让位不发布
        logger.warning("jc-hhad-gold 让位：构建期间输入更新：{}", exc)
        return {
            "status": publications.STATUS_DEFERRED,
            "note": str(exc)[:200],
            "jc_silver_built_at": silver_meta.get("built_at"),
        }
    except Exception as exc:
        logger.warning("jc-hhad-gold 重建失败: {}", exc)
        return {
            "status": publications.STATUS_FAILED,
            "note": f"{type(exc).__name__}: {exc}"[:200],
        }


#: 正常待同步的下一可运行时点（五玩法 Silver 周定拍）
_JC_SILVER_CRON = "40 3 * * 2"


def jc_silver_next_run_at() -> str | None:
    """竞彩 Silver 周定拍的下一可运行时点（已采待同步清单的「下一次可跑时间」）。"""
    return _next_run(_JC_SILVER_CRON)


#: 有发布账的关键定拍 → 发布账数据集键（名字须在 identity_ledger.REQUIRED_RUNS 里）
_PUBLICATION_RUNS: tuple[tuple[str, str], ...] = (
    ("srct-remat", publications.SRCT_REMAT_DATASET),
    ("identity-reconcile", publications.IDENTITY_DATASET),
    ("gold-rebuild", publications.GOLD_DATASET),
    ("jc-silver-rebuild", publications.JC_SILVER_DATASET),
)
#: 生命周期携带窗（天）：首见在此窗内、尚未走完四步的新售场逐日续记——
#: 提前开售的场要到开球后才完场，不能只看首见当天的账
_LIFECYCLE_CARRY_DAYS = 14
_LEDGER_ERRORS = (sqlite3.Error, duckdb.Error, OSError, ValueError, KeyError)


def _unavailable(reason: str) -> Never:
    """某步输入缺席：抛 OSError 由 step 记为缺证据（门计 1，不计通过）。"""
    raise OSError(reason)


def _runs_of_day(
    store: CorpusStore,
    conn: sqlite3.Connection,
    day: str,
    start: str,
    end: str,
) -> dict[str, Any]:
    """
    关键定拍的计划与实际证据：只认 append-only 的发布账/摘要行（漏跑具名）。

    有发布账的定拍把逐次尝试随账——只有让位/失败的那一拍不算跑过；夜班摘要
    与赛果同步没有发布账，仍只看窗内有没有证据。每次尝试带上发布账里的读/新增
    计数（约定前的旧行没有=未知），日账逐拍列出。
    """
    night = next(
        (
            row
            for row in store.night_summaries(limit=8)
            if str(row.get("night_date")) == day
        ),
        None,
    )
    attempts: dict[str, list[identity_ledger.AttemptRow]] = {
        name: [
            (row["ran_at"], row["status"], row["reads"], row["new"])
            for row in publications.attempt_details_in_window(conn, dataset, start, end)
        ]
        for name, dataset in _PUBLICATION_RUNS
    }
    evidence: dict[str, str | None] = {
        "srct-night": str(night.get("started_at")) if night else None,
        "draw-results-sync": start
        if uniform.sync_runs_between(conn, start, end)
        else None,
        # 窗内最近一次尝试的时刻（让位/失败同样是证据；算不算跑过看 attempts）
        **{
            name: history[-1][0] if history else None
            for name, history in attempts.items()
        },
    }
    return identity_ledger.runs_of_day(
        evidence=evidence,
        day=day,
        start=start,
        end=end,
        attempts=attempts,
    )


def _lifecycle_rows(
    conn: sqlite3.Connection, store: CorpusStore, end: str
) -> list[dict[str, Any]]:
    """
    新售场的真实生命周期（按**首次发现**归属）：发现→锚前确认→同锚合格数据→正式完场。

    覆盖首见在 ``[end − 携带窗, end)`` 的全部当期建档场（含往日首见、尚未
    走完的）；``complete``=四步齐备 ∧ 首见与身份确认都不晚于停售锚。

    四步的时刻都须早于封账窗结束 ``end``（quant-data-repair 票 06）：封账后才
    发生的事实不属于这一天，重跑旧日报读不到未来。
    """
    shift = store.jc_shift_matches()
    by_jc = fx_store.jingcai_fixture_ids_by_match_id(conn)
    floor = (
        datetime.fromisoformat(end) - timedelta(days=_LIFECYCLE_CARRY_DAYS)
    ).isoformat()
    rows: list[dict[str, Any]] = []
    for jc_id, shift_row in sorted(shift.items()):
        found = shift_row.get("first_seen_at")
        if not isinstance(found, str) or not floor <= found < end:
            continue
        fixture_id = by_jc.get(jc_id)
        if fixture_id is None:
            continue  # 当期已撤/未入运行面库
        fixture = fx_store.get_fixture(conn, fixture_id)
        if fixture is None:
            continue
        kickoff_ms = int(
            datetime.fromisoformat(str(fixture["kickoff_utc"])).timestamp() * 1000
        )
        stop = datetime.fromtimestamp(
            sale_stop_ms(kickoff_ms) / 1000, tz=UTC
        ).isoformat(timespec="seconds")
        identity = mapping.srct_identity(conn, fixture_id)
        # 「双方身份锚前确认」按停售锚时点判（版本留痕复原当时的身份）：锚后的
        # 撤销/重链不改写当时事实，锚后才确认的也不冒充；当前仍是同一场且已确认
        at_stop = mapping.srct_identity(conn, fixture_id, as_of=stop)
        confirmed_before_stop = (
            at_stop.state == mapping.STATE_CONFIRMED
            and at_stop.sid == identity.sid
            and identity.state == mapping.STATE_CONFIRMED
        )
        result = rs.get_draw_result(conn, fixture_id)
        # 四步各验时间窗：封账之后才发生的事实不属于这一天（重跑旧日报不得读
        # 未来——复审：11-28 入库的赛果曾让 11-25 的账显示走完）。完场时刻取
        # 本机首见（更正会改写 created_at）
        # 本机首见列 v75 才有：库还没迁到时按没有这一列读（缺证据不计通过，不炸整份账）
        finalized = (
            str(
                (
                    result["first_seen_at"]
                    if "first_seen_at" in result.keys()  # noqa: SIM118 — sqlite3.Row 的 in 判值不判键
                    else None
                )
                or result["created_at"]
            )
            if result
            else None
        )
        clip = partial(identity_ledger.clip_to_window, end=end)
        steps = {
            "found_at": found,
            "identity_confirmed_at": (
                clip(at_stop.confirmed_at) if confirmed_before_stop else None
            ),
            "pre_anchor_quote_at": clip(
                fx_store.first_full_had_quote_at(conn, fixture_id, stop)
            ),
            "finalized_at": clip(finalized),
        }
        rows.append(
            {
                "fixture_id": fixture_id,
                "jc_match_id": jc_id,
                "sid": identity.sid,
                "identity_state": identity.state,
                "sale_stop": stop,
                # 封账后才入库的赛果：那一天还不可知，来源同样不透出
                "result_source": (
                    str(result["source"]) if result and steps["finalized_at"] else None
                ),
                "steps": steps,
                # 四步齐备 ∧ 首见早于锚（新售）∧ 双方身份锚前已确认
                "complete": bool(all(steps.values()) and found <= stop),
            }
        )
    return rows


def _untrusted_consumer_links(
    conn: sqlite3.Connection, start: str, end: str
) -> list[tuple[int, str]]:
    """
    封账窗口内严格消费者**写入当时**身份并非已确认的场次（实际消费结果口径）。

    逐条按写入时刻复原当时的身份（版本留痕）——同一场的每条记录各算各的，
    不按场取最早一条（后写的记录可能落在链已不可信之后）。只计窗口内写入的记录：
    「曾取用过、而链现已非确认」是存量口径——一笔不会归零的历史账，会让
    日门永远红；存量出证走 ``identity-audit`` 的影响读口。
    """
    consumed = sorted(
        {
            (fid, at)
            for fid, at in (
                *clv_mod.srct_close_consumptions(conn, start, end),
                *frozen_mod.frozen_srct_consumptions(conn, start, end),
                *track2_srct_consumptions(conn, start, end),
            )
        }
    )
    untrusted: dict[int, str] = {}
    for fid, at in consumed:
        if fid in untrusted:
            continue
        state = mapping.srct_identity(conn, fid, as_of=at).state
        if state != mapping.STATE_CONFIRMED:
            untrusted[fid] = state
    return sorted(untrusted.items())


def identity_observe_run(
    *, settings: Settings | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """
    观测面（批 5 结案门，续修批 3 封账口径）：按北京时间**已结束的自然日**封账。

    证据件=``reports/batch5-observe/{封账日}.json``（08:50 出昨天的账）。
    五道日门：新 ID 处置差额（**按集合核对**：Bronze 全集 − 面行 − 合法
    空行，逐个具名，不用总数相减）/ 严格消费者读取非确认链 / Odds API
    **HTTP 请求尝试数**（credit 预留行，失败请求同样计入）/ 未处置 miss /
    关键定拍漏跑。缺字段、证据读取失败都不计通过（``complete`` 为假）。
    另存发布版本与供应链水位、当日新 ID 与晚到、待同步 ID（首见时间/
    原因/下一重试）、逐场生命周期证据，以及七日结案窗读数。只读不修。
    """
    resolved = settings if settings is not None else get_settings()
    resolved_now = now or datetime.now(UTC)
    day = identity_ledger.previous_day(resolved_now)
    start, end = identity_ledger.day_bounds_utc(day)
    store = CorpusStore(resolved.corpus_root)
    conn = connect(resolved.db_path, readonly=True)
    rconn = connect(resolved.research_db_path, readonly=True)
    errors: list[str] = []
    facts: identity_ledger.LedgerFacts = {}
    raw_facts = cast("dict[str, Any]", facts)  # 逐步写入（键=LedgerFacts 契约）

    def step(name: str, fn: Callable[[], Any]) -> None:
        try:
            raw_facts[name] = fn()
        except _LEDGER_ERRORS as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}"[:200])

    try:
        with corpus_duckdb.reader(resolved) as duck_con:  # 同一套路径，不落默认库
            step(
                "bronze",
                lambda: cast(
                    "identity_ledger.BronzeIdSets",
                    jc_srct_identity.bronze_id_sets(store),
                ),
            )
            step("face_ids", lambda: jc_srct_identity.catalog_id_set(rconn))
            step("lifecycle", lambda: _lifecycle_rows(conn, store, end))
            # 空≠无：语料桥缺席时 silver 水位是「未知」不是「空」——记为缺证据
            step(
                "silver",
                lambda: (
                    jc_silver.silver_play_ids(duck_con)
                    if duck_con is not None
                    else _unavailable("corpus.duckdb 缺席，silver 水位未知")
                ),
            )
            step("bridge", lambda: jc_srct_identity.catalog_state(rconn))
            step(
                "supply_chain",
                lambda: publications.supply_chain_report(
                    store,
                    conn,
                    duck_con,
                    bridge=raw_facts.get("bridge"),
                    deep_datasets=srct.deep_endpoint_datasets(),
                ),
            )
            step("runs", lambda: _runs_of_day(store, conn, day, start, end))
            step("unaccounted", lambda: jc_srct_identity.unaccounted_miss_rows(rconn))
            # 有意不传 pool_orders：日账的门按族取数，方向候选进不进日账另议
            step("queue", lambda: identity_repair.adjudication_queue(rconn))
            step("untrusted", lambda: _untrusted_consumer_links(conn, start, end))
            step(
                "odds_api",
                # 历史备用（以旧 Odds API 收盘档案为基准的 CLV 记录，零 HTTP 的
                # 本地读取）与外呼分别对账——取数归各自属主，编排层并入同一节
                lambda: {
                    **publications.odds_api_attempts(conn, start, end, store=store),
                    "legacy_archive_reads": clv_mod.odds_api_basis_records_between(
                        conn, start, end
                    ),
                },
            )
            step("links", lambda: mapping.link_state_counts(conn))
            step(
                "understat",
                lambda: _understat_summary(understat.latest_sync_run(conn)),
            )
    finally:
        rconn.close()
        conn.close()
        store.close()

    evidence = identity_ledger.ledger_evidence(
        facts,
        errors,
        day=day,
        now=resolved_now,
        store_root=store.root,
        pending_cron=_JC_SILVER_CRON,
    )
    existing = identity_ledger.read_ledger(store.root, day)
    if existing is not None and existing.get("complete") is True:
        # 封账日的账只出一次：事后重算读的是「现在」的 Bronze×面集合，会把
        # 之后的物化结果倒灌成当日事实（红翻绿或绿翻红）——首份完整的账为准
        evidence = existing
    else:
        out_path = identity_repair.batch5_observe_path(store.root, day)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    evidence["closure"] = identity_ledger.closure_window(store.root, day)
    return evidence


def _understat_summary(row: sqlite3.Row | None) -> dict[str, object]:
    """Understat 最近一次同步（最后成功日/失败类别见 supply_chain 水位）。"""
    return {
        "last_run_at": str(row["observed_at"]) if row else None,
        "last_run_failed": int(row["failed"]) if row else None,
    }


def identity_adjudication_queue(
    *, research_db: str = "", settings: Settings | None = None
) -> dict[str, Any]:
    """
    待裁队列（``identity-adjudicate --queue``）：足彩名单序与在售场信息取自运行库。

    名单序（运行库 ``pool_matches`` 按竞彩 matchId 列主客）= 竞彩赔率/赛果
    帧序，是方向裁决的第一来源；队列本体在研究库。运行库走只读连接——
    缺席或未迁移即报错，不静默降级成「无候选」。``research_db`` 不给时
    研究库同样取自 ``settings``（注入口覆盖两库，不留半截）。
    """
    resolved = settings if settings is not None else get_settings()
    conn = connect(resolved.db_path, readonly=True)
    try:
        pool_orders = pool_store.pool_match_orders(conn)
        live_fixtures = fx_store.jingcai_fixture_teams_by_jc_id(conn)
        uniform_scores = rs.uniform_score_strings_by_jc_id(conn)
    finally:
        conn.close()
    rconn = connect_research(research_db or resolved.research_db_path)
    store = CorpusStore(resolved.corpus_root)
    try:
        sids = jc_srct_identity.pending_live_score_sids(rconn, uniform_scores.keys())
        srct_scores = jc_srct_identity.day_catalog_scores_by_sid(store, sids)
        return identity_repair.adjudication_queue(
            rconn,
            pool_orders=pool_orders,
            live_fixtures=live_fixtures,
            uniform_scores=uniform_scores,
            srct_scores=srct_scores,
        )
    finally:
        store.close()
        rconn.close()


def identity_closure(*, now: datetime | None = None) -> dict[str, Any]:
    """七日结案窗读数（续修批 3）：截至北京昨日的连续绿日/周末覆盖/生命周期/重起日。"""
    resolved_now = now or datetime.now(UTC)
    root = CorpusStore(get_settings().corpus_root).root
    return identity_ledger.closure_window(
        root, identity_ledger.previous_day(resolved_now)
    )


def _snapshot_db(source: Path, target: Path) -> None:
    """SQLite 一致性快照（backup API；源只读，目标落临时目录）。"""
    src = sqlite3.connect(readonly_sqlite_uri(source), uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _link_rows(
    conn: sqlite3.Connection,
) -> dict[int, tuple[str | None, str, str | None]]:
    """运行面逐场身份结果：fixture_id → (sid, 状态, 确认生效时刻)——策略读取的答案。"""
    identities = {
        fixture_id: mapping.srct_identity(conn, fixture_id)
        for fixture_id in fx_store.jingcai_fixture_ids(conn)
    }
    return {
        fixture_id: (identity.sid, identity.state, identity.confirmed_at)
        for fixture_id, identity in identities.items()
    }


def _snapshot_storage(resolved: Settings, tmp_dir: Path) -> tuple[Path, Path]:
    """Snapshot legacy dual-DB or v2 three-domain layout into ``tmp_dir``."""
    inferred = infer_domain_layout(resolved.db_path) or infer_domain_layout(
        resolved.research_db_path
    )
    if inferred is not None:
        _dom, layout = inferred
        snap = StorageLayout(
            state_root=tmp_dir / "v2_state", lake_root=resolved.corpus_root
        )
        snap.ensure_dirs()
        for dom in ALL_STORAGE_DOMAINS:
            src_path = layout.db_path(dom)
            if src_path.is_file():
                _snapshot_db(src_path, snap.db_path(dom))
        return snap.workstation_db_path, snap.catalog_db_path
    run_copy = tmp_dir / "run.db"
    research_copy = tmp_dir / "research.db"
    _snapshot_db(resolved.db_path, run_copy)
    _snapshot_db(resolved.research_db_path, research_copy)
    return run_copy, research_copy


def _recompute_in_snapshot(resolved: Settings, store: CorpusStore) -> dict[str, Any]:
    """
    同一份库快照上的「已发布结果」与「强制全量复算」（生产库零写入，语料树只读）。

    已发布结果读自快照副本本身，与复算**同水位**——复算要跑几分钟，其间
    生产定拍可能已确认新链；事后再去读生产，会把「比快照新」的正确事实
    当成差异，``--isolate`` 还会把它隔离掉。当期班 live 行同样在复算开始前取。
    """
    with tempfile.TemporaryDirectory(prefix="goalx-identity-recompute-") as tmp:
        run_copy, research_copy = _snapshot_storage(resolved, Path(tmp))
        # 只读复算：缺省不建——checkpoint 库或当期班表缺席即当期班未知（sync
        # 记降级），语料树里不留任何东西
        live_rows = _live_mapping_rows(resolved.corpus_root)
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
        try:
            run_conn = connect(run_copy)
            rconn = connect_research(research_copy)
            try:
                published_catalog = jc_srct_identity.catalog_rows(rconn)
                published_links = _link_rows(run_conn)
                official = uniform.final_scores(run_conn)
                face_report = jc_srct_identity.materialize_jc_srct_catalog(
                    rconn, store, duck_con, uniform_finals=official, force=True
                )
                sync_stats = mapping.sync_fixture_links(
                    run_conn,
                    duck_con,
                    team_aliases=team_align_trusted_sets(run_conn),
                    live_rows=live_rows,
                    scan_all=True,
                )
                return {
                    "published_catalog": published_catalog,
                    "published_links": published_links,
                    "face_report": face_report,
                    "sync": sync_stats,
                    "evidence": mapping.verify_link_evidence(
                        run_conn, duck_con, official_finals=official
                    ),
                    "catalog": jc_srct_identity.catalog_rows(rconn),
                    "links": _link_rows(run_conn),
                }
            finally:
                rconn.close()
                run_conn.close()
        finally:
            duck_con.close()


def _isolate_recompute_mismatch(
    resolved: Settings,
    published_links: dict[int, tuple[str | None, str, str | None]],
    recomputed_links: dict[int, tuple[str | None, str, str | None]],
    diff: dict[str, Any],
    *,
    through_day: str,
    now: datetime,
) -> list[int]:
    """
    把「发布为已确认、复算不再确认或指向不同」的运行面链降回候选。

    只动「当前行仍等于快照读到的已发布结果」的链：快照之后生产已被重链/
    确认/降级的跳过（判读与降级在同一写事务内）。
    """
    suspects = [
        int(key)
        for key in diff["different_keys"]
        if int(key) in published_links
        and published_links[int(key)][1] == mapping.STATE_CONFIRMED
        and published_links[int(key)] != recomputed_links.get(int(key))
    ]
    if not suspects:
        return []
    writer = connect(resolved.db_path, writable_peers=True)
    try:
        migrate(writer)
        return mapping.isolate_links(
            writer,
            suspects,
            reason=f"recompute mismatch through {through_day}",
            now=now.isoformat(timespec="seconds"),
            expected=published_links,
        )
    finally:
        writer.close()


def identity_recompute_audit(
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    isolate: bool = False,
) -> dict[str, Any]:
    """
    期末隔离全量复算（续修批 3）：同输入水位，在隔离库全量重建并逐 ID 对账。

    以同一批输入（Bronze/day_catalog/uniform 完场证）**强制全量**重建研究
    身份面、重跑运行面全量同步与独立结算核对，再与**同一份快照**里的生产
    结果逐 ID 比对身份结果、确认资格与生效时刻（即策略读取的答案）。

    报告落 ``reports/batch5-observe/recompute-{截至日}.json``；结案窗读
    最近一份——未对平则结案门不开（修正后连续窗重新起算）。
    ``isolate=True``（显式运维动作）：把运行面上「发布为已确认、复算不再
    确认或指向不同」的链降回候选并留版本事件——只动当前行仍与快照一致的
    链（快照后已被生产更新的不碰）；研究面差异只在报告里具名。复算里有
    任何一面降级（没真算）时既不判对平、也不隔离，``degraded`` 具名原因。
    复算读的是**当下**的语料输入：输入在生产的上一拍之后又变了（输入漂移），
    正确的生产链也会显示为差异——``--isolate`` 只在生产定拍刚跑完的静默窗内跑。
    """
    resolved = settings if settings is not None else get_settings()
    resolved_now = now or datetime.now(UTC)
    through_day = identity_ledger.previous_day(resolved_now)
    store = CorpusStore(resolved.corpus_root)
    try:
        snapshot = _recompute_in_snapshot(resolved, store)
    finally:
        store.close()
    published_links: dict[int, tuple[str | None, str, str | None]] = snapshot[
        "published_links"
    ]
    catalog = identity_ledger.diff_ids(
        snapshot["published_catalog"], snapshot["catalog"]
    )
    links = identity_ledger.diff_ids(published_links, snapshot["links"])
    face_report = cast("dict[str, Any]", snapshot["face_report"])
    sync = cast("mapping.MappingSyncStats", snapshot["sync"])
    # 两面都真跑了才谈对平：降级的那一面是零动作，逐 ID 对账等于自己比自己
    degraded = identity_ledger.recompute_degraded(
        face_report.get("mode"), face_report.get("degraded"), sync.degraded
    )
    consistent = not degraded and catalog["different"] == 0 and links["different"] == 0
    report: dict[str, Any] = {
        "schema_version": identity_ledger.LEDGER_VERSION,
        "generated_at": resolved_now.isoformat(timespec="seconds"),
        "through_day": through_day,
        "face_version": face_report.get("face_version"),
        "catalog": catalog,
        "run_links_and_strategy_reads": links,
        "isolated_fixture_ids": (
            _isolate_recompute_mismatch(
                resolved,
                published_links,
                snapshot["links"],
                links,
                through_day=through_day,
                now=resolved_now,
            )
            if isolate and not consistent and not degraded
            else []  # 复算自己都没算完，不拿它去隔离生产
        ),
        "recomputed": {
            "catalog_mode": face_report.get("mode"),
            "linked": face_report.get("linked"),
            "miss": face_report.get("miss"),
            "sync": sync.as_dict(),
            "evidence": snapshot["evidence"],
        },
        "consistent": consistent,
        "degraded": degraded,
    }
    out_path = identity_ledger.recompute_report_path(store.root, through_day)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    report["closure"] = identity_ledger.closure_window(store.root, through_day)
    return report


# ---------------------------------------------------------------------------
# 期末同输入隔离复算（quant-data-repair 票 06；只读）
# ---------------------------------------------------------------------------

#: 没接语料侧/研究库（``settings`` 缺席）时无从真算的层——具名缺口，不伪造对平
_CUTOVER_NOT_BOUND: tuple[str, ...] = (
    "backtest: 未接研究库，回测未在隔离库重跑",
    "training: 未接工件目录，训练未在隔离库重跑",
    "feature_label_versions: 未接研究库，折账未逐键对平",
    "funnel_valuation: 未接语料侧，漏斗估值未从输入重算",
    "strategy_query: 未接语料侧，策略查询未按决策时刻重跑",
)
_INPUT_RUN_SCHEMA = "run_db_schema"
_INPUT_RULE_FROZEN = "rule:frozen_decisions"
_INPUT_SILVER_JC = f"silver:{jc.JC_PROVIDER}/{publications.JC_SILVER_DATASET}"
_INPUT_SILVER_SRCT_ODDS = f"silver:{srct.SRCT_PROVIDER}/{_SRCT_ODDS_SILVER}"
_INPUT_GOLD = f"gold:{gold_reader.GOLD_PROVIDER}/{publications.GOLD_DATASET}"
_INPUT_GOLD_HHAD = f"gold:{gold_reader.GOLD_PROVIDER}/{publications.HHAD_GOLD_DATASET}"


@dataclass
class _LayerFaces:
    """
    一层成员键的两侧值：生产账上的值 / 按决策时刻重取的值（缺=无法复算）。

    ``fingerprints``=成员键记录的输入引用汇总（引用名 → {值: 键数}），对平的键
    不逐个列，靠它留痕。
    """

    recorded: dict[str, object] = field(default_factory=dict)
    recomputed: dict[str, object] = field(default_factory=dict)
    #: 点名即无法复算的键 → 原因（即使重算侧有值也不作数）
    reasons: dict[str, str] = field(default_factory=dict)
    fingerprints: dict[str, Counter[str]] = field(default_factory=dict)
    #: 成员键 → 各自的决策时刻（漏斗 as_of、锚 ran_at、工件拟合时刻、run 建立日）：
    #: 只用来按时刻列分布，不参与判定
    times: dict[str, str] = field(default_factory=dict)

    def note(self, ref: str, value: object) -> None:
        """记一笔成员键的输入引用（规则版本、锚、策略版本……）。"""
        self.fingerprints.setdefault(ref, Counter())[_ref(value)] += 1

    def layer(self, name: str) -> cutover_recompute.LayerResult:
        """交纯逻辑逐键判定。"""
        return cutover_recompute.judge_layer(
            name,
            self.recorded,
            self.recomputed,
            reasons=self.reasons,
            fingerprints={
                ref: dict(counts) for ref, counts in self.fingerprints.items()
            },
        )


def _ref(value: object) -> str:
    """指纹汇总里的值串（``None`` 记 ``null``，不与字面量 "None" 混淆）。"""
    return "null" if value is None else str(value)


def _object_of(raw: object) -> dict[str, Any]:
    """JSON 文本列 → dict（NULL/坏体/非对象体一律空 dict，不炸读口）。"""
    try:
        loaded: object = json.loads(str(raw)) if raw else None
    except ValueError:
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def _read_text(path: Path) -> str | None:
    """文本文件内容（缺席/读不出=None）。"""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _meta_version(meta: Mapping[str, Any], *fields: str) -> str | None:
    """``_meta`` 的版本键：各字段都在才拼（缺任一=None，不拿半截当版本）。"""
    if any(meta.get(name) is None for name in fields):
        return None
    return "|".join(f"{name}={meta[name]}" for name in fields)


def _corpus_versions(store: CorpusStore) -> list[cutover_recompute.InputVersion]:
    """语料树盘上各 Silver/Gold ``_meta`` 的版本（经既有读口取；读不到=None）。"""
    srct_odds = publications.dataset_meta(store, srct.SRCT_PROVIDER, _SRCT_ODDS_SILVER)
    built_at = srct_odds.get("built_at")
    hhad = _object_of(
        _read_text(
            store.gold_path(gold_reader.GOLD_PROVIDER, publications.HHAD_GOLD_DATASET)
            / "_meta.json"
        )
    )
    return [
        cutover_recompute.InputVersion(
            _INPUT_SILVER_JC,
            _meta_version(
                publications.dataset_meta(
                    store, jc.JC_PROVIDER, publications.JC_SILVER_DATASET
                ),
                "built_at",
                "bronze_anchor",
            ),
        ),
        # 与基准证据列 ``silver_built_at`` 是同一个串（逐键漂移比对要的是原值）
        cutover_recompute.InputVersion(
            _INPUT_SILVER_SRCT_ODDS,
            built_at if isinstance(built_at, str) and built_at else None,
        ),
        cutover_recompute.InputVersion(
            _INPUT_GOLD,
            _meta_version(gold_reader.read_gold_meta(store), "built_at", "rows"),
        ),
        cutover_recompute.InputVersion(
            _INPUT_GOLD_HHAD,
            _meta_version(hhad, "built_at", "bridge_face", "face_digest"),
        ),
    ]


def _cutover_inputs(
    conn: sqlite3.Connection, store: CorpusStore | None
) -> list[cutover_recompute.InputVersion]:
    """
    此刻的输入指纹，返回按名排序的版本表。

    发布账各数据集、运行库 schema 版本、冻结规则版本；给了语料树再取各 Silver/Gold
    盘上 ``_meta``。该有而没有的发布账数据集记 ``None``（降级）。
    """
    latest = publications.latest_publications(conn)
    versions = cutover_recompute.publication_versions(latest)
    versions.extend(
        cutover_recompute.InputVersion(
            cutover_recompute.publication_input_name(dataset), None
        )
        for _name, dataset in (
            *_PUBLICATION_RUNS,
            ("hhad-gold", publications.HHAD_GOLD_DATASET),
        )
        if dataset not in latest
    )
    versions.append(
        cutover_recompute.InputVersion(_INPUT_RUN_SCHEMA, str(current_version(conn)))
    )
    versions.append(
        cutover_recompute.InputVersion(_INPUT_RULE_FROZEN, frozen_mod.RULE_VERSION)
    )
    if store is not None:
        versions.extend(_corpus_versions(store))
    return sorted(versions, key=lambda item: item.name)


def _require_closed_day(through_day: str, now: datetime) -> None:
    """
    ``through_day`` 须是零填充日期且北京时已结束（期末=已经过去的自然日）。

    只认 ``YYYY-MM-DD`` 一种写法：紧凑写法（``20261126``）``fromisoformat`` 也认，
    但落进 SQL 的 ``business_date <= ?`` 与账上的零填充日期不是同一串比较——
    那会静默取出空成员集，所以按不是日期拒掉。
    """
    try:
        parsed = datetime.fromisoformat(through_day).date().isoformat()
    except ValueError as exc:
        raise ValueError(
            f"through_day={through_day!r} 不是日期（须零填充 YYYY-MM-DD）"
        ) from exc
    if parsed != through_day:
        raise ValueError(f"through_day={through_day!r} 不是日期（须零填充 YYYY-MM-DD）")
    closed = identity_ledger.previous_day(now)
    if through_day > closed:
        raise ValueError(
            f"through_day={through_day} 北京时还没结束（已结束到 {closed}）"
        )


def _eu_replay_prices(
    conn: sqlite3.Connection,
    fixture_id: int,
    cutoff_at: str,
    replay: Mapping[str, Any] | None,
    envelope_rows: baseline_freeze_mod.EnvelopeRows | None,
) -> tuple[dict[str, float] | None, str]:
    """
    欧赔共识冻结行的重算值 ``(值, 无法复算的原因)``，二者恰一非空。

    有记录（v75 起的证据列）=按记录的输入重算，不论对不对都给出值（不符由判定层
    比出来）。旧行没有记录：源时钟 / 原件收到时钟能复现就取那一版；差异由「锚后才
    发布进 Silver」解释的那一封，接了原件重放才按那一封重算复核，没接就不认。
    """
    if replay is None:
        return None, "重放审计里没有这一行（冻结行读不出）"
    if replay["recorded"] is not None:
        return replay["recorded"], ""
    if replay["source_clock_match"]:
        return replay["source_clock"], ""
    if replay["bronze_capture_match"]:
        return replay["bronze_capture"], ""
    lag = _eu_lag_envelope_prices(conn, fixture_id, cutoff_at, replay, envelope_rows)
    if lag is not None:
        return lag, ""
    return None, (
        f"旧行未记录读到的输入，按现存输入复现不了（{replay['classification']}）"
    )


def _eu_lag_envelope_prices(
    conn: sqlite3.Connection,
    fixture_id: int,
    cutoff_at: str,
    replay: Mapping[str, Any],
    envelope_rows: baseline_freeze_mod.EnvelopeRows | None,
) -> dict[str, float] | None:
    """
    旧行里「锚后才发布进 Silver」的那一封按原件重算的值。

    重放审计标了哪一封精确复现冻结值（``envelopes[*].matches_frozen``）；没接原件
    重放、找不到那一封、或重算值对不上冻结值=None（不拿审计的结论冒充重算）。
    """
    if envelope_rows is None:
        return None
    explained = [item for item in replay["envelopes"] if item["matches_frozen"]]
    if not explained:
        return None
    sid = str(replay["sid"])
    rows = next(
        (
            rows
            for fetched_at, rows in envelope_rows(sid, cutoff_at)
            if fetched_at == explained[0]["fetched_at"]
        ),
        None,
    )
    if rows is None:
        return None
    probs = quote_evidence.eu_consensus_asof(
        conn, fixture_id, cutoff_at, sid=sid, rows=rows
    )
    return probs if probs is not None and probs == replay["frozen"] else None


def _cutover_baselines(
    conn: sqlite3.Connection,
    rows: Sequence[sqlite3.Row],
    replays: Mapping[tuple[int, str], Mapping[str, Any]],
    envelope_rows: baseline_freeze_mod.EnvelopeRows | None,
) -> tuple[_LayerFaces, _LayerFaces, dict[str, dict[str, str | None]]]:
    """
    基准冻结行（两个来源）逐键重取，返回 ``(价格层, 身份层, 各键记录的输入版本)``。

    价格与可购状态按截止时刻重取；证据里记下的身份按锚时点重取。
    """
    price, identity = _LayerFaces(), _LayerFaces()
    key_inputs: dict[str, dict[str, str | None]] = {}
    for row in rows:
        fixture_id = int(row["fixture_id"])
        cutoff_at = str(row["cutoff_at"])
        key = cutover_recompute.key_of(
            row["source"], fixture_id, row["anchor_label"], row["business_date"]
        )
        price.recorded[key] = {
            "prices": _object_of(row["prices"]),
            "sale_state": row["sale_state"],
        }
        price.note("anchor_label", row["anchor_label"])
        status = fx_store.latest_sale_status_asof(conn, fixture_id, "had", cutoff_at)
        sale_state = str(status["sale_state"]) if status is not None else None
        if row["source"] == "jc_official":
            quotes = fx_store.latest_odds_by_selection_asof(
                conn, fixture_id, "had", "sporttery", cutoff_at
            )
            if all(sel in quotes for sel in SELECTIONS):
                price.recomputed[key] = {
                    "prices": {sel: quotes[sel][0] for sel in SELECTIONS},
                    "sale_state": sale_state,
                }
            else:
                price.reasons[key] = "体彩三向在该截止时刻读不全"
            continue
        prices, reason = _eu_replay_prices(
            conn,
            fixture_id,
            cutoff_at,
            replays.get((fixture_id, cutoff_at)),
            envelope_rows,
        )
        if prices is None:
            price.reasons[key] = reason
        else:
            price.recomputed[key] = {"prices": prices, "sale_state": sale_state}
        evidence = _object_of(row["evidence"])
        built_at = evidence.get("silver_built_at")
        built_at = built_at if isinstance(built_at, str) else None
        key_inputs[key] = {_INPUT_SILVER_SRCT_ODDS: built_at}
        price.note("silver_built_at", built_at)
        identity_key = cutover_recompute.key_of(fixture_id, cutoff_at)
        if evidence.get(
            "schema"
        ) == baseline_freeze_mod.EVIDENCE_SCHEMA and evidence.get("sid"):
            identity.recorded[identity_key] = {
                "sid": evidence.get("sid"),
                "state": evidence.get("identity_state"),
                "confirmed_at": evidence.get("identity_confirmed_at"),
            }
            identity.note("identity_state", evidence.get("identity_state"))
            at_cutoff = mapping.srct_identity(conn, fixture_id, as_of=cutoff_at)
            identity.recomputed[identity_key] = {
                "sid": at_cutoff.sid,
                "state": at_cutoff.state,
                "confirmed_at": at_cutoff.confirmed_at,
            }
        else:
            identity.recorded[identity_key] = None
            identity.reasons[identity_key] = (
                "旧行未记录冻结时读到的身份（证据列 v75 才有）"
            )
    return price, identity, key_inputs


def _bet_day(bet: sqlite3.Row) -> str | None:
    """
    纸面注的建注日（北京）：未购=``""``（不是成员）；建注时刻不可解析=``None``。

    时刻取 ``placed_at``（缺则 ``created_at``）。坏值不炸整份只读审计——由调用方
    把这一注点名成无法归期。
    """
    if not bet["purchased"] and str(bet["decision_stage"]) not in (
        "locked_paper",
        "purchased_live",
    ):
        return ""
    try:
        moment = datetime.fromisoformat(str(bet["placed_at"] or bet["created_at"]))
    except ValueError:
        return None
    return fx_store.beijing_business_date(moment)


def _cutover_decisions(
    conn: sqlite3.Connection, through_day: str
) -> tuple[_LayerFaces, dict[str, dict[str, str | None]]]:
    """
    决策成员逐键重算，返回 ``(决策层, 各键记录的输入版本)``。

    冻结决策拿账上输入重走冻结规则；已购纸面注按当前赛果重投影结算（池票是另一套
    引擎，不重算、点名）。
    """
    faces = _LayerFaces()
    key_inputs: dict[str, dict[str, str | None]] = {}
    for row in frozen_mod.frozen_decision_rows(conn, through_day=through_day):
        key = cutover_recompute.key_of(
            "frozen", row["business_date"], row["fixture_id"], row["selection_code"]
        )
        faces.recorded[key] = (row["decision"], row["reason_code"], row["value_proxy"])
        reason_code = str(row["reason_code"])
        replayed = frozen_mod.decision_from_inputs(
            reason_code, row["value_proxy"], row["odds"], row["p_sharp"]
        )
        if replayed is None:
            faces.reasons[key] = "账上输入不足以重走冻结规则"
        else:
            faces.recomputed[key] = replayed
        rule_version = row["rule_version"]
        key_inputs[key] = {
            _INPUT_RULE_FROZEN: rule_version if isinstance(rule_version, str) else None
        }
        faces.note("rule_version", rule_version)
        faces.note("anchor_ref", row["anchor_ref"])
    for bet in bt_store.list_bets(conn, mode=BetMode.PAPER):
        day = _bet_day(bet)
        if day == "" or (day is not None and day > through_day):
            continue  # 未购 / 截至日之后才建的注：不是本期成员
        key = cutover_recompute.key_of("bet", bet["id"])
        faces.recorded[key] = {
            "status": bet["status"],
            "payout": round(float(bet["payout"] or 0.0), 2),
        }
        faces.note("strategy_version", bet["strategy_version"])
        if day is None:
            faces.reasons[key] = "建注时刻不可解析，无法归期"
            continue
        if bet["market_kind"] != "fixed":
            faces.reasons[key] = "池票结算是另一套引擎（pool），本报告未重算"
            continue
        outcome = evaluate_bet(conn, bet)
        recorded_val: dict[str, object] = {
            "status": bet["status"],
            "payout": round(float(bet["payout"] or 0.0), 2),
        }
        recomputed_val: dict[str, object] = {
            "status": outcome.status,
            "payout": round(outcome.payout, 2),
        }
        evidence_check = _cutover_bet_quote_evidence(conn, bet)
        if evidence_check is not None:
            recorded_val["quote_evidence"] = evidence_check[0]
            recomputed_val["quote_evidence"] = evidence_check[1]
        faces.recorded[key] = recorded_val
        faces.recomputed[key] = recomputed_val
    return faces, key_inputs


def _cutover_bet_quote_evidence(
    conn: sqlite3.Connection, bet: sqlite3.Row
) -> tuple[dict[str, object], dict[str, object]] | None:
    """Resolve locked bet leg quote evidence for cutover recompute (SHA-first)."""
    if not table_exists(conn, "odds_snapshots"):
        return None
    raw_legs = bet["legs"]
    if not raw_legs:
        return None
    try:
        legs = json.loads(raw_legs)
    except (TypeError, ValueError):
        return None
    if not isinstance(legs, list):
        return None
    checked_legs = [
        leg
        for leg in legs
        if isinstance(leg, dict) and leg.get("observation_sha256") is not None
    ]
    if not checked_legs:
        return None
    all_matched = True
    resolution = "content_address"
    for item in checked_legs:
        item_goal = (
            float(item["goal_line"]) if item.get("goal_line") is not None else None
        )
        item_res = quote_evidence.resolve_quote_evidence(
            conn,
            observation_sha256=str(item["observation_sha256"]),
            market_code=str(item["market_code"]),
            selection_code=str(item["selection_code"]),
            goal_line=item_goal,
            snapshot_id=(
                int(item["snapshot_id"])
                if item.get("snapshot_id") is not None
                else None
            ),
            fixture_id=int(item["fixture_id"]),
            quote_source=(
                str(item["quote_source"])
                if item.get("quote_source") is not None
                else None
            ),
        )
        if item_res is None:
            resolution = "missing"
            all_matched = False
            break
        resolution = item_res.resolution
        if not math.isclose(
            item_res.odds, float(item["locked_odds"]), rel_tol=1e-9, abs_tol=1e-9
        ):
            all_matched = False
            break
    return (
        {"resolution": "content_address", "matched": True},
        {"resolution": resolution, "matched": all_matched},
    )


def _cutover_identity_rebuild(
    identity_rebuild: Mapping[str, Any] | None,
    through_day: str,
    identity: _LayerFaces,
    degraded: list[str],
) -> list[str]:
    """把期末隔离复算（identity-recompute）报告接进身份层；返回具名缺口。"""
    if identity_rebuild is None:
        return [
            "identity_isolated_rebuild: 没有期末隔离复算报告（先跑 identity-recompute）"
        ]
    through = str(identity_rebuild.get("through_day") or "")
    if through < through_day:
        return [
            "identity_isolated_rebuild: "
            + f"报告截至 {through or '未知'}，未覆盖到 {through_day}"
        ]
    degraded.extend(
        f"identity_isolated_rebuild: {reason}"
        for reason in cast("Sequence[str]", identity_rebuild.get("degraded") or [])
    )
    if not identity_rebuild.get("consistent"):
        links = cast(
            "Mapping[str, Any]",
            identity_rebuild.get("run_links_and_strategy_reads") or {},
        )
        catalog = cast("Mapping[str, Any]", identity_rebuild.get("catalog") or {})
        identity.recorded["isolated_rebuild"] = "隔离重建与生产一致"
        identity.recomputed["isolated_rebuild"] = (
            f"运行面链不符 {links.get('different')} 个、"
            + f"目录不符 {catalog.get('different')} 个"
        )
    return []


def _cutover_corpus_conn(
    settings: Settings | None, degraded: list[str]
) -> duckdb.DuckDBPyConnection | None:
    """
    语料桥只读连接（整份审计共用）。

    不给 ``settings`` 或开不了=None；开不了降级具名。
    """
    if settings is None:
        return None
    try:
        return corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
    except (duckdb.Error, OSError) as exc:
        degraded.append(
            f"corpus:{_SRCT_ODDS_SILVER}: 语料桥开不了（{type(exc).__name__}: {exc}）"
        )
        return None


def _cutover_corpus(
    conn: sqlite3.Connection,
    rows: Sequence[sqlite3.Row],
    store: CorpusStore | None,
    duck_con: duckdb.DuckDBPyConnection | None,
    degraded: list[str],
) -> baseline_freeze_mod.EnvelopeRows | None:
    """
    欧赔重放要用的原件信封查找（没接语料桥/语料树=None，按读不出记）。

    Silver 探针读失败只降级具名（``degraded``），不让只读审计整跑炸掉——按记录
    的重放不依赖它。信封查找一次扫描只取这些行涉及的 sid。
    """
    if duck_con is None or store is None:
        return None
    sids = {
        sid
        for sid in (
            mapping.srct_identity(
                conn, int(row["fixture_id"]), as_of=str(row["cutoff_at"])
            ).sid
            for row in rows
            if row["source"] == "eu_consensus"
        )
        if sid
    }
    read_errors: list[str] = []
    lookup = srct_asof.envelope_rows_lookup(
        store, duck_con, sids, on_error=read_errors.append
    )
    degraded.extend(f"corpus:{_SRCT_ODDS_SILVER}: {reason}" for reason in read_errors)
    return lookup


def _peak_rss_mb() -> float:
    """本进程峰值常驻内存（MB）。``ru_maxrss`` 在 macOS 是字节、Linux 是 KB。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (
        round(peak / (1024 * 1024), 1)
        if sys.platform == "darwin"
        else round(peak / 1024, 1)
    )


#: 研究库/语料桥缺席时回测与折账两层的具名缺口（用 ``;`` 分开两条）
_BACKTEST_ABSENT = (
    "backtest: {what}，没有生产回测可在隔离库重跑;"
    "feature_label_versions: {what}，没有折账可比"
)


@dataclass(frozen=True)
class _Window:
    """观测窗 ``[首日, 截至日]``（首日 None=窗未起算，没有窗内成员）。"""

    start: str | None
    through_day: str
    #: 窗外的生产回测也整跑一次作参考（默认不跑：要占十几分钟语料桥只读锁）
    reference_rerun: bool = False

    def holds(self, day: str | None) -> bool:
        """成员的业务日是否在窗内；归不了日的成员不算在窗内。"""
        return (
            self.start is not None
            and day is not None
            and self.start <= day <= self.through_day
        )


@dataclass
class _RecomputeSink:
    """各隔离重跑层往里放的事实（成员两侧值、输入版本、具名缺口、怎么跑的）。"""

    #: 窗内成员（进判定）
    faces: dict[str, _LayerFaces] = field(default_factory=dict)
    #: 观测窗外的成员：只列参考分布，不进判定、不拦结案
    out_faces: dict[str, _LayerFaces] = field(default_factory=dict)
    #: 重跑读到的此刻输入版本（与键记录的版本比漂移）
    inputs: list[cutover_recompute.InputVersion] = field(default_factory=list)
    key_inputs: dict[str, dict[str, str | None]] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    #: 只数了条数、没重跑的窗外成员（层 → 时刻 → 计数）
    counted_only: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)

    def face(self, name: str) -> _LayerFaces:
        """取/建一层的窗内面。"""
        return self.faces.setdefault(name, _LayerFaces())

    def out_face(self, name: str) -> _LayerFaces:
        """取/建一层的窗外面。"""
        return self.out_faces.setdefault(name, _LayerFaces())

    def face_for(self, name: str, in_window: bool) -> _LayerFaces:
        """按成员在不在观测窗内取面。"""
        return self.face(name) if in_window else self.out_face(name)


#: 窗外参考面里留样的最新不符键上限（两侧并列，给人看；全量计数在分布里）
OUT_OF_WINDOW_SAMPLES = 50


def _latest_mismatches(name: str, face: _LayerFaces) -> list[dict[str, Any]]:
    """窗外参考面里最新的若干不符键（按决策时刻倒序，两侧并列）。"""
    judged = [
        key
        for key in face.layer(name).keys
        if key.verdict == cutover_recompute.MISMATCH
    ]
    judged.sort(key=lambda key: face.times.get(key.key, ""), reverse=True)
    return [
        {
            "key": key.key,
            "at": face.times.get(key.key),
            "recorded": key.recorded,
            "recomputed": key.recomputed,
        }
        for key in judged[:OUT_OF_WINDOW_SAMPLES]
    ]


def _beijing_day(moment: str | None) -> str | None:
    """ISO 时刻 → 北京日（naive 墙钟按北京读，与工件排序键同约定；解析不了=None）。"""
    if not moment:
        return None
    try:
        parsed = datetime.fromisoformat(moment)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=au.BJ)
    return parsed.astimezone(au.BJ).date().isoformat()


def _apply_drift(
    face: _LayerFaces, reasons: Mapping[str, str], *, run_level: bool
) -> None:
    """
    把输入漂移的原因落到一层的键上（层内已点名的更具体原因优先）。

    ``run_level``：整次 run/整份工件读的是同一版输入的层——只在一侧出现的键
    同样不可比，沿用同一原因。
    """
    keys = face.recorded.keys() | face.recomputed.keys()
    own = {key: reason for key, reason in reasons.items() if key in keys}
    for key, reason in own.items():
        face.reasons.setdefault(key, reason)
    if run_level and own:
        same = next(iter(own.values()))
        for key in keys:
            face.reasons.setdefault(key, same)


def _peek_done_run(
    research: Path,
) -> tuple[isolated_recompute.DoneRun | None, dict[str, int | None] | None]:
    """只读看一眼研究库里最近的生产回测与它的成员条数（不备份、不重跑）。"""
    peek = connect(research, readonly=True)
    try:
        latest = isolated_recompute.latest_done_run(peek)
        if latest is None:
            return None, None
        return latest, isolated_recompute.run_member_counts(peek, latest.run_id)
    finally:
        peek.close()


def _rerun_backtest(
    conn: sqlite3.Connection,
    settings: Settings,
    store: CorpusStore,
    duck_con: duckdb.DuckDBPyConnection,
    work_dir: Path | None,
    sink: _RecomputeSink,
) -> isolated_recompute.BacktestRecompute | None:
    """研究库备份到临时目录，在副本上同入口整跑；备份/重跑出错只具名缺口。"""
    with tempfile.TemporaryDirectory(prefix="cutover-backtest-", dir=work_dir) as tmp:
        try:
            inferred = infer_domain_layout(settings.research_db_path)
            if inferred is not None:
                _dom, layout = inferred
                snap = StorageLayout(
                    state_root=Path(tmp) / "v2_state", lake_root=settings.corpus_root
                )
                snap.ensure_dirs()
                for dom in ("catalog", "reference"):
                    src_path = layout.db_path(dom)
                    if src_path.is_file():
                        _snapshot_db(src_path, snap.db_path(dom))
                copy = snap.catalog_db_path
            else:
                copy = Path(tmp) / "research.db"
                _snapshot_db(settings.research_db_path, copy)
            return isolated_recompute.rerun_backtest(
                copy,
                duck_con=duck_con,
                store=store,
                fingerprint_conn=conn,
                members_root=Path(tmp) / "members",
            )
        except sqlite3.Error as exc:
            sink.gaps.extend(
                (
                    f"backtest: 研究库备份/重跑失败（{type(exc).__name__}: {exc}）",
                    "feature_label_versions: 回测未重跑，没有折账可比",
                )
            )
            return None


def _collect_backtest_faces(
    rerun: isolated_recompute.BacktestRecompute,
    *,
    in_window: bool,
    run_day: str | None,
    sink: _RecomputeSink,
) -> None:
    """把一次重跑的两侧成员落进面里：窗内进判定，窗外只进参考分布。"""
    run = rerun.run
    faces = {
        layer: sink.face_for(layer, in_window)
        for layer in isolated_recompute.MODEL_LAYERS
    }
    if in_window:
        # 窗内：此刻版本与键记录的版本交给装订层统一比漂移
        sink.inputs.extend(
            cutover_recompute.InputVersion(name, version)
            for name, version in rerun.inputs
        )
        sink.key_inputs.update(rerun.key_inputs)
    moment = run_day or "未知"
    for layer, face in faces.items():
        if layer == isolated_recompute.LAYER_FOLDS and rerun.fold_ledger is not None:
            # 生产 run 没有折账行：留一个具名键，结案门逐层计数看得见这一层拦着
            missing = cutover_recompute.key_of("folds", "run", run.run_id)
            face.recorded[missing] = None
            face.reasons[missing] = rerun.fold_ledger
            face.times[missing] = moment
            continue
        face.recorded.update(rerun.recorded.get(layer, {}))
        face.recomputed.update(rerun.recomputed.get(layer, {}))
        if rerun.error:
            face.reasons.update(
                dict.fromkeys(face.recorded, f"隔离重跑失败：{rerun.error}")
            )
        face.times.update(
            dict.fromkeys(face.recorded.keys() | face.recomputed.keys(), moment)
        )
    if not in_window:
        # 窗外参考：漂移只在这份参考分布里体现，不进报告的 drifted_inputs
        # （键落进面之后才点名——先点名后落键等于没点）
        reasons = cutover_recompute.reasons_from_drift(
            cutover_recompute.drifted_inputs(rerun.key_inputs, dict(rerun.inputs))
        )
        for face in faces.values():
            _apply_drift(face, reasons, run_level=True)
        # 两侧差异样例留在 details 里给人看
        sink.details["backtest_reference"] = {
            layer: face.layer(layer).to_dict().get("drifted", {})
            for layer, face in faces.items()
        }


def _cutover_backtest(
    conn: sqlite3.Connection,
    settings: Settings,
    store: CorpusStore,
    duck_con: duckdb.DuckDBPyConnection | None,
    work_dir: Path | None,
    window: _Window,
    sink: _RecomputeSink,
) -> None:
    """
    回测四层（run 溯源/折账/预测/下注）。

    最近的生产 run 落在观测窗内：研究库备份到临时目录，在副本上同入口重跑
    （见 :func:`isolated_recompute.rerun_backtest`）。落在窗外：默认不重跑，
    只按 run 建立日列成员条数；``window.reference_rerun`` 才整跑一次，结果
    只进窗外的参考分布。
    """
    research = settings.research_db_path
    if not research.exists():
        sink.gaps.extend(
            _BACKTEST_ABSENT.format(what=f"研究库缺席（{research}）").split(";")
        )
        return
    if duck_con is None:
        sink.gaps.extend(
            _BACKTEST_ABSENT.format(what="语料桥缺席，回测读不到 gold").split(";")
        )
        return
    latest, counts = _peek_done_run(research)
    if latest is None or counts is None:
        sink.gaps.extend(
            (
                "backtest: 研究库里没有已完成的回测运行（status=done），无可复算",
                "feature_label_versions: 没有已完成的生产回测，没有折账可逐键对",
            )
        )
        return
    run_day = _beijing_day(latest.created_at)
    in_window = window.holds(run_day)
    detail: dict[str, Any] = {
        "run_id": latest.run_id,
        "label": latest.label,
        "production_created_at": latest.created_at,
        "production_finished_at": latest.finished_at,
        "run_day": run_day,
        "in_window": in_window,
        "members": counts,
        "rerun": False,
    }
    sink.details["backtest_rerun"] = detail
    if not in_window and not window.reference_rerun:
        members = sum(
            int(counts[name] or 0) for name in ("predictions", "bets", "folds")
        )
        detail["note"] = (
            "观测窗外的生产回测：不重跑、不进判定（--reference-rerun 可做参考重跑）"
        )
        sink.counted_only["backtest"] = {
            run_day or "未知": {
                "rows": members,
                "matched": 0,
                "mismatched": 0,
                "unresolvable": 0,
            }
        }
        return
    rerun = _rerun_backtest(conn, settings, store, duck_con, work_dir, sink)
    if rerun is None:
        return
    detail.update(
        rerun=True,
        production_research_schema=rerun.production_schema,
        rerun_run_id=rerun.rerun_run_id,
        scope="full",
        seconds=round(rerun.seconds, 1),
        error=rerun.error,
        fold_ledger=rerun.fold_ledger,
    )
    _collect_backtest_faces(rerun, in_window=in_window, run_day=run_day, sink=sink)


def _cutover_training(
    conn: sqlite3.Connection,
    settings: Settings,
    work_dir: Path | None,
    window: _Window,
    sink: _RecomputeSink,
) -> None:
    """训练层：按各联赛最新生产工件的截止与配置重训到临时目录（``conn`` 只读）。"""
    models = settings.models_dir
    if not models.is_dir():
        sink.gaps.append(
            f"training: 没有生产工件目录（{models}），无训练可在隔离库重跑"
        )
        return
    with tempfile.TemporaryDirectory(prefix="cutover-models-", dir=work_dir) as tmp:
        retrain = isolated_recompute.retrain_artifacts(conn, models, Path(tmp))
    for key, recorded in retrain.recorded.items():
        competition = key.removeprefix("training|")
        day = _beijing_day(retrain.fitted_at.get(competition))
        face = sink.face_for("training", window.holds(day))
        face.recorded[key] = recorded
        face.times[key] = day or "未知"
        if key in retrain.recomputed:
            face.recomputed[key] = retrain.recomputed[key]
        if key in retrain.reasons:
            face.reasons[key] = retrain.reasons[key]
        if face is sink.face("training"):
            # 窗内：此刻版本与键记录的版本交给装订层统一比漂移
            prefix = f"training:{competition}:"
            sink.key_inputs[key] = retrain.key_inputs.get(key, {})
            sink.inputs.extend(
                cutover_recompute.InputVersion(name, version)
                for name, version in retrain.inputs
                if name.startswith(prefix)
            )
    sink.details["training"] = {
        "models_dir": str(models),
        "competitions": sorted(retrain.recorded),
        "retrained": list(retrain.retrained),
        "seconds": round(retrain.seconds, 1),
    }


def _funnel_face_recorded(row: sqlite3.Row) -> dict[str, Any]:
    """漏斗明细行的比对面（三向赔率/p_sharp/价值代理 + 级与流失原因 + 锚身份）。"""
    return {
        "jc_odds": {sel: row[f"jc_odds_{sel}"] for sel in SELECTIONS},
        "p_sharp": {sel: row[f"p_sharp_{sel}"] for sel in SELECTIONS},
        "value_proxy": {sel: row[f"value_proxy_{sel}"] for sel in SELECTIONS},
        "level_reached": row["level_reached"],
        "loss_reason": row["loss_reason"],
        "anchor_ref": row["anchor_ref"],
    }


def _funnel_face_replayed(row: funnel_mod.FunnelFixtureRow) -> dict[str, Any]:
    """重跑一行的比对面（与 :func:`_funnel_face_recorded` 同键同形）。"""
    return {
        "jc_odds": {sel: row.jc_odds.get(sel) for sel in SELECTIONS},
        "p_sharp": {sel: row.p_sharp.get(sel) for sel in SELECTIONS},
        "value_proxy": {sel: row.value_proxy.get(sel) for sel in SELECTIONS},
        "level_reached": row.level_reached,
        "loss_reason": row.loss_reason,
        "anchor_ref": row.anchor_ref,
    }


def _cutover_funnel(
    conn: sqlite3.Connection,
    window: _Window,
    duck_con: duckdb.DuckDBPyConnection | None,
    sink: _RecomputeSink,
) -> None:
    """
    漏斗估值层 + 策略查询层的冻结卡部分：按各行的决策时刻重取赔率与 p_sharp。

    同一决策时刻（``as_of``）的行共用一个 reader——sid 解析钉在该时刻，与
    ``funnel_day`` 落账时同一构造。没接语料桥时 p_sharp 读不到，两层都只具名
    缺口（不拿「读不到」当重算值去比）。观测窗外的行照常重跑，但只进参考分布。
    """
    if duck_con is None:
        sink.gaps.extend(
            (
                "funnel_valuation: 语料桥缺席，p_sharp/价值代理未按决策时刻重取",
                "strategy_query: 语料桥缺席，冻结卡的估值输入未按决策时刻重取",
            )
        )
        return
    # 窗内面常在：成员全在窗外时这两层也出（空），报告的层形状不随窗摆动
    sink.face("funnel_valuation")
    sink.face("strategy_query")
    started = time.perf_counter()
    rows = funnel_mod.funnel_fixture_rows(conn, through_day=window.through_day)
    cards = frozen_mod.frozen_decision_rows(conn, through_day=window.through_day)
    moments: dict[tuple[str, int], str] = {}
    replayed: dict[tuple[str, int], funnel_mod.FunnelFixtureRow] = {}
    readers: dict[str, quote_evidence.QuoteReads] = {}
    for row in rows:
        business_date, fixture_id, as_of = (
            str(row["business_date"]),
            int(row["fixture_id"]),
            str(row["as_of"]),
        )
        key = cutover_recompute.key_of("funnel", business_date, fixture_id)
        moments[(business_date, fixture_id)] = as_of
        face = sink.face_for("funnel_valuation", window.holds(business_date))
        face.recorded[key] = _funnel_face_recorded(row)
        face.times[key] = as_of
        reads = readers.get(as_of)
        if reads is None:
            reads = readers[as_of] = quote_evidence.bind_quote_reads(
                conn, duck_con, mapping.confirmed_sid_resolver(conn, as_of=as_of)
            )
        try:
            again = funnel_mod.replay_fixture(conn, fixture_id, as_of, reads=reads)
        except Exception as exc:  # 单场重跑出错只点名这一场，不炸整份只读报告
            face.reasons[key] = f"重跑出错（{type(exc).__name__}: {exc}）"[:300]
            continue
        replayed[(business_date, fixture_id)] = again
        face.recomputed[key] = _funnel_face_replayed(again)
    sink.details["funnel_valuation"] = {
        "rows": len(rows),
        "seconds": round(time.perf_counter() - started, 1),
    }
    for card in cards:
        business_date, fixture_id, sel = (
            str(card["business_date"]),
            int(card["fixture_id"]),
            str(card["selection_code"]),
        )
        key = cutover_recompute.key_of("frozen", business_date, fixture_id, sel)
        face = sink.face_for("strategy_query", window.holds(business_date))
        face.recorded[key] = (
            card["decision"],
            card["reason_code"],
            card["value_proxy"],
            card["odds"],
            card["p_sharp"],
        )
        face.times[key] = moments.get((business_date, fixture_id), "未知")
        again = replayed.get((business_date, fixture_id))
        if again is None:
            face.reasons[key] = (
                "漏斗明细里没有这一场（重跑后流失/改期），估值输入无从按决策时刻重取"
                if (business_date, fixture_id) not in moments
                else "这一场的漏斗重跑出错，冻结卡的估值输入无从按决策时刻重取"
            )
            continue
        proxy = again.value_proxy.get(sel)
        decision, reason = frozen_mod.decision_from_valuation(
            again.loss_reason, again.level_reached, proxy
        )
        face.recomputed[key] = (
            decision,
            reason,
            proxy,
            again.jc_odds.get(sel),
            again.p_sharp.get(sel),
        )


def _auto_legs(
    conn: sqlite3.Connection,
) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """auto-v2 校准探针的成注腿：``(业务日, 锚)`` → ``{场|玩法: 腿}``。"""
    out: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for bet in bt_store.list_bets(conn, mode=BetMode.PAPER):
        request = str(bet["client_request_id"] or "")
        # 请求键 ``auto-v2:{业务日}:{锚}:cal:{场}:{玩法}``——锚标签自带冒号，从 cal 段切
        head, sep, _tail = request.partition(":cal:")
        engine, _first, day_and_anchor = head.partition(":")
        business_date, colon, anchor = day_and_anchor.partition(":")
        if not sep or engine != probes.AUTO_V2 or not colon or not anchor:
            continue  # 不是 ``auto-v2:{业务日}:{锚}:cal:…`` 形：别的请求键不是探针腿
        legs = out.setdefault((business_date, anchor), {})
        for leg in cast("list[dict[str, Any]]", json.loads(str(bet["legs"] or "[]"))):
            legs[f"{leg['fixture_id']}|{leg['market_code']}"] = {
                "selection_code": leg["selection_code"],
                "odds": leg["locked_odds"],
                "goal_line": leg.get("goal_line"),
            }
    return out


def _occurred(detail: Mapping[str, Any]) -> dict[str, int]:
    """排除账里出现过的原因（``excluded_*`` 且 >0；两侧都只留出现过的键）。"""
    out: dict[str, int] = {}
    for name, value in detail.items():
        if not name.startswith("excluded_") or not isinstance(value, int):
            continue
        if value:
            out[name.removeprefix("excluded_")] = value
    return out


def _cutover_auto(
    conn: sqlite3.Connection, window: _Window, sink: _RecomputeSink
) -> None:
    """策略查询层的 auto-v2 部分：按锚时点重跑候选面与选票（只读运行库，不落注）。"""
    sink.face("strategy_query")  # 窗内面常在：没有锚也出这一层（空）
    legs = _auto_legs(conn)
    started = time.perf_counter()
    rows = au.anchor_run_rows(conn, through_day=window.through_day)
    for row in rows:
        business_date, anchor, engine = (
            str(row["business_date"]),
            str(row["anchor_label"]),
            str(row["strategy"]),
        )
        key = cutover_recompute.key_of("auto", business_date, anchor, engine)
        detail = _object_of(row["detail_json"])
        placed = legs.get((business_date, anchor), {})
        face = sink.face_for("strategy_query", window.holds(business_date))
        face.recorded[key] = {
            "candidates": int(row["candidates"]),
            "excluded": _occurred(detail),
            "legs": placed,
        }
        face.times[key] = str(row["ran_at"])
        if engine != probes.AUTO_V2:
            face.reasons[key] = (
                f"已退役引擎（{engine}）的史行：查询实现已随引擎退役，不可重跑"
            )
            continue
        if detail.get("version_not_live"):
            face.reasons[key] = (
                f"版本闸当时拒单（{row['zero_note']}）：未执行策略查询，"
                + "闸状态无时点记录不可重放"
            )
            continue
        try:
            replay = probes.replay_calibration_probe(
                conn,
                anchor_at=au.anchor_datetime(
                    anchor, datetime.fromisoformat(business_date).replace(tzinfo=au.BJ)
                ),
            )
        except Exception as exc:  # 这一锚重跑出错只点名，不炸整份只读报告
            face.reasons[key] = f"重跑出错（{type(exc).__name__}: {exc}）"[:300]
            continue
        picks = {
            f"{pick.fixture_id}|{pick.market_code}": {
                "selection_code": pick.selection_code,
                "odds": pick.odds,
                "goal_line": pick.goal_line,
            }
            for pick in replay.picks
        }
        face.recomputed[key] = {
            "candidates": replay.candidates,
            "excluded": _occurred(replay.excluded),
            "legs": picks,
        }
        unplaced = sorted(set(picks) - set(placed))
        if unplaced:
            # 成注与否是运行时刻的落注闸（官方性同比对/建注闸）定的，闸因没入账
            face.reasons[key] = (
                f"落注闸在运行时刻判、闸因未入账：选票 {len(picks)} 注里"
                + f" {len(unplaced)} 注没有成注记录（{unplaced[:5]}），不可重放"
            )
    sink.details["strategy_query"] = {
        "anchor_runs": len(rows),
        "seconds": round(time.perf_counter() - started, 1),
    }


def _isolated_recompute_layers(
    conn: sqlite3.Connection,
    settings: Settings,
    store: CorpusStore,
    duck_con: duckdb.DuckDBPyConnection | None,
    work_dir: Path | None,
    window: _Window,
    sink: _RecomputeSink,
) -> None:
    """
    接了语料侧才真算的五层：回测/折账、训练、漏斗估值、策略查询。

    成员取观测窗内的（:class:`_Window`）；窗外的照常重跑但只进参考分布。一层
    整体抛错只把这一层记成具名缺口（带错因）——期末报告是只读的，一层出错
    不该让其余层的对账结果一起没了。
    """
    for gap_name, layer in (
        (
            "backtest",
            lambda: _cutover_backtest(
                conn, settings, store, duck_con, work_dir, window, sink
            ),
        ),
        ("training", lambda: _cutover_training(conn, settings, work_dir, window, sink)),
        ("funnel_valuation", lambda: _cutover_funnel(conn, window, duck_con, sink)),
        ("strategy_query", lambda: _cutover_auto(conn, window, sink)),
    ):
        try:
            layer()
        except Exception as exc:  # 具名留痕，不静默
            sink.gaps.append(
                f"{gap_name}: 这一层重跑出错（{type(exc).__name__}: {exc}）"[:300]
            )


def cutover_recompute_audit(  # noqa: PLR0913 期末报告入口：库/截至日/落盘/装配/重建报告/时钟/临时目录/窗/参考重跑
    conn: sqlite3.Connection,
    *,
    through_day: str,
    out_path: Path | None = None,
    settings: Settings | None = None,
    identity_rebuild: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    work_dir: Path | None = None,
    window_start: str | None = None,
    reference_rerun: bool = False,
) -> cutover_recompute.CutoverReport:
    """
    期末同输入隔离复算（只读；判据见 ``data/cutover_recompute``）。

    ``conn``=运行面库连接（生产走只读 + ``PRAGMA query_only``；测试传临时库）。
    取截至 ``through_day``（北京时已结束）的决策成员逐键重算、与账上的值比，
    同时钉住此刻各输入的版本：键记录的输入版本与之不同即漂移——漂移的键
    一律无法复算并点名输入，重算值留在 ``drifted`` 里给人看两侧。

    成员与各自的重算入口：

    - 基准冻结行（身份/价格/可购状态）：按截止时刻重取；欧赔共识走
      ``baseline_freeze.replay_audit``（按记录的输入/源时钟/原件信封逐封重放）；
    - 冻结决策：拿账上输入重走冻结规则；已购纸面注：``settle.evaluate_bet``
      只投影不落账的结算重投影（池票是另一套引擎，具名）；
    - 回测四层（run 溯源/折账/预测/下注）：最近一次已完成的生产回测，研究库
      备份到临时目录、在副本上走 ``evaluation.backtest.run_backtest`` 同一入口
      整跑（生产侧没有折账行——早于研究库 v13 的 run——记具名缺口）；
    - 训练：各联赛最新生产工件按原截止与配置重训到临时目录，逐值比；
    - 漏斗估值：每行按决策时刻重取赔率与 p_sharp；策略查询：冻结卡由重取的
      估值重走规则、auto-v2 按锚时点重跑候选面与选票（只读，不落注）。

    后三层（回测/训练/漏斗估值/策略查询）的成员取**观测窗内**的
    （:func:`identity_ledger.observation_window_start`——切换当日的次日起；
    ``window_start`` 不给则从语料树的日账推）。窗前的行是切换前的史，不是
    本轮上线面的生产报告：照常重跑但只进 ``out_of_window`` 的参考分布，不比、
    不计不符、不计无法复算、不拦结案。身份面保持累计（无状态全量重建）。
    窗外的生产回测默认不重跑（只列条数），``reference_rerun`` 才整跑一次作参考。

    身份面的隔离全量重建走最近一份 ``identity-recompute`` 报告（``identity_rebuild``
    不给则读语料树里最近的一份）。``settings`` 给了才接研究库/语料侧——不给则
    依赖它们的层在 ``not_recomputed`` 具名。隔离重跑的临时文件（研究库备份、
    重训工件、成员清单 sidecar）落 ``work_dir`` 下的一次性子目录，用完即删
    （缺省=系统临时目录）；生产库与语料树零写入。``out_path`` 给了就把报告
    JSON 落盘。语料桥连接整份审计共用一条——回测重跑那几分钟也一直持有
    （DuckDB 单写锁：持有期内写语料树的定拍开不了库），所以这份审计要避开
    08:10 物化、08:40 gold 重建这类写方定拍跑。
    """
    resolved_now = now or datetime.now(UTC)
    _require_closed_day(through_day, resolved_now)
    started = time.perf_counter()
    store = CorpusStore(settings.corpus_root) if settings is not None else None
    sink = _RecomputeSink()
    duck_con: duckdb.DuckDBPyConnection | None = None
    window = _Window(window_start, through_day, reference_rerun)
    try:
        inputs = _cutover_inputs(conn, store)
        degraded: list[str] = []
        duck_con = _cutover_corpus_conn(settings, degraded)
        rows = baseline_freeze_mod.frozen_rows(conn, through_day=through_day)
        envelope_rows = _cutover_corpus(conn, rows, store, duck_con, degraded)
        eu_audit = baseline_freeze_mod.replay_audit(
            conn, duck_con=duck_con, envelope_rows=envelope_rows
        )
        degraded.extend(
            f"corpus:{_SRCT_ODDS_SILVER}: {reason}" for reason in eu_audit["degraded"]
        )
        replays = {
            (int(item["fixture_id"]), str(item["cutoff_at"])): item
            for item in eu_audit["replays"]
        }
        price, identity, key_inputs = _cutover_baselines(
            conn, rows, replays, envelope_rows
        )
        decision, decision_inputs = _cutover_decisions(conn, through_day)
        key_inputs.update(decision_inputs)
        if identity_rebuild is None and store is not None:
            identity_rebuild = identity_ledger.latest_recompute(store.root)
        window_note = ""
        if settings is not None:
            if window.start is None and store is not None:
                window = _Window(
                    identity_ledger.observation_window_start(store.root),
                    through_day,
                    reference_rerun,
                )
            _isolated_recompute_layers(
                conn,
                settings,
                cast("CorpusStore", store),
                duck_con,
                work_dir,
                window,
                sink,
            )
            if window.start is None:
                window_note = (
                    "window: 观测窗未起算（没有当前版本的日账），窗口内没有可复算的成员"
                )
            elif window.start > through_day:
                window_note = (
                    f"window: 截至日 {through_day} 早于观测窗首日 {window.start}"
                    + "（切换当日单列），窗口内没有可复算的成员"
                )
        gaps = [
            *(_CUTOVER_NOT_BOUND if settings is None else ()),
            *((window_note,) if window_note else ()),
            *_cutover_identity_rebuild(
                identity_rebuild, through_day, identity, degraded
            ),
            *sink.gaps,
        ]
        inputs = sorted([*inputs, *sink.inputs], key=lambda item: item.name)
        key_inputs.update(sink.key_inputs)
        # 输入漂移的键：按当下输入重跑的不是同输入——逐键无法复算并点名漂移的
        # 输入（层内已点名的更具体原因优先）
        current = {item.name: item.version_key for item in inputs}
        drift_reasons = cutover_recompute.reasons_from_drift(
            cutover_recompute.drifted_inputs(key_inputs, current)
        )
        for name, face in sink.faces.items():
            _apply_drift(
                face, drift_reasons, run_level=name in isolated_recompute.MODEL_LAYERS
            )
        report = cutover_recompute.build_report(
            through_day=through_day,
            generated_at=resolved_now.isoformat(timespec="seconds"),
            inputs=inputs,
            layers=[
                identity.layer("identity"),
                price.layer("price"),
                decision.layer("decision"),
                *(face.layer(name) for name, face in sink.faces.items()),
            ],
            key_inputs=key_inputs,
            degraded_inputs=degraded,
            not_recomputed=gaps,
            details={
                **sink.details,
                # 窗内成员按各自决策时刻的判定分布（给人看，不参与判定）
                "by_decision_time": {
                    name: cutover_recompute.tally(face.layer(name), face.times)
                    for name, face in sink.faces.items()
                    if face.times
                },
                # 窗外参考面里最新的不符键样例（合并后新增的行还对不对得上要看这个）
                "out_of_window_mismatches": {
                    name: samples
                    for name, face in sink.out_faces.items()
                    if (samples := _latest_mismatches(name, face))
                },
                "elapsed_seconds": round(time.perf_counter() - started, 1),
                "peak_rss_mb": _peak_rss_mb(),
            },
            window={
                "cutover_day": (
                    identity_ledger.cutover_ledger_day(store.root)
                    if store is not None
                    else None
                ),
                "start": window.start,
                "through_day": through_day,
                "basis": "窗首日=首个当前版本日账业务日的次日（切换当日单列；规格 06）",
            },
            out_of_window={
                **sink.counted_only,
                **{
                    name: cutover_recompute.tally(face.layer(name), face.times)
                    for name, face in sink.out_faces.items()
                    if face.times
                },
            },
        )
    finally:
        if duck_con is not None:
            duck_con.close()
        if store is not None:
            store.close()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str)
            + "\n",
            encoding="utf-8",
        )
    return report


def identity_at(
    *,
    fixture_id: int | None = None,
    jc_match_id: str | None = None,
    at: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    时点身份查询（续修规格 story 6，只读）。

    按 SaleStop 或任意决策时刻查当时有效的链接与该时点可见的报价证据。

    两面并读：研究身份面（官方 MatchCode → sid，按确认生效时刻判 as-of）
    与运行面（fixture → 链四态，as-of 按版本留痕复原）——锚前身份尚未
    确认的场，as-of 读作待核、缺省读作事后确认，两者并列即「当时可得 vs
    事后可知」。报价=该时点可见的体彩 HAD 快照与停售锚前首笔完整在售报价。
    """
    resolved = settings if settings is not None else get_settings()
    # 时刻入口即归一到 UTC 规范形：带 +08:00 偏移的串按字典序比会读错时点资格
    moment = mapping.normalize_instant(at) if at else utc_now_iso()
    conn = connect(resolved.db_path, readonly=True)
    # 研究库尚未建过（从未物化身份面）= 研究面读作空，不炸查询
    rconn = (
        connect(resolved.research_db_path, readonly=True)
        if resolved.research_db_path.exists()
        else None
    )
    try:
        by_jc = fx_store.jingcai_fixture_ids_by_match_id(conn)
        if fixture_id is None and jc_match_id is not None:
            fixture_id = by_jc.get(jc_match_id)
        if jc_match_id is None and fixture_id is not None:
            jc_match_id = next(
                (code for code, fid in by_jc.items() if fid == fixture_id), None
            )
        current = (
            mapping.srct_identity(conn, fixture_id) if fixture_id is not None else None
        )
        as_of = (
            mapping.srct_identity(conn, fixture_id, as_of=moment)
            if fixture_id is not None
            else None
        )
        quotes: dict[str, Any] = {}
        fixture = (
            fx_store.get_fixture(conn, fixture_id) if fixture_id is not None else None
        )
        if fixture is not None and fixture_id is not None:
            kickoff_ms = int(
                datetime.fromisoformat(str(fixture["kickoff_utc"])).timestamp() * 1000
            )
            stop = datetime.fromtimestamp(
                sale_stop_ms(kickoff_ms) / 1000, tz=UTC
            ).isoformat(timespec="seconds")
            quotes = {
                "sale_stop": stop,
                "had_visible_at": {
                    sel: {"odds": value[0], "observed_at": value[1]}
                    for sel, value in fx_store.latest_odds_by_selection_asof(
                        conn, fixture_id, "had", "sporttery", moment
                    ).items()
                },
                "first_full_on_sale_before_stop": (
                    fx_store.first_full_had_quote_at(conn, fixture_id, stop)
                    if moment >= stop
                    else None  # 锚前查询：该证据尚未可知，不倒填
                ),
            }
        return {
            "at": moment,
            "fixture_id": fixture_id,
            "jc_match_id": jc_match_id,
            "research_face": {
                "current": _catalog_identity(rconn, jc_match_id),
                "as_of": _catalog_identity(rconn, jc_match_id, moment),
            },
            "run_face": {
                "current": asdict(current) if current is not None else None,
                "as_of": asdict(as_of) if as_of is not None else None,
                "versions": mapping.link_versions(conn, fixture_id)
                if fixture_id is not None
                else [],
            },
            "quotes": quotes,
        }
    finally:
        if rconn is not None:
            rconn.close()
        conn.close()


def _replay_audit_batch(
    resolved: Settings, *, business_date: str | None, anchor_label: str | None
) -> dict[str, Any]:
    """
    一批（一个业务日，或缩域参数下的全部）的逐条重放：自开自合一套只读连接。

    运行库只读连接钉 ``PRAGMA query_only``，语料桥压到审计档的资源帽（线程 2 /
    内存 1GB——批内只批查当日的 sid，用不满建库档的帽）；批毕全部关闭，内存
    不随批数累积。原件信封按本批 sid 一次扫描取齐。远期行隔离（Silver 批查 +
    原件换算两路）由外层账本合计：汇总体、逐 sid 全量、逐条重放各一份。
    """
    conn = connect(resolved.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    store = CorpusStore(resolved.corpus_root)
    try:
        targets = baseline_freeze_mod.snapshot_rows(
            conn, business_date=business_date, anchor_label=anchor_label
        )
        sids = {
            sid
            for sid in (
                mapping.srct_identity(
                    conn, int(row["fixture_id"]), as_of=str(row["cutoff_at"])
                ).sid
                for row in targets
            )
            if sid
        }
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
        try:
            duck_limits.apply_audit_limits(duck_con)
            # 语料读失败具名（空≠无）：原件扫描那一路的原因并入报告的 degraded
            read_errors: list[str] = []
            with far_rows.isolation_ledger() as isolation:
                report = baseline_freeze_mod.replay_audit(
                    conn,
                    duck_con=duck_con,
                    business_date=business_date,
                    anchor_label=anchor_label,
                    envelope_rows=srct_asof.envelope_rows_lookup(
                        store, duck_con, sids, on_error=read_errors.append
                    ),
                )
            report["degraded"] = [*read_errors, *report["degraded"]]
            report["isolated_far"] = isolation.report()
            report["isolated_far_by_sid"] = dict(isolation.by_sid)
            for replay in report["replays"]:
                sid = replay["sid"]
                replay["isolated_far"] = (
                    isolation.by_sid.get(str(sid), 0) if sid is not None else 0
                )
            return report
        finally:
            duck_con.close()
    finally:
        store.close()
        conn.close()


def baseline_replay_audit(
    *,
    business_date: str | None = None,
    anchor_label: str | None = None,
    settings: Settings | None = None,
    by_day: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """
    冻结基准逐条重放（quant-data-repair 票 01，只读）。

    每条欧赔共识冻结在同一锚的几个输入版本下各算一遍（实际读到的那版 / 当前
    语料按源时钟 / 原件信封逐封），分类汇总见 ``baseline_freeze.replay_audit``。
    原件信封按本次涉及的 sid **一次扫描**取齐（``srct_asof.envelope_rows_lookup``）。
    ``business_date`` / ``anchor_label`` 缩到某个锚；都不给=全部。

    ``by_day=True``：按业务日分批跑完全部冻结行（批清单=
    ``baseline_freeze.snapshot_days``）。一次跑全部要把所有 sid 的信封换算结果
    攒在内存里；分批后每批只持有当日的场、连接批毕即释放，汇总见
    ``baseline_freeze.merge_replay_audit``。``progress`` 逐批收进度文字（缺省进
    日志）。
    """
    resolved = settings if settings is not None else get_settings()
    if not by_day:
        return _replay_audit_batch(
            resolved, business_date=business_date, anchor_label=anchor_label
        )
    tell: Callable[[str], None] = progress or (
        lambda message: logger.info("baseline-replay-audit {}", message)
    )
    conn = connect(resolved.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        days = baseline_freeze_mod.snapshot_days(
            conn, business_date=business_date, anchor_label=anchor_label
        )
    finally:
        conn.close()
    batches: list[tuple[str, dict[str, Any]]] = []
    for index, day in enumerate(days, start=1):
        tell(f"[{index}/{len(days)}] 业务日 {day}：开始")
        report = _replay_audit_batch(
            resolved, business_date=day, anchor_label=anchor_label
        )
        batches.append((day, report))
        isolated = cast("dict[str, object]", report["isolated_far"])
        tell(
            f"[{index}/{len(days)}] 业务日 {day}：重放 {report['total']} 条，"
            + f"隔离远期行 {isolated.get('rows')}，读失败 {len(report['degraded'])}"
        )
    return baseline_freeze_mod.merge_replay_audit(batches)


#: 处置建议（``identity_impact`` 每条事实的 ``disposition``）
DISPOSITION_FOLLOW = "沿用更正"  # 既有机制会按新链重算/重放：不改旧行
DISPOSITION_EXCLUDE = "排除"  # 旧行留指纹不改；从评测/严格样本里排除
DISPOSITION_MANUAL = "人裁"  # 没有自动更正路径：人工逐条裁


def _fact(
    port: str,
    key: str,
    produced_at: str | None,
    identity_version: str,
    disposition: str,
    **detail: object,
) -> dict[str, Any]:
    """一条可能引用了旧链的事实：(读口, 行键, 产生时刻, 所记身份版本, 处置建议)。"""
    return {
        "port": port,
        "key": key,
        "produced_at": produced_at,
        "identity_version": identity_version,
        "disposition": disposition,
        **detail,
    }


#: 每个消费读口一条取数函数：(运行库连接, 研究库连接, 语料树, 终点) → 事实清单。
#: ``research``/``store`` 只有训练折读口用（折账在研究库、成员清单在语料树）
ImpactReader = Callable[
    [sqlite3.Connection, sqlite3.Connection, CorpusStore, mapping.LinkVersionEnd],
    list[dict[str, Any]],
]


def _impact_aliases(conn: sqlite3.Connection, *_unused: object) -> list[dict[str, Any]]:
    """别名行：该场两队的 ``source='srct'`` 别名（映射链产出；表无时间列，取全量）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    fixture = fx_store.get_fixture(conn, end.fixture_id)
    if fixture is None:
        return []
    return [
        _fact(
            "team_aliases",
            f"team_aliases.id={row['id']}",
            None,
            "none",
            DISPOSITION_MANUAL,
            team_id=int(row["team_id"]),
            alias=str(row["alias"]),
        )
        for row in srct_alias_rows_for_teams(
            conn, [int(fixture["home_team_id"]), int(fixture["away_team_id"])]
        )
    ]


def _impact_price_ledger(
    conn: sqlite3.Connection, *_unused: object
) -> list[dict[str, Any]]:
    """报价归属：窗内观测到的价差账行（参考价经身份读口取源T 收盘）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    return [
        _fact(
            "price_deviation_ledger",
            f"price_deviation_ledger.id={row['id']}",
            str(row["observed_at"]),
            "none",
            DISPOSITION_MANUAL,
            selection_code=str(row["selection_code"]),
            reference_bound=row["p_sharp_h"] is not None,
            backfilled=row["reference_backfilled_at"],
        )
        for row in price_ledger.rows_for_fixture_between(
            conn, end.fixture_id, end.confirmed_at, end.ended_at
        )
    ]


def _impact_draw_result(
    conn: sqlite3.Connection, *_unused: object
) -> list[dict[str, Any]]:
    """DrawResult：窗内按源T 落的正式赛果（源T 赛果不冲正，仍在库=要人裁）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    row = rs.get_draw_result(conn, end.fixture_id)
    if row is None or str(row["source"]) != "srct":
        return []
    produced = str(row["first_seen_at"] or row["created_at"])
    if not (end.confirmed_at <= produced < end.ended_at):
        return []
    return [
        _fact(
            "draw_results",
            f"draw_results.fixture_id={end.fixture_id}",
            produced,
            "none",
            DISPOSITION_MANUAL,
            score=f"{row['home_goals']}-{row['away_goals']}",
            void=bool(row["void"]),
        )
    ]


def _impact_baselines(
    conn: sqlite3.Connection, *_unused: object
) -> list[dict[str, Any]]:
    """冻结基准：证据列记了旧 sid 的欧赔共识冻结行（重放审计按记录解释）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    return [
        _fact(
            "market_baseline_snapshots",
            f"{row['business_date']}/{row['anchor_label']}/fixture={end.fixture_id}",
            str(row["cutoff_at"]),
            "recorded",  # 证据列记了当时的 sid 与确认时刻
            DISPOSITION_FOLLOW,
            sid=end.old_sid,
        )
        for row in baseline_freeze_mod.snapshots_for_sids(conn, {end.old_sid})
        if int(row["fixture_id"]) == end.fixture_id
        and end.confirmed_at <= str(row["cutoff_at"]) < end.ended_at
    ]


def _impact_forecasts(
    conn: sqlite3.Connection, *_unused: object
) -> list[dict[str, Any]]:
    """预测：窗内发布的 Forecast（旧预测保留指纹；评测样本里排除）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    return [
        _fact(
            "forecasts",
            f"forecasts.id={row['id']}",
            str(row["issued_at"]),
            "none",
            DISPOSITION_EXCLUDE,
            track=str(row["track"]),
            model_version=str(row["model_version"]),
        )
        for row in forecasts_for_fixture_between(
            conn, end.fixture_id, end.confirmed_at, end.ended_at
        )
    ]


def _impact_frozen(conn: sqlite3.Connection, *_unused: object) -> list[dict[str, Any]]:
    """冻结决策：窗内冻结的决策行（收盘对账/结算按新赛果重算，账不改）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    return [
        _fact(
            "frozen_decisions",
            f"{row['business_date']}/fixture={end.fixture_id}/{row['selection_code']}",
            str(row["as_of"]),
            "none",
            DISPOSITION_FOLLOW,
            decision=str(row["decision"]),
        )
        for row in frozen_mod.frozen_decisions_for_fixture_between(
            conn, end.fixture_id, end.confirmed_at, end.ended_at
        )
    ]


def _impact_bets(conn: sqlite3.Connection, *_unused: object) -> list[dict[str, Any]]:
    """结算/票据：窗内建的、含该场为腿的票据及其结算（按旧链的赛果结算过）。"""
    end = cast("mapping.LinkVersionEnd", _unused[-1])
    return [
        _fact(
            "bets",
            f"bet={row['bet_id']}/leg={row['leg_id']}",
            str(row["created_at"]),
            "none",
            DISPOSITION_MANUAL,
            mode=str(row["mode"]),
            bet_status=str(row["bet_status"]),
            settlement_status=(
                str(row["settlement_status"])
                if row["settlement_status"] is not None
                else None
            ),
        )
        for row in bt_store.bets_for_fixture_between(
            conn, end.fixture_id, end.confirmed_at, end.ended_at
        )
    ]


def _impact_folds(
    _conn: sqlite3.Connection,
    research: sqlite3.Connection,
    store: CorpusStore,
    end: mapping.LinkVersionEnd,
) -> list[dict[str, Any]]:
    """训练/回测产物：成员含旧 sid 这一场的训练折（折不改写；严格回放样本里排除）。"""
    return [
        _fact(
            "backtest_folds",
            f"run={row['run_id']}/{row['competition']}/{row['week_key']}",
            str(row["created_at"]),
            "recorded",  # 成员清单逐场带 sid
            DISPOSITION_EXCLUDE,
            cutoff=row["cutoff"],
            members_sha256=row["members_sha256"],
        )
        for row in bt_mod.folds_with_member(research, store, end.old_sid)
    ]


#: 消费读口清单（读口名=事实的 ``port``，也是 degraded 里的具名前缀）
_IMPACT_READERS: tuple[tuple[str, ImpactReader], ...] = (
    ("team_aliases", _impact_aliases),
    ("price_deviation_ledger", _impact_price_ledger),
    ("draw_results", _impact_draw_result),
    ("market_baseline_snapshots", _impact_baselines),
    ("forecasts", _impact_forecasts),
    ("frozen_decisions", _impact_frozen),
    ("bets", _impact_bets),
    ("backtest_folds", _impact_folds),
)


def _impact_facts(
    conn: sqlite3.Connection,
    research: sqlite3.Connection,
    store: CorpusStore,
    end: mapping.LinkVersionEnd,
) -> tuple[list[dict[str, Any]], list[str]]:
    """
    一条链版本终点名下、旧版本有效窗 ``[confirmed_at, ended_at)`` 内的下游事实。

    逐个消费读口列，只定位不更正。单个读口读失败具名进 degraded（表缺席/
    库缺/清单旁车坏了；条目=``<读口>: <异常>``，场号在编排层汇总时合并计数），
    不拖垮整份清单。
    """
    facts: list[dict[str, Any]] = []
    degraded: list[str] = []
    for port, read in _IMPACT_READERS:
        try:
            facts.extend(read(conn, research, store, end))
        except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
            degraded.append(f"{port}: {type(exc).__name__}: {exc}"[:200])
    facts.sort(key=lambda f: (f["produced_at"] or "", f["port"], f["key"]))
    return facts, degraded


def identity_impact(
    *,
    sid: str | None = None,
    fixture_id: int | None = None,
    official_id: str | None = None,
    recorded_from: str | None = None,
    recorded_to: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    错链已传播的逐条定位（quant-data-repair 票 02；只读，只列不改）。

    对每条被撤回/降级/改指的链版本，在旧版本有效窗 ``[确认时刻, 终点时刻)``
    内逐个消费读口列出可能引用了旧链的事实——别名行、报价归属、冻结基准、
    预测、冻结决策、DrawResult、票据/结算、成员含该场的训练折。每条给
    (读口, 行键, 产生时刻, 所记身份版本, 处置建议)；更正走既有机制
    （源T 赛果重取、收盘对账、重放审计）或人工裁决，本命令不动任何行。

    定位：``sid``（旧版本指向它的全部终点）/ ``fixture_id`` / ``official_id``
    （体彩官方 MatchCode → 竞彩场次）；``--from/--to`` 缩到终点事件记录时刻的
    窗。都不给=全部链版本终点。运行库与研究库都以只读连接打开（研究库不走
    自动迁移的连接入口），折成员经语料树的清单旁车核对。
    """
    resolved = settings if settings is not None else get_settings()
    conn = connect(resolved.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    research = connect(resolved.research_db_path, readonly=True)
    research.execute("PRAGMA query_only=ON")
    store = CorpusStore(resolved.corpus_root)
    degraded: list[str] = []
    try:
        if official_id is not None:
            found = fx_store.find_fixture_by_source_match(conn, "jingcai", official_id)
            if found is None:
                raise ValueError(f"官方 ID {official_id} 没有对应的竞彩场次")
            fixture_id = int(found["id"])
        ends = mapping.link_version_ends(
            conn,
            fixture_id=fixture_id,
            source_match_id=sid,
            recorded_from=recorded_from,
            recorded_to=recorded_to,
        )
        impacts: list[dict[str, Any]] = []
        for end in ends:
            facts, failures = _impact_facts(conn, research, store, end)
            degraded.extend(failures)
            impacts.append(
                {
                    "fixture_id": end.fixture_id,
                    "old_sid": end.old_sid,
                    "confirmed_at": end.confirmed_at,
                    "ended_at": end.ended_at,
                    "kind": end.kind,
                    "reason": end.reason,
                    "new_sid": end.new_sid,
                    "event_id": end.event_id,
                    "counts": dict(Counter(f["port"] for f in facts)),
                    "facts": facts,
                }
            )
        ports = Counter(f["port"] for item in impacts for f in item["facts"])
        # 读失败的具名去重：同一个原因（如研究库缺表）会逐场重复，合并成一条并计数
        failures = Counter(degraded)
        return {
            "generated_at": utc_now_iso(),
            "sid": sid,
            "fixture_id": fixture_id,
            "official_id": official_id,
            "recorded_from": recorded_from,
            "recorded_to": recorded_to,
            "chains": len(impacts),
            "by_kind": dict(Counter(item["kind"] for item in impacts)),
            "facts": sum(ports.values()),
            "by_port": dict(ports),
            "by_disposition": dict(
                Counter(f["disposition"] for item in impacts for f in item["facts"])
            ),
            "degraded": [
                note if count == 1 else f"{note}（{count} 场）"
                for note, count in sorted(failures.items())
            ],
            "impacts": impacts,
        }
    finally:
        store.close()
        research.close()
        conn.close()


def core15_coverage_audit(
    *, skip_raw: bool = False, settings: Settings | None = None
) -> dict[str, Any]:
    """
    15 项赛事硬验收审计（quant-data-repair「15 项赛事硬验收」节，只读）。

    赛历母体（完赛语料 ∪ 归档日页里的非完赛成员）× 源T 赛前欧赔 × 官方 ID
    同场确认，逐键去向见 ``evaluation.core15_coverage``。``skip_raw`` 跳过
    归档日页重解析（只出完赛语料口径，非完赛成员不扫）。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    rconn = connect(resolved.research_db_path, readonly=True)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=True)
    try:
        catalog = jc_srct_identity.catalog_evidence(rconn)
        schedule: list[tuple[str, coverage_reads.ScheduleMember]] = []
        if not skip_raw:
            for page_day, row in coverage_reads.scan_archived_schedule(store):
                schedule.append((page_day, row))
        inputs = core15_coverage.CoverageInputs(
            finished=coverage_reads.load_finished(duck_con),
            light=coverage_reads.load_light_sids(
                duck_con,
                sorted({row.sid for row in catalog.values() if row.sid is not None}),
            ),
            prices=coverage_reads.load_price_clock(duck_con),
            catalog=catalog,
            jc_face=core15_coverage.official_ids_from_catalog(catalog),
            schedule=schedule,
            catalog_built_at=str(
                jc_srct_identity.catalog_state(rconn).get("built_at", "")
            ),
        )
        report = core15_coverage.build_core15_coverage(inputs)
        # 自算 Elo 覆盖缺口（票 04）：完赛语料里有、elo_self 里没有的场逐键入去向
        elo_missing = elo_silver.elo_missing_sids(duck_con)
        elo_by_competition: dict[str, int] = {}
        for _, league in elo_missing:
            elo_by_competition[league] = elo_by_competition.get(league, 0) + 1
        scope_labels = sorted(set(CORPUS_SCOPE_LEAGUES) | set(RAW_LABEL_TO_SCOPE))
        (
            report.light_only_sids,
            report.depth_only_sids,
        ) = coverage_reads.count_schedule_only_sids(duck_con, scope_labels)
        out = report.to_dict(include_gaps=True)
        out["raw_scanned"] = not skip_raw
        out["elo_missing"] = {
            "sids": len(elo_missing),
            "by_competition": dict(sorted(elo_by_competition.items())),
        }
        out["standings_watermark"] = standings_watermark_view(duck_con, inputs.finished)
        return out
    finally:
        duck_con.close()
        store.close()
        rconn.close()


def standings_watermark_view(
    duck_con: duckdb.DuckDBPyConnection, finished: dict[str, coverage_reads.Member]
) -> dict[str, Any]:
    """
    逐联赛积分榜水位（票 04；只读）：应有/现有/仍缺及逐原因。

    应有=完赛语料里 15 项、联赛阶段、已结算的场；现有与原因取运行面派生现态
    （prematch_standings 行与 face_derive_state 的逐格拒入记录）。运行面桥缺席
    （未 ATTACH goalx）如实降级，只报应有数。
    """
    expected = [
        (sid, member.league, member.season)
        for sid, member in sorted(finished.items())
        if member.stage == "league"
    ]
    try:
        have = coverage_reads.standings_sids(duck_con)
        state = coverage_reads.standings_state(duck_con)
    except duckdb.Error as exc:
        return {"degraded": str(exc)[:160], "total": {"expected": len(expected)}}
    return {
        **prematch_standings.standings_watermark(expected, have, state),
        "rebuilt_at": (state or {}).get("rebuilt_at"),
    }


def standings_watermark_report(*, settings: Settings | None = None) -> dict[str, Any]:
    """逐联赛积分榜水位单出一份（票 04；只读）：重算前后各跑一次即得补齐与新缺。"""
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=True)
    try:
        finished = coverage_reads.load_finished(duck_con)
        report = standings_watermark_view(duck_con, finished)
    finally:
        duck_con.close()
        store.close()
    return {"snapshot_at": utc_now_iso(), **report}


def odds_time_audit(
    *,
    min_days: int = coverage_reads.DEFAULT_MIN_DAYS,
    replay: bool = False,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """
    源T 欧赔时点审计（quant-data-repair 票 01/04，只读）。

    Silver 里距开球超过 ``min_days`` 天的事件逐 sid 列出，点名下游暴露面（冻结
    基准行、Gold 特征行与各自数据集版本）。``replay`` 再把这些 sid 的现行 bronze
    信封按当前转换重算一遍（一次 bronze 全文件扫），对照修复前后的远期行数。
    """
    resolved = settings if settings is not None else get_settings()
    conn = connect(resolved.db_path, readonly=True)
    store = CorpusStore(resolved.corpus_root)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    try:
        odds_meta = publications.dataset_meta(
            store, srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET
        )
        gmeta = coverage_reads.gold_meta(store)
        outliers = coverage_reads.silver_outliers(duck_con, min_days=min_days)
        sids = {row.sid for row in outliers}
        kickoffs = coverage_reads.silver_kickoff_ms_by_sid(duck_con, sids)
        digests = cast("dict[str, Any]", gmeta.get("input_digests", {}))
        report = ota_mod.OddsTimeAudit(
            snapshot_at=utc_now_iso(),
            min_days=min_days,
            silver_version=str(odds_meta.get("silver_version", "")),
            silver_built_at=str(odds_meta.get("built_at", "")),
            outliers=outliers,
            downstream={
                "baseline_rows": [
                    dict(row)
                    for row in baseline_freeze_mod.snapshots_for_sids(conn, sids)
                ],
                "gold_rows": coverage_reads.gold_rows_for_sids(duck_con, sids),
                "gold_built_at": gmeta.get("built_at"),
                "gold_odds_input_digest": digests.get(
                    f"{srct.SRCT_PROVIDER}/{srct_odds.ODDS_DATASET}"
                ),
                "not_affected": ["jc_sp_change_event", "jc_hhad_close"],
            },
        )
        if replay and sids:
            report.replay = coverage_reads.replay_outlier(store, sids, kickoffs)
        return report.to_dict()
    finally:
        duck_con.close()
        store.close()
        conn.close()


def ticket_funnel_report(
    *,
    from_ms: int,
    to_ms: int,
    business_date_from: str,
    business_date_to: str,
    settings: Settings | None = None,
    status_overlay: bool = True,
) -> dict[str, Any]:
    """
    整票逐级减量与税后报告（quant-data-repair 票 03，只读）。

    赛果经研究目录的 strict 链接到完赛语料取（官方 ID → sid → 比分）；链不到
    或无比分的票不结算（如实留 open）。纸面与真实票的税后净额分母分开。

    ``status_overlay``：历史 Silver 菜单在归档原文覆盖范围内叠上前向销售证据
    （销售态、过关/单关开关、过关公式）——官方编号经 match_codes 对到运行面
    场次后逐锚回放原文；对不上或原文覆盖不到的 ID 保持未知。关掉即纯源时钟
    口径。报告带原文覆盖面（时间范围与场次数）与叠加耗时。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    rconn = connect(resolved.research_db_path, readonly=True)
    conn = connect(resolved.db_path, readonly=True)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    try:
        # 结算只认竞彩官方终态（整票税后报告规格）：已开奖的数字比分给比分，无效/
        # 取消给 void，未开奖（含赛中截面）不给——这些票留 open，不拿源T 比分顶替
        finals = jc_srct_identity.official_finals(store)
        results: dict[str, ResultFacts] = {}
        for match_id, final in finals.items():
            if final.void:
                results[match_id] = ResultFacts(
                    home_goals=0, away_goals=0, void=True, void_reason=final.status
                )
            elif (
                final.settled
                and final.home_goals is not None
                and final.away_goals is not None
            ):
                results[match_id] = ResultFacts(
                    home_goals=final.home_goals, away_goals=final.away_goals
                )
        linked = jc_srct_identity.catalog_strict_links(rconn)
        kickoff_by_sid = coverage_reads.fixture_kickoff_ms_by_sid(
            duck_con, sorted(set(linked.values()))
        )
        status_of = _forward_status_resolver(conn, resolved)
        started = time.perf_counter()
        funnel = ticket_funnel.build_ticket_funnel(
            duck_con,
            from_ms=from_ms,
            to_ms=to_ms,
            results=results,
            kickoffs={
                match_id: kickoff_by_sid[sid]
                for match_id, sid in linked.items()
                if sid in kickoff_by_sid
            },
            status_of=status_of if status_overlay else None,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        tax = ticket_funnel.after_tax_report(
            conn,
            business_date_from=business_date_from,
            business_date_to=business_date_to,
        )
        return {
            "funnel": funnel.to_dict(),
            "after_tax": tax.to_dict(),
            "results_source": "jc_official_finals",
            "results_settled": sum(1 for r in results.values() if not r.void),
            "results_void": sum(1 for r in results.values() if r.void),
            "status_overlay": status_overlay,
            "funnel_seconds": round(elapsed_ms / 1000, 1),
            "raw_coverage": (
                jc_menu.raw_coverage_summary(conn, resolved.observations_dir)
                if status_overlay
                else None
            ),
        }
    finally:
        duck_con.close()
        conn.close()
        rconn.close()
        store.close()


def _forward_status_resolver(
    conn: sqlite3.Connection, resolved: Settings
) -> ticket_funnel.StatusResolver:
    """前向原文证据解析器：官方编号 → 运行面场次 → 同锚回放菜单（对不上=None）。"""
    by_match_id = fx_store.jingcai_fixture_ids_by_match_id(conn)

    def status_of(match_id: str, anchor_ms: int) -> jc_menu.AnchorMenu | None:
        fixture_id = by_match_id.get(match_id)
        if fixture_id is None:
            return None
        return jc_menu.menu_at_anchor(
            conn, resolved.observations_dir, fixture_id, anchor_ms
        )

    return status_of


def all_history_funnel_report(
    *,
    ledger_path: str | Path,
    settings: Settings | None = None,
    status_overlay: bool = True,
    log_every_seconds: float = 60.0,
) -> dict[str, Any]:
    """
    全历史逐级减量与复审对账（quant-data-repair 票 03 第三批 C5，只读）。

    源时钟口径读 ``jc_sp_change_event``，按销售日年份分批（内存与批大小成正比）；
    销售状态/过关许可只在归档原文覆盖得到的官方 ID 上叠出，其余保持未知。复审
    规则母体按复审原办法取：研究目录 strict 链 + ``day_catalog`` 开球。逐 ID
    台账写 ``ledger_path``（jsonl），报告由调用方落盘。
    """
    resolved = settings if settings is not None else get_settings()
    started = time.perf_counter()
    store = CorpusStore(resolved.corpus_root)
    rconn = connect(resolved.research_db_path, readonly=True)
    conn = connect(resolved.db_path, readonly=True)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    # 全历史是长查询：线程收到 2，内存峰值才压得住（与生产定拍互不挤占）
    duck_con.execute("SET threads=2")
    try:
        finals = jc_srct_identity.official_finals(store)
        results: dict[str, ResultFacts] = {}
        for match_id, final in finals.items():
            if final.void:
                results[match_id] = ResultFacts(
                    home_goals=0, away_goals=0, void=True, void_reason=final.status
                )
            elif (
                final.settled
                and final.home_goals is not None
                and final.away_goals is not None
            ):
                results[match_id] = ResultFacts(
                    home_goals=final.home_goals, away_goals=final.away_goals
                )
        linked = jc_srct_identity.catalog_strict_links(rconn)
        # 我方开球：Silver 自带 + strict 链到完赛语料；复审母体开球：strict 链到日页目录
        kickoff_by_sid = coverage_reads.fixture_kickoff_ms_by_sid(
            duck_con, sorted(set(linked.values()))
        )
        catalog_kickoff = coverage_reads.day_catalog_kickoff_ms_by_sid(
            duck_con, sorted(set(linked.values()))
        )
        review_stops = {
            match_id: sale_stop_ms(catalog_kickoff[sid])
            for match_id, sid in linked.items()
            if sid in catalog_kickoff
        }
        last_log = time.perf_counter()

        def progress(batch: str) -> None:
            nonlocal last_log
            now = time.perf_counter()
            if now - last_log >= log_every_seconds:
                logger.info("全历史漏斗：完成批次 {}", batch)
                last_log = now

        funnel = ticket_funnel.all_history_funnel(
            duck_con,
            results=results,
            kickoffs={
                match_id: kickoff_by_sid[sid]
                for match_id, sid in linked.items()
                if sid in kickoff_by_sid
            },
            status_of=(
                _forward_status_resolver(conn, resolved) if status_overlay else None
            ),
            review_stops=review_stops,
            strict_ids=set(linked),
            progress=progress,
        )
        ledger_path = Path(ledger_path)
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with ledger_path.open("w", encoding="utf-8") as handle:
            for row in funnel.ledger_lines():
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {
            **funnel.to_dict(),
            "ledger_path": str(ledger_path),
            "status_overlay": status_overlay,
            "strict_links_n": len(linked),
            "review_population_without_kickoff_n": len(linked) - len(review_stops),
            "results_source": "jc_official_finals",
            "results_settled": sum(1 for r in results.values() if not r.void),
            "raw_coverage": (
                jc_menu.raw_coverage_summary(conn, resolved.observations_dir)
                if status_overlay
                else None
            ),
            "seconds": round(time.perf_counter() - started, 1),
        }
    finally:
        duck_con.close()
        store.close()
        conn.close()
        rconn.close()


def _catalog_identity(
    rconn: sqlite3.Connection | None, jc_match_id: str | None, as_of: str | None = None
) -> str | None:
    """研究面已确认 sid（库缺席/无官方 ID=None——空≠无，由调用方如实呈现）。"""
    if rconn is None or jc_match_id is None:
        return None
    return jc_srct_identity.catalog_identity(rconn, jc_match_id, as_of=as_of)


def srct_deep_silver_run(
    *,
    force: bool = False,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """Zero-network rebuild of the 8 Source T deep Silver Parquet tables."""
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            if not force and not srct_deep.srct_deep_needs_rebuild(store):
                _record_publication(
                    resolved,
                    publications.SRCT_DEEP_SILVER_DATASET,
                    status=publications.STATUS_BUILT,
                    note="up_to_date",
                    inputs={
                        "mode": "skip",
                        "next_run_at": _next_run(_SRCT_DEEP_SILVER_CRON),
                    },
                    reads=0,
                    new=0,
                )
                return {"mode": "skip", "reason": "up_to_date"}
            report = srct_deep.build_srct_deep_silver(store)
            duck_path = corpus_duckdb.build_corpus_duckdb(store)
            total_rows = (
                report.half_stats_rows
                + report.events_rows
                + report.lineups_rows
                + report.injuries_rows
                + report.ratings_rows
                + report.day_halftime_rows
                + report.odds_entities_rows
                + report.analysis_deep_rows
            )
            _record_publication(
                resolved,
                publications.SRCT_DEEP_SILVER_DATASET,
                status=publications.STATUS_BUILT,
                note="",
                inputs={
                    "mode": "built",
                    "built_at": report.built_at,
                    "duckdb": str(duck_path),
                    "next_run_at": _next_run(_SRCT_DEEP_SILVER_CRON),
                },
                reads=report.sids_scanned,
                new=total_rows,
            )
            return {
                "mode": "built",
                "duckdb": str(duck_path),
                **asdict(report),
            }
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        _record_publication(
            resolved,
            publications.SRCT_DEEP_SILVER_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={"next_run_at": _next_run(_SRCT_DEEP_SILVER_CRON)},
        )
        return {"mode": "deferred", "busy": str(exc)}
    except Exception as exc:
        _record_publication(
            resolved,
            publications.SRCT_DEEP_SILVER_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={"next_run_at": _next_run(_SRCT_DEEP_SILVER_CRON)},
        )
        raise
    finally:
        store.close()


def player_impact_remat_run(
    *,
    lookback_days: int = 90,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """
    Materialize opponent-adjusted ``catalog.srct_player_impact`` outside write locks.

    All DuckDB reads (via lock-free Parquet views) and forward-only residual
    calculations complete before opening a brief ``atomic(catalog_conn)`` upsert.
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            try:
                duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
            except FileNotFoundError:
                _record_publication(
                    resolved,
                    publications.PLAYER_IMPACT_DATASET,
                    status=publications.STATUS_BUILT,
                    note="no_parquet_views",
                    inputs={
                        "mode": "skip",
                        "lookback_days": lookback_days,
                        "next_run_at": _next_run(_PLAYER_IMPACT_REMAT_CRON),
                    },
                    reads=0,
                    new=0,
                )
                return {
                    "mode": "skip",
                    "reason": "no_parquet_views",
                    "matches_processed": 0,
                    "rows_written": 0,
                }
            catalog_conn = connect(resolved.db_path)
            try:
                migrate(catalog_conn)
                res = player_impact.materialize_player_impact(
                    duck_con,
                    catalog_conn,
                    lookback_days=lookback_days,
                )
            finally:
                duck_con.close()
                catalog_conn.close()
            _record_publication(
                resolved,
                publications.PLAYER_IMPACT_DATASET,
                status=publications.STATUS_BUILT,
                note="",
                inputs={
                    "mode": "built",
                    "lookback_days": lookback_days,
                    "materialized_at": res.materialized_at,
                    "source_version": player_impact.SOURCE_VERSION,
                    "next_run_at": _next_run(_PLAYER_IMPACT_REMAT_CRON),
                },
                reads=res.matches_processed,
                new=res.rows_written,
            )
            return {"mode": "built", **asdict(res)}
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        _record_publication(
            resolved,
            publications.PLAYER_IMPACT_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={"next_run_at": _next_run(_PLAYER_IMPACT_REMAT_CRON)},
        )
        return {"mode": "deferred", "busy": str(exc)}
    except Exception as exc:
        _record_publication(
            resolved,
            publications.PLAYER_IMPACT_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={"next_run_at": _next_run(_PLAYER_IMPACT_REMAT_CRON)},
        )
        raise
    finally:
        store.close()


_MORNING_STAGE_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("srct-remat", publications.SRCT_REMAT_DATASET, ()),
    ("srct-deep-silver", publications.SRCT_DEEP_SILVER_DATASET, ("srct-remat",)),
    ("player-impact-remat", publications.PLAYER_IMPACT_DATASET, ("srct-deep-silver",)),
    (
        "identity-reconcile",
        publications.IDENTITY_DATASET,
        ("srct-remat", "srct-deep-silver"),
    ),
    (
        "gold-rebuild",
        publications.GOLD_DATASET,
        (
            "srct-remat",
            "srct-deep-silver",
            "player-impact-remat",
            "identity-reconcile",
        ),
    ),
)


def _stage_deferred_upstream(res: Mapping[str, object]) -> bool:
    """True when a morning build stage deferred, was busy, or degraded."""
    if res.get("busy") or res.get("deferred"):
        return True
    mode = str(res.get("mode") or "")
    return mode in ("deferred", "degraded", "failed")


def _record_morning_deferred(
    resolved: Settings,
    dataset_key: str,
    *,
    note: str,
    next_run: str | None,
    upstream: str | None = None,
) -> None:
    """Record a deferred BuildPublication row for a morning DAG build stage."""
    inputs: dict[str, object] = {"mode": "deferred", "next_run_at": next_run}
    if upstream is not None:
        inputs["upstream"] = upstream
    _record_publication(
        resolved,
        dataset_key,
        status=publications.STATUS_DEFERRED,
        note=note,
        inputs=inputs,
    )


def _morning_stage_runners(
    resolved: Settings,
    *,
    spawn_segments: bool,
    force_deep: bool,
    full_remat: bool,
) -> dict[str, Callable[[], dict[str, object]]]:
    """Build stage callables sharing the caller's held ``silver_build_lock``."""
    return {
        "srct-remat": lambda: srct_remat_run(
            full=full_remat, allow_full=True, lock_held=True, settings=resolved
        ),
        "srct-deep-silver": lambda: srct_deep_silver_run(
            force=force_deep, lock_held=True, settings=resolved
        ),
        "player-impact-remat": lambda: player_impact_remat_run(
            lock_held=True, settings=resolved
        ),
        "identity-reconcile": lambda: identity_reconcile_run(
            lock_held=True, settings=resolved
        ),
        "gold-rebuild": lambda: gold_rebuild(
            settings=resolved, lock_held=True, spawn_segments=spawn_segments
        ),
    }


def _defer_morning_lock_busy(
    resolved: Settings,
    stages: dict[str, dict[str, object]],
    blocked: set[str],
    *,
    lock_busy: str,
    next_run: str | None,
) -> None:
    """Record lock-busy deferral for all five build stages of the morning DAG."""
    note = f"deferred_silver_build_lock_busy: {lock_busy}"
    logger.warning("morning-materialize {}", note)
    for stage_name, dataset_key, _deps in _MORNING_STAGE_SPECS:
        _record_morning_deferred(resolved, dataset_key, note=note, next_run=next_run)
        stages[stage_name] = {"mode": "deferred", "busy": lock_busy}
        blocked.add(stage_name)


def morning_materialize_run(
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    spawn_segments: bool = False,
    force_deep: bool = False,
    full_remat: bool = False,
) -> dict[str, object]:
    """
    Morning 08:05 6-stage sequential materialization DAG under one build lock.

    Order:
    1. ``srct-remat``
    2. ``srct-deep-silver``
    3. ``player-impact-remat``
    4. ``identity-reconcile``
    5. ``gold-rebuild`` (reads fresh deep silver & player impact; no nested pools)
    6. ``identity-observe`` (always runs outside build lock, honestly records state)

    If any upstream stage defers or fails, dependent downstream build stages do
    NOT overwrite on-disk good artifacts; they record ``BuildPublication`` with
    ``status="deferred"`` and ``note="deferred_upstream:<upstream_stage>"``.
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    stages: dict[str, dict[str, object]] = {}
    blocked: set[str] = set()
    deferred_upstream: dict[str, str] = {}
    failed_stages: list[str] = []
    lock_busy: str | None = None
    next_run = _next_run(_MORNING_MATERIALIZE_CRON)
    stage_runners = _morning_stage_runners(
        resolved,
        spawn_segments=spawn_segments,
        force_deep=force_deep,
        full_remat=full_remat,
    )

    try:
        try:
            with srct_remat.silver_build_lock(store):
                for stage_name, dataset_key, deps in _MORNING_STAGE_SPECS:
                    blocking = next((d for d in deps if d in blocked), None)
                    if blocking is not None:
                        note = f"deferred_upstream:{blocking}"
                        logger.warning("morning-materialize {} {}", stage_name, note)
                        _record_morning_deferred(
                            resolved,
                            dataset_key,
                            note=note,
                            next_run=next_run,
                            upstream=blocking,
                        )
                        stages[stage_name] = {
                            "mode": "deferred",
                            "deferred": note,
                            "upstream": blocking,
                        }
                        deferred_upstream[stage_name] = blocking
                        blocked.add(stage_name)
                        continue
                    try:
                        res = stage_runners[stage_name]()
                    except Exception as exc:
                        err = f"{type(exc).__name__}: {exc}"[:200]
                        logger.warning(
                            "morning-materialize {} failed: {}", stage_name, err
                        )
                        stages[stage_name] = {"mode": "failed", "error": err}
                        failed_stages.append(stage_name)
                        blocked.add(stage_name)
                        continue
                    stages[stage_name] = res
                    if _stage_deferred_upstream(res):
                        blocked.add(stage_name)
        except srct_remat.RematLockBusy as exc:
            lock_busy = str(exc)
            _defer_morning_lock_busy(
                resolved, stages, blocked, lock_busy=lock_busy, next_run=next_run
            )
    finally:
        store.close()

    observe: dict[str, object]
    try:
        observe = dict(identity_observe_run(settings=resolved, now=now))
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"[:200]
        logger.warning("morning-materialize identity-observe failed: {}", err)
        failed_stages.append("identity-observe")
        observe = {"mode": "failed", "error": err}
    stages["identity-observe"] = observe

    return {
        "mode": "deferred" if lock_busy or deferred_upstream else "completed",
        "lock_busy": lock_busy,
        "deferred_upstream": deferred_upstream,
        "failed_stages": failed_stages,
        "stages": stages,
        "observe": observe,
    }


def polymarket_shadow_sync(
    *,
    limit: int = 30,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict[str, object]:
    """Read-only public Polymarket soccer directory & L2 top-5 shadow recorder."""
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    linked: dict[str, tuple[int, polymarket.MarketOutcome | None]] = {}
    try:
        with task_conn() as conn:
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
) -> dict[str, object]:
    """Supplemental FotMob expected lineup/injury/xG fetch + zero-network Silver."""
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    sid_map: dict[str, str] = {}
    try:
        with task_conn() as conn:
            sid_map = mapping.confirmed_external_links(
                conn, "fotmob", at=datetime.now(UTC)
            )
    except sqlite3.Error as exc:
        logger.warning("fotmob link lookup degraded: {}", exc)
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
            fetch_stats = fotmob.collect_match_details(
                store,
                resolved,
                run_client,
                sorted(sid_map),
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
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    now = datetime.now(UTC)
    end = now + timedelta(hours=horizon_hours)
    requests: list[tuple[str, str, str]] = []
    try:
        with task_conn() as conn:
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


def core_backup(
    settings: Settings | None = None, *, force: bool = False
) -> dict[str, object]:
    """Daily post-market ``core`` tier hot backup (D-6; covers active legacy DB)."""
    resolved = settings or get_settings()
    layout = StorageLayout.from_settings(resolved)

    def _alert_on_failure(title: str, message: str) -> None:
        event = ops_alerts.emit_alert(
            resolved,
            fingerprint=f"core_backup:{title}",
            title=f"GoalX 核心热备失败: {title}",
            body=message,
            severity="critical",
        )
        if event.macos_delivery != "sent" and event.email_delivery != "sent":
            logger.warning(
                "core_backup failure alert not delivered (macos={}, email={})",
                event.macos_delivery,
                event.email_delivery,
            )

    policy = BackupPolicy(
        max_dir_bytes=resolved.backup_max_dir_bytes,
        min_free_bytes=resolved.backup_min_free_bytes,
        gfs_daily_keep=resolved.backup_gfs_daily_keep,
        gfs_weekly_keep=resolved.backup_gfs_weekly_keep,
    )

    state_root_resolved = layout.state_root.resolve(strict=False)
    legacy_ops = (
        resolved.db_path
        if resolved.db_path.parent.resolve(strict=False) == state_root_resolved
        else layout.state_root / "goalx.db"
    )
    legacy_research = (
        resolved.research_db_path
        if resolved.research_db_path.parent.resolve(strict=False) == state_root_resolved
        else layout.state_root / "goalx-research.db"
    )
    missing = [dom for dom in CORE_BACKUP_DOMAINS if not layout.db_path(dom).is_file()]
    use_legacy = legacy_ops.is_file() and (
        len(missing) == len(CORE_BACKUP_DOMAINS)
        or legacy_ops.stat().st_mtime > layout.workstation_db_path.stat().st_mtime
    )
    if use_legacy:
        return backup_legacy_active_dbs(
            legacy_ops,
            legacy_research if legacy_research.is_file() else None,
            backup_dir=layout.resolved_backup_dir,
            lock_path=layout.runtime_dir / ".backup.lock",
            policy=policy,
            force=force,
            on_failure_alert=_alert_on_failure,
        )

    # Only skip cleanly before cutover when NEITHER core DB nor legacy DB exists.
    # A single missing RPO=0 core DB MUST fail closed and alert!
    if len(missing) == len(CORE_BACKUP_DOMAINS):
        return {
            "status": "skipped_unmigrated",
            "state_root": str(layout.state_root),
            "missing_dbs": list(missing),
        }

    return backup_workstation(
        layout,
        profile="core",
        env_enabled_dbs=resolved.backup_enabled_dbs,
        policy=policy,
        force=force,
        on_failure_alert=_alert_on_failure,
    )


def pricing_confirm(
    *,
    ledger_path: Path | None = None,
    out_path: Path | None = None,
    limit: int | None = None,
    settings: Settings | None = None,
    source_clock_research: bool = False,
) -> dict[str, Any]:
    """Report single-grade pricing diagnostics, never economic promotion."""
    from goalx_backend.data.research_ledger import ledger  # noqa: PLC0415
    from goalx_backend.evaluation import corpus_pricing_confirmation  # noqa: PLC0415

    access = None
    if ledger_path is not None:
        with ledger(ledger_path, readonly=True) as store:
            access = store.access()
    resolved = settings if settings is not None else get_settings()
    db_path = corpus_duckdb.corpus_duckdb_path(resolved.corpus_root)
    duck_con = (
        duckdb.connect(str(db_path), read_only=True)
        if access and access.matches and db_path.is_file()
        else None
    )
    if duck_con is not None:
        duck_limits.apply_build_limits(duck_con)
    try:
        report = corpus_pricing_confirmation.run_corpus_pricing_confirmation(
            duck_con,
            access=access,
            research_db_path=resolved.research_db_path,
            limit=limit,
            evidence_grade=(
                corpus_pricing_confirmation.EvidenceGrade.SOURCE
                if source_clock_research
                else corpus_pricing_confirmation.EvidenceGrade.STRICT
            ),
        )
    finally:
        if duck_con is not None:
            duck_con.close()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return report
