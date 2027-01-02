"""Quant evaluation, baseline freeze, governance, and reporting tasks."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

import duckdb
import httpx
from loguru import logger

from goalx_backend.betting import decision, probes
from goalx_backend.betting import frozen as frozen_mod
from goalx_backend.betting.funnel import (
    funnel_liveness,
    record_funnel_day,
)
from goalx_backend.betting.settle import run_settlement
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    duck_limits,
    gold_reader,
    jc_menu,
    jc_srct_identity,
    mapping,
    prematch_standings,
    publications,
    quote_evidence,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    coverage_reads,
    elo_silver,
    lottery_gov,
    srct,
    srct_asof,
    srct_odds,
)
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES, RAW_LABEL_TO_SCOPE
from goalx_backend.data.quote_evidence import (
    bind_quote_reads,
)
from goalx_backend.db import (
    atomic,
    connect,
    migrate,
    utc_now_iso,
)
from goalx_backend.evaluation import (
    anchor_sentinel,
    contraction,
    core15_coverage,
    edge_scan,
    h8_drift,
    jc_overround,
    league_mix,
    lessons,
    monthly_read,
    rag,
    shadow,
    ticket_funnel,
    weekly_agent,
)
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
from goalx_backend.llm.m3_report import m3_protocol_report
from goalx_backend.llm.review import enqueue_post_settle
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.dc_model import TIER1_COMPETITIONS, train_competition
from goalx_backend.modelling.forecast import (
    CanonicalSnapshot,
    freeze_canonical_valuations,
    generate_forecasts,
    record_coverage,
)
from goalx_backend.settlement import ResultFacts
from goalx_backend.tasks._shared import (
    _SRCT_ODDS_SILVER,
    corpus_anchor,
    pkg_attr,
    task_conn,
)


def weekly_train(
    competitions: tuple[str, ...] = TIER1_COMPETITIONS,
    *,
    half_life_days: float | None = None,
    n_boot: int | None = None,
) -> dict[str, int]:
    """DC 分池周训练（基准 + bootstrap CI 工件，票 26）；缺省参数取 settings。"""
    settings = pkg_attr("get_settings", get_settings)()
    matches: dict[str, int] = {}
    with pkg_attr("task_conn", task_conn)() as conn:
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
    settings = pkg_attr("get_settings", get_settings)()
    resolved = business_date or fx_store.beijing_business_date()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        corpus_duckdb.reader(settings) as process_con,
    ):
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


def _freeze_canonical_at_anchor(
    conn: sqlite3.Connection,
    *,
    cutoff_at: str,
    settings: Settings | None = None,
) -> dict[str, int]:
    """Freeze pre-SaleStop ``PricingKernel`` canonical valuations at an anchor beat."""
    cut_dt = datetime.fromisoformat(cutoff_at.replace("Z", "+00:00"))
    if cut_dt.tzinfo is None:
        cut_dt = cut_dt.replace(tzinfo=UTC)
    active_settings = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    cal_tag = calibrated.active_calibration_version_tag(
        active_settings.calibration_artifact_path,
        expected_model=calibrated.MODEL,
    )
    stamped_model_version = f"{calibrated.MODEL}@{cal_tag}"
    book = decision.read_book(conn, cut_dt)
    seen: set[int] = set()
    snapshots: list[CanonicalSnapshot] = []
    for (fid, _market, _code), entry in book.items():
        if fid in seen:
            continue
        ref = entry.reference
        if ref is None or ref.kernel is None:
            continue
        stop = entry.value.effective_salestop_utc
        if stop is None or cut_dt > stop.astimezone(UTC):
            continue
        seen.add(fid)
        snapshots.append(
            CanonicalSnapshot(
                fixture_id=fid,
                matrix=ref.kernel.matrix,
                model_version=stamped_model_version,
                ht_source=ref.kernel.ht_source,
                effective_salestop_utc=stop,
            )
        )
    if not snapshots:
        return {"frozen": 0, "duplicates": 0, "skipped_past_salestop": 0}
    with atomic(conn):
        return freeze_canonical_valuations(conn, cutoff_at=cut_dt, snapshots=snapshots)


def baseline_freeze() -> dict[str, int]:
    """
    三锚市场基准冻结（auto-paper 票 01）：读库 as-of 冻结，无采集副作用。

    锚标签取当前北京时之前最近的冻结锚（12:30/16:30/21:00；定拍 cron 在
    锚后 3 分钟）。cutoff 封顶锚+30min 窗——晚到补跑不把补跑时刻当截止，
    锚后 >30min 的价不倒灌该锚。语料缺席降级——欧赔共识走 legacy 行源
    （通常空，eu_absent 计数），JC 面照冻不阻断。
    """
    settings = pkg_attr("get_settings", get_settings)()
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
    with pkg_attr("task_conn", task_conn)() as conn:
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
            canonical_stats = _freeze_canonical_at_anchor(
                conn, cutoff_at=cutoff, settings=settings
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
        "canonical_frozen": canonical_stats["frozen"],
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
    settings = pkg_attr("get_settings", get_settings)()
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path,
            expected_model=calibrated.MODEL,
        )
        if settings.calibration_artifact_path is not None
        else None
    )
    with pkg_attr("task_conn", task_conn)() as conn:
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
                conn,
                run_at=run_at,
                anchor_label=label,
                reads=reads,
                loaded_calibration=loaded_cal,
            )
        finally:
            if duck_con is not None:
                duck_con.close()
    logger.info("auto-v2 anchor: {}", stats)
    return stats


def settlement_sweep(settings: Settings | None = None) -> dict[str, int]:
    """结算批跑（配合开奖导入；paper/live 统一引擎）。"""
    with pkg_attr("task_conn", task_conn)(settings) as conn:
        return run_settlement(conn)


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


def funnel_day() -> dict[str, object]:
    """机会漏斗日拍（票 04+06）：五级分母+轨一估值+冻结决策。"""
    # EU 行源（票 05）：漏斗判定的共识/锚读 corpus（日拍一次短连接）
    moment = datetime.now(UTC).isoformat(timespec="seconds")
    with pkg_attr("task_conn", task_conn)() as conn, corpus_duckdb.reader() as duck_con:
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
    with pkg_attr("task_conn", task_conn)() as conn, corpus_duckdb.reader() as duck_con:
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
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("corpus_anchor", corpus_anchor)() as duck_con,
    ):
        store = (
            CorpusStore(pkg_attr("get_settings", get_settings)().corpus_root)
            if duck_con is not None
            else None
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
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("corpus_anchor", corpus_anchor)() as duck_con,
    ):
        store = CorpusStore(pkg_attr("get_settings", get_settings)().corpus_root)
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
    settings = pkg_attr("get_settings", get_settings)()
    with pkg_attr("task_conn", task_conn)() as conn:
        store = CorpusStore(settings.corpus_root)
        # v4 Ticket 04: SQLite FTS5 active-lesson dedupe (zero ONNX / zero DuckDB).
        active_ids: frozenset[str]
        try:
            active_ids = rag.active_lesson_ids()
        except (lessons.LessonFormatError, OSError, RuntimeError) as exc:
            logger.warning("weekly 语义查重缝降级（教训库不可读）：{}", exc)
            active_ids = frozenset[str]()
        deduper = (
            rag.LessonDeduper(conn=conn, active_ids=active_ids) if active_ids else None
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
            store.close()


def monthly_read_run() -> dict[str, object]:
    """
    月读报告生成器（vision-build 票 04）：八节只读报告 + 票 08 缝落账。

    每月 1 日 09:35 deployment（datasets 注册面 monthly-read；首读
    2026-12-01 部署注册后自然到点）。语料 duck 桥可用即进 ② 节副锚
    （欧共识）读面；缺席如实降级（覆盖率 0，不伪造）。报告落语料树
    reports/monthly/（JSON+MD），人裁定走 CLI——报告不写任何决策状态。
    """
    settings = pkg_attr("get_settings", get_settings)()
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("corpus_anchor", corpus_anchor)() as duck_con,
    ):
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    with pkg_attr("task_conn", task_conn)() as conn:
        return shadow.run_shadow_retrain_beat(
            conn, challenger_models_dir=resolved.shadow_models_dir
        )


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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    iso_year, iso_week = _resolve_week_args(iso_year, iso_week, now)
    conn = pkg_attr("connect", connect)(resolved.db_path)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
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
    conn = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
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
    conn = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    resolved_now = now or datetime.now(UTC)
    beijing = resolved_now.astimezone(fx_store.CST)
    period = f"{beijing.year}Q{(beijing.month - 1) // 3 + 1}"
    conn = pkg_attr("connect", connect)(resolved.db_path)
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
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("corpus_anchor", corpus_anchor)() as anchor,
    ):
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
    with pkg_attr("task_conn", task_conn)() as conn, corpus_duckdb.reader() as duck_con:
        report = m3_protocol_report(
            conn,
            duck_con=duck_con,
            asof_batch=(
                # 请求域 resolver：内部多次样本构建共享青铜扫 memo
                srct_asof.batch_asof_resolver(
                    CorpusStore(pkg_attr("get_settings", get_settings)().corpus_root),
                    duck_con,
                )
                if duck_con is not None
                else None
            ),
        )
        review = enqueue_post_settle(conn)
        record_control_events(conn, pkg_attr("get_settings", get_settings)())
    return {
        "tier_a": report.tier_a.verdict,
        "tier_b": report.tier_b.verdict,
        "paired": report.paired_fused_vs_ml.pairs,
        "post_settle_enqueued": review.enqueued,
    }


def core15_coverage_audit(
    *, skip_raw: bool = False, settings: Settings | None = None
) -> dict[str, Any]:
    """
    15 项赛事硬验收审计（quant-data-repair「15 项赛事硬验收」节，只读）。

    赛历母体（完赛语料 ∪ 归档日页里的非完赛成员）× 源T 赛前欧赔 × 官方 ID
    同场确认，逐键去向见 ``evaluation.core15_coverage``。``skip_raw`` 跳过
    归档日页重解析（只出完赛语料口径，非完赛成员不扫）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    rconn = pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
    try:
        catalog = jc_srct_identity.catalog_evidence(rconn)
        catalog_built_at = str(
            jc_srct_identity.catalog_state(rconn).get("built_at", "")
        )
    finally:
        rconn.close()
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    try:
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
            catalog_built_at=catalog_built_at,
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
    finally:
        duck_con.close()
        store.close()
    face_conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    try:
        out["standings_watermark"] = standings_watermark_view(
            face_conn, inputs.finished
        )
    finally:
        face_conn.close()
    return out


def standings_watermark_view(
    con: duckdb.DuckDBPyConnection | sqlite3.Connection,
    finished: dict[str, coverage_reads.Member],
) -> dict[str, Any]:
    """
    逐联赛积分榜水位（票 04；只读）：应有/现有/仍缺及逐原因。

    支持直接传入标准库只读 ``sqlite3.Connection``（单进程单 libsqlite3）或
    DuckDB 连接，运行面缺表或未挂载时如实降级只报应有数。
    """
    expected = [
        (sid, member.league, member.season)
        for sid, member in sorted(finished.items())
        if member.stage == "league"
    ]
    try:
        have = coverage_reads.standings_sids(con)
        state = coverage_reads.standings_state(con)
    except (duckdb.Error, sqlite3.Error) as exc:
        return {"degraded": str(exc)[:160], "total": {"expected": len(expected)}}
    return {
        **prematch_standings.standings_watermark(expected, have, state),
        "rebuilt_at": (state or {}).get("rebuilt_at"),
    }


def standings_watermark_report(*, settings: Settings | None = None) -> dict[str, Any]:
    """逐联赛积分榜水位单出一份（票 04；只读）：重算前后各跑一次即得补齐与新缺。"""
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    try:
        finished = coverage_reads.load_finished(duck_con)
    finally:
        duck_con.close()
        store.close()
    face_conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    try:
        report = standings_watermark_view(face_conn, finished)
    finally:
        face_conn.close()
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    rconn = pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    started = time.perf_counter()
    store = CorpusStore(resolved.corpus_root)
    rconn = pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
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
