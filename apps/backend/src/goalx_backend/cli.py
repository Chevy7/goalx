"""
goalx 命令行入口：迁移与一次性采集/训练/预测任务。

与 Prefect flows 对应的命令调用 goalx_backend.tasks 的同一实现（证据
契约只有一份）；无 flow 对应的运维命令（回测/校准/报表）直接用
task_conn 壳。日常定时采集走 Prefect deployments；本 CLI 覆盖初始化与
手工补跑：

    uv run python -m goalx_backend.cli migrate
    uv run python -m goalx_backend.cli ingest-jingcai
    uv run python -m goalx_backend.cli reprocess-sporttery
    uv run python -m goalx_backend.cli ingest-odds
    uv run python -m goalx_backend.cli ingest-hist
    uv run python -m goalx_backend.cli settle
    uv run python -m goalx_backend.cli sync-draw-results
    uv run python -m goalx_backend.cli train-models [--bootstrap N]
    uv run python -m goalx_backend.cli forecast [--date YYYY-MM-DD]
    uv run python -m goalx_backend.cli align-report
    uv run python -m goalx_backend.cli accuracy-score
    uv run python -m goalx_backend.cli pool-sync
    uv run python -m goalx_backend.cli understat-sync [--seasons 2021 2022 ...]
    uv run python -m goalx_backend.cli xg-compare --seasons 2022 2023 2024 2025 2026
    uv run python -m goalx_backend.cli srct-collect --date YYYY-MM-DD
    uv run python -m goalx_backend.cli srct-night [--no-window] [--request-cap N]
    uv run python -m goalx_backend.cli srct-night --list
    uv run python -m goalx_backend.cli srct-shift [--no-window] [--request-cap N]
    uv run python -m goalx_backend.cli jc-collect --match-id 1234567 [--match-id …]
    uv run python -m goalx_backend.cli srct-silver
    uv run python -m goalx_backend.cli srct-odds
    uv run python -m goalx_backend.cli srct-gate
    uv run python -m goalx_backend.cli srct-backfill-lineup [--apply] [--sids ID ...]
    uv run python -m goalx_backend.cli archive-538
    uv run python -m goalx_backend.cli gold-build
    uv run python -m goalx_backend.cli edge-scan [--scanner s1] [--face decade]
    uv run python -m goalx_backend.cli version-register --estimator E \
        --calibration C --params P --label L
    uv run python -m goalx_backend.cli version-promote --id 1 --to live-paper \
        --reason "过门放量"
    uv run python -m goalx_backend.cli hypothesis-mark --h-id H4 --to supported \
        --reason "滞后案例率 63.6% 远超门（人裁）"
    uv run python -m goalx_backend.cli contraction-set --level L1 --reason "主钟触发"
    uv run python -m goalx_backend.cli contraction-read
    uv run python -m goalx_backend.cli proposal-register <提案文件>\
      [--proposal-id P-… --h-id H9]
    uv run python -m goalx_backend.cli monthly-read  # 月读报告（vision 票 04）：
    # 八节只读报告落语料树 reports/monthly/；裁定动作走上方人 CLI，报告只读
    uv run python -m goalx_backend.cli shadow-retrain  # 影子重训拍（vision 票 07）：
    # 漂移 PSI/月度兜底→重训独立目录→注册 shadow→同流量双写；永无自动晋升
"""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import duckdb
import httpx
from loguru import logger

from goalx_backend import (
    datasets,
    ops_deploy,
    run_fingerprint,
    storage_backup,
    storage_cutover,
    storage_layout,
    tasks,
    watchdog,
)
from goalx_backend.betting import funnel as fn
from goalx_backend.betting import versioning
from goalx_backend.betting.ledger_audit import audit_ledger
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    close_alignment,
    corpus_duckdb,
    corpus_gate,
    decade_context,
    delay_survival,
    gold_repair,
    identity_ledger,
    identity_repair,
    jc_hhad_gold,
    jc_menu,
    jc_settlement,
    jc_srct_dispositions,
    jc_srct_identity,
    mapping,
    ops_alerts,
    prematch_standings,
    quote_evidence,
    reconcile,
    restore_audit,
    srct_tenure_reconcile,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data import (
    tm_player_identity as tpi,
)
from goalx_backend.data.corpus_store import (
    GOLD_JC_HHAD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.coverage_types import DEFAULT_MIN_DAYS
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    archive538,
    caiguo,
    corpus_diff,
    elo_silver,
    fdhist,
    jc,
    jc_audit,
    jc_backfill,
    jc_silver,
    news_pit,
    openfootball,
    propline,
    sporttery,
    srct,
    srct_asof,
    srct_market,
    srct_odds,
    srct_remat,
    srct_results,
    srct_silver,
    tm_snapshot,
    uniform,
    zucai_official,
)
from goalx_backend.data.ingest import guardian_silver as gs
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.db import (
    atomic,
    connect,
    connect_catalog,
    connect_research,
    migrate,
    migrate_catalog,
    table_exists,
)
from goalx_backend.evaluation import backtest as bt
from goalx_backend.evaluation import (
    baseline,
    contraction,
    edge_scan,
    hypothesis_registry,
    market_lambda,
    menu_baseline,
    quality_gate,
    rag,
    six_axes,
    unlock_report,
    weekly_agent,
)
from goalx_backend.evaluation import bucket_reaudit as bkt
from goalx_backend.evaluation import clv as clv_mod
from goalx_backend.evaluation import clv_decade as clvd
from goalx_backend.evaluation import decade_skill as dsk
from goalx_backend.evaluation import guardrail_report as gr
from goalx_backend.evaluation import haircut as hc
from goalx_backend.evaluation import haircut_decade as hcd
from goalx_backend.evaluation import hhad_replay as hhr
from goalx_backend.evaluation import (
    ledger_digest as ldg,
)
from goalx_backend.evaluation import metrics as ev
from goalx_backend.evaluation import model_layers as mlp
from goalx_backend.evaluation import multiline_bounds as mlb
from goalx_backend.evaluation import news_signal as nsw
from goalx_backend.evaluation import pbo_feasibility as pbo
from goalx_backend.evaluation import price_edge as pe
from goalx_backend.evaluation import signal_attribution as sig
from goalx_backend.evaluation import validation as validation_view
from goalx_backend.evaluation.drift_replay import drift_replay_report
from goalx_backend.evaluation.pool_replay import pool_replay_report
from goalx_backend.evaluation.xg_compare import run_xg_comparison
from goalx_backend.llm import guardian_extract as gx
from goalx_backend.modelling import team_align
from goalx_backend.modelling.calibration import CALIBRATION_KINDS
from goalx_backend.modelling.dc_model import TIER1_COMPETITIONS
from goalx_backend.modelling.fusion import FUSION_MODES
from goalx_backend.modelling.residual_layer import RESIDUAL_MODES
from goalx_backend.morning_check import run_morning_check
from goalx_backend.tasks import (
    all_history_funnel_report,
    baseline_replay_audit,
    clubelo_elo_for_team,
    core15_coverage_audit,
    corpus_anchor,
    corpus_layer_diff,
    draw_results_publish_time_audit,
    jc_silver_next_run_at,
    mapping_audit,
    mapping_sync,
    odds_time_audit,
    six_axes_derive,
    six_axes_report,
    srct_endpoint_census,
    srct_held_classify,
    srct_tenure_coach_replay,
    srct_tenure_silver_rebuild,
    srct_tenure_two_source_report,
    standings_watermark_report,
    task_conn,
    ticket_funnel_report,
    tm_coach_crosscheck,
    tm_coach_report,
)


def _cmd_venues_extract() -> None:
    """Zero-network scan of archived Source T match_detail bronze venue labels."""
    from goalx_backend.data import venues as venues_mod  # noqa: PLC0415
    from goalx_backend.data.corpus_store import CorpusStore  # noqa: PLC0415

    settings = get_settings()
    conn = connect(settings.db_path)
    store = CorpusStore(settings.corpus_root)
    try:
        report = venues_mod.extract_venues_from_srct_archive(store, conn)
        sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    finally:
        store.close()
        conn.close()


def _cmd_migrate() -> None:
    """执行 schema 迁移。"""
    conn = connect(writable_peers=True)
    version = migrate(conn)
    conn.close()
    logger.info("schema at version {}", version)


def _cmd_version_register(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    策略版本注册（vision-build 票 01，人 CLI）：三元组幂等落账。

    estimator/calibration/params 三元组=版本身份（内容寻址标识：dc 工件
    身份 / 校准口径 / auto_strategy 参数指纹）；重复注册同三元组返回同 id。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        # 新建判定在注册前（幂等命中=旧版本；F3：旧版本不得事后补冻结面）
        was_new = (
            versioning.find_version_id(
                conn,
                estimator_version=args.estimator,
                calibration_version=args.calibration,
                params_version=args.params,
            )
            is None
        )
        version_id = versioning.register_version(
            conn,
            estimator_version=args.estimator,
            calibration_version=args.calibration,
            params_version=args.params,
            label=args.label,
        )
        # 票 11 prereg：注册即冻结门指标面（首写恒胜；幂等命中旧版本且无
        # 冻结面=事后补冻结，freeze_gate_spec 拒绝——correctness F3）
        quality_gate.freeze_gate_spec(conn, version_id, newly_registered=was_new)
        state = versioning.current_state(conn, version_id)
        # 幂等命中回显库内首注册 label（correctness F4：三元组=身份，
        # 后到的 --label 不改写既有行，回显不得谎报）
        stored_label = versioning.version_label(conn, version_id)
    finally:
        conn.close()
    payload: dict[str, Any] = {
        "id": version_id,
        "label": stored_label,
        "state": state.value if state is not None else None,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "version registered: id={} label={} state={}",
        payload["id"],
        payload["label"],
        payload["state"],
    )


def _cmd_version_promote(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    策略版本晋升/转移（vision-build 票 01，人 CLI）：写 transitions。

    晋升恒人审——agent 无该写路径；谓词拒绝（跳级/终态复出）fail-loud。
    票 11 硬门：shadow→probe 晋升前查门账（最新门评估须通过记录，
    不过=GateNotPassed 拒绝留痕——门账即证据面，transitions 零写入）。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    target = versioning.StrategyState(args.to)
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        from_state = versioning.current_state(conn, args.id)
        if (
            from_state is versioning.StrategyState.SHADOW
            and target is versioning.StrategyState.PROBE
        ):
            # F6：查门账与落转移同一事务（atomic 嵌套=SAVEPOINT）——check
            # 与 act 之间无窗口，复评翻挂不得溜进已开闸的转移
            with atomic(conn):
                quality_gate.require_gate_pass(conn, args.id)
                versioning.transition_version(
                    conn,
                    args.id,
                    target,
                    actor="human:cli",
                    reason=args.reason,
                )
        else:
            versioning.transition_version(
                conn,
                args.id,
                target,
                actor="human:cli",
                reason=args.reason,
            )
        to_state = versioning.current_state(conn, args.id)
    finally:
        conn.close()
    payload: dict[str, Any] = {
        "id": args.id,
        "from_state": from_state.value if from_state is not None else None,
        "to_state": to_state.value if to_state is not None else None,
        "actor": "human:cli",
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("version transition: {}", payload)


def _cmd_quality_gate_evaluate(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    Challenger 质量门评估（vision-build 票 11，人 CLI）：回放窗校准对比。

    冻结指标（注册时）在十年语料 PIT 回放窗（现代窗留出只读）上评估
    challenger 不劣于 champion 的显著水平；结果落门账（append-only，
    可复算）+ 对比报告落语料树 reports/quality-gate.{json,md}。
    shadow→probe 晋升（version-promote）读门账硬门。settings 注入口只
    服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    conn = connect(resolved.db_path)
    store = CorpusStore(resolved.corpus_root)
    research = connect_research(resolved.research_db_path)
    try:
        migrate(conn)
        champion_version = args.champion_version or versioning.live_version_id(conn)
        evaluation = quality_gate.evaluate_quality_gate(
            research,
            conn,
            challenger_version_id=args.challenger_version,
            champion_run_id=args.champion_run,
            challenger_run_id=args.challenger_run,
            champion_version_id=champion_version,
        )
        json_path, md_path = quality_gate.write_report(store, evaluation)
    finally:
        research.close()
        store.close()
        conn.close()
    payload = quality_gate.evaluation_payload(evaluation)
    payload["files"] = {"json": str(json_path), "md": str(md_path)}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "quality gate: challenger={} passed={} ({})",
        args.challenger_version,
        evaluation.passed,
        evaluation.hang_reason or "过门",
    )


def _cmd_hypothesis_mark(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    假设注册表状态翻转（vision-build 票 02，人 CLI）：终态人审落账。

    终态 supported|refuted 恒人审（agent 不自动定生死）；点亮
    registered→running 亦可。谓词拒绝（终态翻案/非法转移）fail-loud。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    target = hypothesis_registry.HypothesisState(args.to)
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        from_state = hypothesis_registry.current_status(conn, args.h_id)
        if from_state is None:
            raise hypothesis_registry.UnknownHypothesis(
                f"假设未注册: {args.h_id}"
            ) from None
        hypothesis_registry.transition_hypothesis(
            conn,
            args.h_id,
            target,
            actor="human:cli",
            reason=args.reason,
        )
    finally:
        conn.close()
    payload: dict[str, Any] = {
        "h_id": args.h_id,
        "from_state": from_state.value,
        "to_state": target.value,
        "actor": "human:cli",
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("hypothesis transition: {}", payload)


def _cmd_contraction_set(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    收缩级别切换（vision-build 票 08，人 CLI）：写 transitions 留痕。

    级别变更恒人审——agent 无该写路径；谓词拒绝（跳级/自环）fail-loud。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    target = contraction.ContractionLevel(args.level)
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        from_level = contraction.set_level(
            conn,
            target,
            actor="human:cli",
            reason=args.reason,
        )
        to_level = contraction.current_level(conn)
    finally:
        conn.close()
    payload: dict[str, Any] = {
        "from_level": from_level.value,
        "to_level": to_level.value,
        "actor": "human:cli",
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("contraction transition: {}", payload)


def _cmd_contraction_read(*, settings: Settings | None = None) -> None:
    """
    收缩双钟读数（vision-build 票 08）：双钟读数+落账+现级动作面。

    首读口（真数据面）与月读消费面；每次读每钟落一行（观测流水，
    UNIQUE 只防同秒双写——F3 裁定口径）。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        clv, exploration = contraction.record_clock_readings(conn)
        level = contraction.current_level(conn)
    finally:
        conn.close()
    payload: dict[str, Any] = {
        "level": level.value,
        "clv_main": {
            "status": clv.status,
            "fired": clv.fired,
            "n": clv.n,
            "mean": clv.mean,
            "se": clv.se,
        },
        "exploration": {
            "status": exploration.status,
            "fired": exploration.fired,
            "survivors": exploration.survivors,
            "new_findings": exploration.new_findings,
        },
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("contraction clocks: {}", payload)


def _cmd_proposal_register(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    周批提案人审注册（vision-build 票 03，人 CLI）：过审提案 freeze 进注册表。

    两态：缺省 --proposal-id/--h-id=只读清单（人审 checklist + 提案概要，
    零写入）；两旗齐给=把该提案经 register_hypothesis（actor='human:cli'）
    注册冻结。前置哨（无对抗质疑反驳/撞 refuted 库）fail-loud 零写入。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    proposal_file = Path(args.proposal_file)
    if not proposal_file.is_file():
        raise FileNotFoundError(f"提案文件不存在: {proposal_file}")
    beat = weekly_agent.parse_beat_file(proposal_file)
    proposals: list[dict[str, Any]] = cast(
        "list[dict[str, Any]]", beat.get("proposals", [])
    )
    rejected = cast("list[dict[str, Any]]", beat.get("rejected", []))
    if args.proposal_id is None or args.h_id is None:
        payload: dict[str, Any] = {
            "mode": "review",
            "file": str(proposal_file),
            "run_date": beat.get("run_date"),
            "checklist": list(weekly_agent.HUMAN_REVIEW_CHECKLIST),
            "proposals": [
                {
                    "id": str(p.get("id")),
                    "statement": str(p.get("statement")),
                    "ledger_ref": str(p.get("ledger_ref")),
                    "critiqued": bool(str(p.get("critique") or "").strip()),
                }
                for p in proposals
            ],
            "rejected": [
                {"reasons": [str(r) for r in item.get("reasons", [])]}
                for item in rejected
            ],
            "hint": "人审确认 checklist 后：proposal-register <file>"
            + " --proposal-id <id> --h-id <新h_id> [--family <族>] 完成注册",
        }
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return
    if not str(args.h_id).strip():
        raise SystemExit("--h-id 不能为空")
    conn = connect(resolved.db_path)
    try:
        migrate(conn)
        result = weekly_agent.register_from_proposal(
            conn,
            proposal_file,
            proposal_id=str(args.proposal_id),
            h_id=str(args.h_id),
            family=str(args.family) if args.family else None,
        )
    finally:
        conn.close()
    payload = {
        **result,
        "actor": "human:cli",
        "checklist": list(weekly_agent.HUMAN_REVIEW_CHECKLIST),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("proposal registered: {}", payload)


def _cmd_ingest_jingcai() -> None:
    """手动拉一次竞彩快照（与 flow 同一实现：证据落盘 + 入库）。"""
    stats = tasks.jingcai_snapshot()
    logger.info(
        "matches={} snapshots={} dup={}",
        stats.matches,
        stats.snapshots,
        stats.duplicate_snapshots,
    )


def _cmd_reprocess_sporttery() -> None:
    """重解析 sporttery 原始证据重放入库（票 38 存量单固修正，幂等）。"""
    settings = get_settings()
    with task_conn() as conn:
        stats = sporttery.reprocess_observations(conn, settings.observations_dir)
    logger.info(
        "observations={} reparsed={} no_raw={} matches={} snapshots={} dup={}",
        stats.observations,
        stats.reparsed,
        stats.skipped_no_raw,
        stats.matches,
        stats.snapshots,
        stats.duplicate_snapshots,
    )


def _cmd_ingest_odds() -> None:
    """手动拉一次欧赔(走 credit 护栏)。"""
    stats = tasks.eu_odds_snapshot()
    logger.info(
        "events={} snapshots={} credits={} unmatched={}",
        stats.events,
        stats.snapshots,
        stats.credits_used,
        stats.unmatched,
    )


def _cmd_propline_capture() -> None:
    """手动拉一次 PropLine 快照(备用源重启入口，票 06 裁决)。"""
    stats = tasks.propline_capture()
    logger.info(
        "events={} snaps={} dup={} req={} no_books={} unmatched={} avail={}",
        stats.ingest.events,
        stats.ingest.snapshots,
        stats.ingest.duplicate_snapshots,
        stats.requests_used,
        stats.skipped_no_books,
        stats.unmatched,
        stats.unavailable_sports,
    )


def _cmd_ingest_hist() -> None:
    """导入历史底座(六大联赛全季)。"""
    stats = tasks.fd_history_import()
    logger.info(
        "rows={} written={} skipped={} failed_files={}",
        stats.rows,
        stats.written,
        stats.skipped,
        stats.failed_files,
    )


def _cmd_ledger_digest(args: argparse.Namespace) -> None:
    """「当前有效裁决」digest 渲染（edge-iterate 票 03：陈旧门 fail-loud）。"""
    text, problems = ldg.build_digest()
    for problem in problems:
        logger.error("ledger-digest: {}", problem)
    if problems and not args.allow_stale:
        raise SystemExit(
            "ledger-digest: registry 陈旧/指针缺口（上列）——同步 "
            + "docs/plans/edge-ledger-verdicts.json 后重跑，或 --allow-stale 仅看草稿"
        )
    if args.check:
        if not problems:
            logger.info("ledger-digest: 校验通过")
        return
    if problems:
        sys.stdout.write(text + "\n")
        return
    ldg.digest_path().write_text(text, encoding="utf-8")
    logger.info("ledger-digest: {} 条 → {}", text.count("\n| E-"), ldg.digest_path())


def _cmd_audit_ledger() -> None:
    """Read legacy balances and corrections without migration or ledger writes."""
    conn = connect(readonly=True)
    try:
        sys.stdout.write(
            json.dumps(audit_ledger(conn), ensure_ascii=False, indent=2) + "\n"
        )
    finally:
        conn.close()


def _cmd_settle() -> None:
    """手动结算批跑。"""
    logger.info("settlement: {}", tasks.settlement_sweep())


def _cmd_multiline_bounds() -> None:
    """OU 端点敏感性分析 + AH 联合一致性报告（measure-10，B 线可行性）。"""
    with _corpus_handles() as (duck_con, store), task_conn() as conn:
        haircut, source, _n = hc.calibrated_haircut(conn)
        payload = mlb.run_bounds_study(duck_con, store, haircut=haircut)
    logger.info(
        "multiline bounds: {} (haircut={}, source={})",
        payload["conclusion"],
        haircut,
        source,
    )


def _cmd_frozen_reconcile() -> None:
    """手动跑一次冻结对账批跑（measure-01：含已结算行晚到收盘回填）。"""
    logger.info("frozen reconcile: {}", tasks.frozen_reconcile())


def _cmd_funnel_report(args: argparse.Namespace) -> None:
    """机会漏斗日拍（票 04）：记录/重放一日 + 判活（漏斗表最新业务日）。"""
    with tasks.task_conn() as conn:
        report = fn.record_funnel_day(conn, as_of=args.as_of)
        payload: dict[str, Any] = report.as_dict()
        payload["liveness"] = fn.funnel_liveness(conn)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "funnel-report: {} 在售 {}→匹配 {}→时点 {}→估值 {}→资格 {} 流失 {} 判活={}",
        payload["business_date"],
        payload["n_on_sale"],
        payload["n_quote_matched"],
        payload["n_fresh"],
        payload["n_valuation"],
        payload["n_eligible"],
        payload["loss_reasons"],
        payload["liveness"],
    )


def _cmd_freshness_shadow(args: argparse.Namespace) -> None:
    """新鲜度双口径影子日拍（票 08）：五时钟+双结论落库（可回放指定日）。"""
    payload = tasks.freshness_shadow_day(business_date=args.date)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("freshness-shadow: {}", payload["counts"])


def _cmd_sync_draw_results() -> None:
    """手动跑一次赛果自动同步（官方 uniform，与 flow 同一实现；票 44）。"""
    logger.info("draw sync: {}", tasks.draw_results_sync())


def _cmd_official_reconcile() -> None:
    """手动跑一次赛果日终审计（票 44）：源D+openfootball 清单报告。"""
    stats = tasks.official_results_reconcile()
    for source, report in stats.items():
        logger.info("reconcile {}: {}", source, report)
    with task_conn() as conn:
        for source in (caiguo.SOURCE, uniform.SOURCE, openfootball.SOURCE):
            row = reconcile.latest_reconciliation(conn, source)
            if row is None:
                continue
            manual = json.loads(row["pending_manual"])
            for entry in manual:
                logger.warning(
                    "pending manual [{}] {} {} {} ({})",
                    source,
                    entry.get("business_date"),
                    entry.get("code"),
                    entry.get("reason"),
                    entry.get("detail", ""),
                )


def _cmd_train_models(args: argparse.Namespace) -> None:
    """训练五大 DC 模型（基准 + bootstrap 工件落盘）。"""
    matches = tasks.weekly_train(
        tuple(args.competitions),
        half_life_days=args.half_life,
        n_boot=args.bootstrap,
    )
    for competition, n_matches in matches.items():
        logger.info("trained {}: matches={}", competition, n_matches)


def _cmd_forecast(args: argparse.Namespace) -> None:
    """对一个业务日生成 ML Forecast（幂等）。"""
    business_date = args.date or fx_store.beijing_business_date()
    stats = tasks.forecast_daily(business_date)
    logger.info(
        "forecasts for {}: generated={} dup={} skipped={}",
        business_date,
        stats["generated"],
        stats["duplicates"],
        stats["skipped"],
    )


@contextmanager
def _corpus_handles() -> Generator[tuple[duckdb.DuckDBPyConnection, CorpusStore]]:
    """
    回测消费面共享脚手架：corpus.duckdb 只读连接 + 语料树句柄。

    未建桥（corpus.duckdb 不存在）= 运维前置缺失，干净退出而非裸栈
    （correctness F5；引擎级 honest-missing 只覆盖"桥在、视图缺"形态）。
    """
    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    try:
        duck_con = corpus_duckdb.connect(settings)
    except (duckdb.Error, OSError) as exc:
        store.close()
        sys.stderr.write(f"corpus.duckdb 不可用（先跑 gold-build 建桥）: {exc}\n")
        raise SystemExit(2) from exc
    try:
        yield duck_con, store
    finally:
        duck_con.close()
        store.close()


@contextmanager
def _research_conn() -> Generator[sqlite3.Connection]:
    """研究库连接壳（票 07②）：backtest 表读写面，独立于运行面库。"""
    conn = connect_research()
    try:
        yield conn
    finally:
        conn.close()


def _cmd_research_backfill() -> None:
    """
    研究库历史回填（票 07②）：运行面库 backtest 四表一次性搬入研究库。

    保 id、幂等可重跑（研究库已有该 id 即跳过）；SQL 归 evaluation
    包（表归属闸），本入口只做编排。
    """
    settings = get_settings()
    if not settings.db_path.exists():
        raise SystemExit(f"运行面库不存在: {settings.db_path}")
    warm = connect_research(settings.research_db_path)  # 先建研究库 schema
    warm.close()
    ops = connect(settings.db_path)
    try:
        if not table_exists(ops, "backtest_runs"):
            raise SystemExit(
                f"运行面库无 backtest 表（未迁移？）：{settings.db_path}"
                + "——先跑 goalx-backend migrate"
            )
        copied = bt.backfill_research(ops, settings.research_db_path)
    finally:
        ops.close()
    for table, n in copied.items():
        logger.info("research-backfill {}: {} 行", table, n)
    sys.stdout.write(
        json.dumps(
            {"research_db": str(settings.research_db_path), "rows": copied},
            ensure_ascii=False,
        )
        + "\n"
    )
    logger.info(
        "research-backfill 共 {} 行 → {}",
        sum(copied.values()),
        settings.research_db_path,
    )


def _cmd_backtest(args: argparse.Namespace) -> None:
    """跑一次十年回测（gold 消费，walk-forward）+ 指标分层汇总。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        haircut, source, n = hc.calibrated_haircut(conn)
        if args.haircut is not None:
            haircut, source = args.haircut, "cli"
        logger.info("haircut={} (source={}, n={})", haircut, source, n)
        params = bt.BacktestParams(
            competitions=tuple(args.competitions),
            start=args.start,
            end=args.end,
            haircut=haircut,
            parlay2=not args.no_parlay,
            min_train_matches=args.min_train,
            fair_source=args.fair_source,
            markets=tuple(args.markets),
            model=args.model,
            bet_filter=args.bet_filter,
            gbm_tuning=args.gbm_tuning,
            calibration=args.calibration,
            calibration_min_samples=args.calibration_min_samples,
            calibration_window=args.calibration_window,
            fusion=args.fusion,
            fusion_min_samples=args.fusion_min_samples,
            fusion_window=args.fusion_window,
            residual=args.residual,
            residual_min_samples=args.residual_min_samples,
            residual_window=args.residual_window,
        )
        result = bt.run_backtest(
            rconn,
            duck_con,
            store,
            params,
            label=args.label,
            fingerprint_conn=conn,
        )
        ev.compute_run_metrics(rconn, result.run_id)
        logger.info(
            "run={} predictions={} bets={} staked={:.2f} profit={:.2f} roi={:.2%}",
            result.run_id,
            result.predictions,
            result.bets,
            result.staked,
            result.profit,
            result.roi,
        )


def _cmd_baseline_compare() -> None:
    """基准分期质检报告 + psc/avgc 对照新 run(旧 run 保留,票 34)。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        sys.stdout.write(
            json.dumps(
                baseline.baseline_quality_report(conn).model_dump(),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        haircut, _, _ = hc.calibrated_haircut(conn)
        results = baseline.run_baseline_comparison(
            rconn,
            duck_con,
            store,
            bt.BacktestParams(haircut=haircut),
            base_label=f"baseline-{datetime.now(tz=UTC).strftime('%Y%m%d')}",
            fingerprint_conn=conn,
        )
        for source, summary in results.items():
            ev.compute_run_metrics(rconn, int(summary["run_id"]))
            logger.info("baseline {} run={}", source, summary)


def _cmd_unlock_report() -> None:
    """hhad/ttg 解锁判定报告（票 15：真实 AH/OU 线 vs 1X2 反推，十年分 era×联赛）。"""
    with _corpus_handles() as (duck_con, store):
        payload = unlock_report.build_unlock_report(store, duck_con)
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "unlock-report: {} 场 → reports/{}.json/.md（门=报告+用户点头，引擎不动）",
        payload["n_matches"],
        unlock_report.REPORT_BASENAME,
    )


def _cmd_haircut_decade() -> None:
    """Haircut 十年重估（票 17：JC SP×gold era 收盘 + overround 1.129 对照）。"""
    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    duck_con = corpus_duckdb.connect(settings)
    try:
        with task_conn() as conn:
            payload = hcd.calibrate_decade(conn, store, duck_con)
    finally:
        duck_con.close()
        store.close()
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    for row in payload["calibrations"]:
        logger.info(
            "haircut-decade {} = {} (source={}, n={})",
            row["scope"],
            row["haircut"],
            row["source"],
            row["n_samples"],
        )


def _cmd_guardrail_report(args: argparse.Namespace) -> None:
    """护栏十年复验（票 18：触发面+被拦结局，只描述只举证，不改参数）。"""
    with _corpus_handles() as (duck_con, store):
        payload = gr.build_guardrail_report(store, duck_con, haircut=args.haircut)
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "guardrail-report: {} 场 → reports/{}.json/.md（参数变更=用户点头）",
        payload["n_matches_with_fair"],
        gr.REPORT_BASENAME,
    )


def _cmd_decade_skill(args: argparse.Namespace) -> None:
    """十年分时代技能报告（票 19：era×联赛×玩法，预测面+下注面+EV 实现率）。"""
    store = CorpusStore(get_settings().corpus_root)
    try:
        with task_conn() as conn, _research_conn() as rconn:
            payload = dsk.build_decade_skill_report(
                rconn, store, run_id=args.run_id, fingerprint_conn=conn
            )
    finally:
        store.close()
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "decade-skill-report: run={}（{} 预测/{} 注）→ reports/{}.json/.md",
        payload["run_id"],
        payload["n_predictions"],
        payload["n_bets"],
        dsk.REPORT_BASENAME,
    )


def _cmd_clv_decade(args: argparse.Namespace) -> None:
    """CLV 十年仪表盘（票 20：结构校验+早锁价值+线漂移，观察性不回写）。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        payload = clvd.build_clv_decade_report(
            rconn, duck_con, store, run_id=args.run_id, fingerprint_conn=conn
        )
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "clv-decade-report: run={}（{} 腿/had 独立选样 {}）→ reports/{}.json/.md",
        payload["run_id"],
        payload["n_legs"],
        payload["n_unique_had_picks"],
        clvd.REPORT_BASENAME,
    )


def _cmd_book_close_align(args: argparse.Namespace) -> None:
    """
    书商×每场收盘对齐件物化（feature-mining 票 05：研究库面，只建面）。

    直开 corpus.duckdb 只读——不走 ``corpus_duckdb.connect``（那会 ATTACH
    运行面 goalx.db，无运行面库的环境如研究 worktree 跑不了；本命令只
    读语料不碰运行面）。默认增量（水位后零新事件≈零动作），``--full``
    全量重建；``--coverage-only`` 跳物化只出覆盖率账。报告 JSON 落 stdout。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    rconn = connect_research(args.db)
    try:
        report: dict[str, object] = {}
        if not args.coverage_only:
            report = close_alignment.materialize_book_close(
                rconn, duck_con, full=args.full
            )
        account = close_alignment.coverage_account(rconn, duck_con)
        sys.stdout.write(
            json.dumps(
                {"materialize": report, "coverage": account},
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            + "\n"
        )
        logger.info(
            "book-close-align: mode={} rows={} leagues={} min_cell={} meets={}",
            report.get("mode", "coverage-only"),
            report.get("rows", 0),
            len(account["leagues"]),
            account["min_cell"],
            account["meets_threshold"],
        )
    finally:
        duck_con.close()
        rconn.close()


def _cmd_jc_hhad_gold(args: argparse.Namespace) -> None:
    """
    JC hhad gold 接线面物化（hhad-impl I-03）。

    五收盘特征+距停售时长+singleList 旗 → gold/goalx/jc_hhad_close；
    依赖 jc-srct-identity 桥面已在（本 CLI 先跑）。报告 JSON 落 stdout。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    store = CorpusStore(settings.corpus_root)
    db_path = Path(args.db) if args.db else settings.research_db_path
    # connect_research 打开即自动迁移（桥表 DDL 幂等落定——load_bridge_links
    # 只读打开不会迁移；连接本身不被消费，副作用是全部目的）
    rconn = connect_research(str(db_path))
    try:
        report = jc_hhad_gold.build_jc_hhad_gold(
            store,
            duck_con,
            db_path,
            provider=GOLD_PROVIDER,
            dataset=GOLD_JC_HHAD_DATASET,
        )
    finally:
        duck_con.close()
        rconn.close()
    sys.stdout.write(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    )


def _cmd_hhad_replay(args: argparse.Namespace) -> None:
    """
    Hhad 并列臂回放（hhad-impl I-05；prereg=spec §4 冻结件）。

    一读不回头：report 单次落盘（--out），重跑仅限复现门失败且全量重跑。
    依赖 jc-hhad-gold 面已在（gold parquet）。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    store = CorpusStore(settings.corpus_root)
    jc_gold = (
        store.gold_path(GOLD_PROVIDER, GOLD_JC_HHAD_DATASET) / "all" / "data.parquet"
    )
    if not jc_gold.exists():
        raise SystemExit(f"jc hhad gold 面缺席（先跑 jc-hhad-gold）: {jc_gold}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    try:
        report = hhr.run_hhad_replay(duck_con, jc_gold)
    finally:
        duck_con.close()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    logger.info("hhad-replay: report 落盘 {}", out)


def _cmd_jc_srct_identity(args: argparse.Namespace) -> None:
    """
    JC SP↔源T sid 历史身份对齐件物化（feature-mining 票 06：研究库面）。

    **批 5 起 v1 桥冻结退役**（读口已切 ``jc_srct_catalog``——批 5 报告）：
    本命令保留为取证/复现工具，生产不再定拍重建；活性身份面走
    ``srct-identity-reconcile``（目录 v4）。直开 corpus.duckdb 只读（同
    book-close-align）；输入指纹不变=零动作，``--account-only`` 跳物化
    只出按季对齐率账。报告 JSON 落 stdout。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    store = CorpusStore(settings.corpus_root)
    rconn = connect_research(args.db)
    try:
        report: dict[str, object] = {}
        if not args.account_only:
            report = jc_srct_identity.materialize_jc_srct_identity(
                rconn, store, duck_con, force=args.full
            )
        account = jc_srct_identity.alignment_account(rconn)
        sys.stdout.write(
            json.dumps(
                {"materialize": report, "account": account},
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            + "\n"
        )
        logger.info(
            "jc-srct-identity: mode={} total={} linked={} causes={}",
            report.get("mode", "account-only"),
            account["total"],
            account["linked"],
            account["causes"],
        )
    finally:
        duck_con.close()
        rconn.close()


def _cmd_srct_stoploss_report(args: argparse.Namespace) -> None:
    """
    批 0 止损对账报告（srct-identity-repair）：只读，JSON 落 stdout。

    分段=排除名单/解绑状态/错价逐项账（审计冻结后增量单列）/读口守卫
    证明/逐 ID 基线复核/桥面对账。``--baseline`` 不给则跳过分母复核。
    """
    settings = get_settings()
    baseline = Path(args.baseline) if args.baseline else None
    bridge_conn = connect_research(args.bridge_db) if args.bridge_db else None
    conn = connect(settings.db_path)
    try:
        report = identity_repair.stoploss_report(
            conn, baseline_path=baseline, bridge_conn=bridge_conn
        )
    finally:
        conn.close()
        if bridge_conn is not None:
            bridge_conn.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_restore_audit(args: argparse.Namespace) -> None:
    """
    批 4 恢复对账证据件：jc 五玩法/首发/Elo/Understat 四面只读复算。

    恢复（jc-silver/srct-market/elo-build）前后各跑一次即前后差；``--out``
    给则 JSON 落证据路径。
    """
    settings = get_settings()
    report = restore_audit.build_restore_audit(settings)
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload + "\n", encoding="utf-8")
    sys.stdout.write(payload + "\n")


def _cmd_identity_adjudicate(args: argparse.Namespace) -> None:
    """
    批 5 人工裁决通道：``--queue`` 出待裁队列；落账须显式 ``--apply``。

    subject/kind/decision/reason/evidence/decided_by 全量必填（append-only
    账，修订=``--supersedes`` 旧行 id）；``catalog_link`` 与
    ``catalog_orientation`` 裁决随下一次身份面物化入面（指纹触发重建）。
    发布负责人=用户。

    ``--queue`` 带足彩名单序证据（取自运行库，只读）：结算冲突族每条
    ``pool_order``，名单反序且未裁的已链场进 ``direction_candidates``；
    方向裁决被物化拒施的已链行进只读族 ``orientation_conflicts``。
    """
    if args.queue:
        queue = tasks.identity_adjudication_queue(research_db=args.db)
        sys.stdout.write(
            json.dumps(queue, ensure_ascii=False, indent=2, default=str) + "\n"
        )
        return
    rconn = connect_research(args.db)
    try:
        if not args.apply:
            raise SystemExit("落账须显式 --apply（append-only；先 --queue 复核）")
        missing = [
            name
            for name, value in (
                ("--subject", args.subject),
                ("--kind", args.kind),
                ("--decision", args.decision),
                ("--reason", args.reason),
                ("--evidence", args.evidence),
                ("--by", args.by),
            )
            if not value
        ]
        if missing:
            raise SystemExit(f"缺必填参数: {missing}")
        if args.decision == "force_link" and not args.sid:
            raise SystemExit("force_link 须 --sid（无目标 sid=记账 no-op，拒绝落账）")
        try:
            adj_id = jc_srct_identity.record_adjudication(
                rconn,
                subject=args.subject,
                kind=args.kind,
                decision=args.decision,
                sid=args.sid or None,
                reason=args.reason,
                evidence_ref=args.evidence,
                decided_by=args.by,
                supersedes=args.supersedes or None,
            )
        except ValueError as exc:  # 修订链/方向裁决对象的校验：用法错误而非栈
            raise SystemExit(str(exc)) from None
        row = jc_srct_identity.adjudication_row(rconn, adj_id)
        sys.stdout.write(
            json.dumps(row, ensure_ascii=False, indent=2, default=str) + "\n"
        )
    finally:
        rconn.close()


def _cmd_identity_variant(args: argparse.Namespace) -> None:
    """
    手动名变体通道（v10）：JC 名→源T 名持久映射，落账随指纹触发目录重建。

    ``--list`` 全表；落账须显式 ``--apply``（append-only；同名对重复拒绝）。
    消费口=resolver pair_hits 别名展开——同族未来场次自然自动链。
    """
    rconn = connect_research(args.db)
    try:
        if args.list:
            sys.stdout.write(
                json.dumps(
                    jc_srct_identity.manual_variant_rows(rconn),
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
                + "\n"
            )
            return
        if not args.apply:
            raise SystemExit("落账须显式 --apply（append-only；先 --list 复核）")
        missing = [
            name
            for name, value in (
                ("--jc", args.jc),
                ("--srct", args.srct),
                ("--evidence", args.evidence),
                ("--by", args.by),
            )
            if not value
        ]
        if missing:
            raise SystemExit(f"缺必填参数: {missing}")
        try:
            variant_id = jc_srct_identity.record_manual_variant(
                rconn,
                jc_name=args.jc,
                srct_name=args.srct,
                evidence_ref=args.evidence,
                decided_by=args.by,
                note=args.note or None,
            )
        except ValueError as exc:  # 同名对重复/自配对（append-only 纪律）
            raise SystemExit(str(exc)) from exc
        except sqlite3.IntegrityError as exc:  # 并发落同对输掉唯一约束（F5）
            raise SystemExit(
                f"变体对已存在（并发落账）: {args.jc}={args.srct}"
            ) from exc
        sys.stdout.write(
            json.dumps(
                jc_srct_identity.manual_variant_row(rconn, variant_id),
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            + "\n"
        )
    finally:
        rconn.close()


def _cmd_srct_freeze_baseline(args: argparse.Namespace) -> None:
    """
    批 0 冻结：完整桥表三件 + 源 T 维表 + manifest 落证据目录。

    重跑覆盖同名工件（确定性 gzip）；代码版本取 git HEAD（失败=空串）。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    rconn = connect_research(args.bridge_db)
    run_conn = connect(settings.db_path)
    try:
        manifest = identity_repair.freeze_baseline(
            rconn,
            duck_con,
            Path(args.out),
            run_conn=run_conn,
            code_version=run_fingerprint.git_sha(),
            corpus_root=settings.corpus_root,
        )
    finally:
        run_conn.close()
        rconn.close()
        duck_con.close()
    sys.stdout.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_day_catalog(args: argparse.Namespace) -> None:
    """
    批 1：全赛事日页目录 day_catalog 重物化 + duckdb 视图重建。

    raw 日页无 CorpusScope 过滤的轻量比赛全集（1.7M sid/3,435 联赛标签；
    瑞典超 2,623 完整恢复）。报告 JSON 落 stdout。
    """
    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    report = srct_silver.build_day_catalog(store)
    corpus_duckdb.build_corpus_duckdb(store)
    sys.stdout.write(json.dumps(asdict(report), ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "srct-day-catalog: rows={} pages={} leagues_meta={} kick_anom={}",
        report.rows,
        report.day_pages,
        len(report.seasons),
        report.kickoff_anomaly,
    )


def _cmd_srct_identity_reconcile(args: argparse.Namespace) -> None:
    """
    批 1：v2 目录身份面物化 + 对平报告（全官方 ID 按原因对平）。

    ``--baseline`` = 批 0 冻结的逐 ID 底稿（缺省跳过对照段）；``--out``
    给则报告 JSON + 逐 ID 明细 jsonl.gz 落证据目录。运行面一致性段经
    mapping 读口（本命令开运行库只读）。``--league-free-census`` 给则另出
    高风险官方 ID 普查（跨赛事兜底 / 反向探针链 / 重复 sid / strict 比分
    冲突的并集）：逐 ID JSONL 落该路径，按 verdict 与 risks 的计数并入报告
    ``league_free_census`` 键；不给则行为与接入前完全一致。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先跑 srct-day-catalog）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    store = CorpusStore(settings.corpus_root)
    rconn = connect_research(args.db)
    baseline_rows: list[list[object]] = []
    if args.baseline:
        with gzip.open(args.baseline, "rt", encoding="utf-8") as handle:
            baseline_rows = [list(json.loads(line)) for line in handle if line.strip()]
    try:
        run_conn = connect(settings.db_path)
        try:
            build_report = jc_srct_identity.materialize_jc_srct_catalog(
                rconn,
                store,
                duck_con,
                force=args.full,
                uniform_finals=uniform.final_scores(run_conn),
            )
            report = jc_srct_identity.catalog_reconcile_report(
                rconn, baseline_rows=baseline_rows
            )
            report["build"] = build_report
            report["run_face_consistency"] = mapping.jc_identity_consistency(
                run_conn, jc_srct_identity.catalog_face_sids(rconn)
            )
        finally:
            run_conn.close()
        if args.league_free_census:
            census = jc_srct_identity.league_free_census(rconn)
            report["league_free_census"] = jc_srct_identity.league_free_census_summary(
                census
            )
            census_path = Path(args.league_free_census)
            census_path.parent.mkdir(parents=True, exist_ok=True)
            census_path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in census),
                encoding="utf-8",
            )
        payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(payload + "\n", encoding="utf-8")
            detail = out_path.with_name(out_path.name + ".detail.jsonl.gz")
            with gzip.open(detail, "wt", encoding="utf-8") as handle:
                for row in jc_srct_identity.catalog_detail_rows(rconn):
                    handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        sys.stdout.write(payload + "\n")
    finally:
        duck_con.close()
        rconn.close()


@contextmanager
def _open_day_catalog(
    args: argparse.Namespace,
) -> Generator[duckdb.DuckDBPyConnection]:
    """
    只读的源T 日页目录连接（有 ``day_catalog`` 关系）。

    ``--day-catalog-parquet`` 给了用内存视图读该 parquet（不碰语料桥，适合对
    快照库做重放；溢写落系统临时目录，不在语料树里建目录，内存帽收到 1GB）；
    否则开语料桥只读（写方持锁等，限额同其它命令）。
    """
    settings = get_settings()
    if args.day_catalog_parquet:
        parquet = Path(args.day_catalog_parquet)
        if not parquet.exists():
            raise SystemExit(f"day_catalog parquet 不存在: {parquet}")
        with tempfile.TemporaryDirectory(prefix="goalx-srct-") as spill_dir:
            duck_con = duckdb.connect(":memory:")
            try:
                duck_con.read_parquet(str(parquet)).create_view("day_catalog")
                apply_resource_limits(duck_con, Path(spill_dir))
                duck_con.execute("SET memory_limit='1GB'")
                duck_con.execute("SET threads=2")
                yield duck_con
            finally:
                duck_con.close()
        return
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先跑 srct-day-catalog）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    try:
        apply_resource_limits(duck_con, settings.corpus_root / "tmp")
        yield duck_con
    finally:
        duck_con.close()


def _cmd_ops_deploy_macos(args: argparse.Namespace) -> None:
    """D-5：单进程 GoalX macOS LaunchAgent 预检/安装/卸载。"""
    if args.mode in {"install", "uninstall"} and args.load and not args.yes:
        sys.stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "status": "confirmation_required",
                    "mode": args.mode,
                    "message": (
                        "Pass --yes when combining --load with install/uninstall."
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(2)
    settings = get_settings()
    repo_root = Path(__file__).resolve().parents[4]
    web_dist_dir = (
        Path(args.web_dist).expanduser().absolute()
        if args.web_dist
        else settings.web_dist_dir
    )
    cfg = ops_deploy.MacOSDeployConfig(
        repo_root=repo_root,
        # Preserve the venv symlink (do NOT `.resolve()` to the base uv CPython binary,
        # which bypasses `.venv/pyvenv.cfg` and breaks imports under launchd).
        python_executable=Path(sys.executable).absolute(),
        plist_path=Path(args.plist_path).expanduser(),
        log_dir=Path(args.log_dir).expanduser() if args.log_dir else None,
        host=args.host,
        port=args.port,
        db_path=Path(args.db_path) if args.db_path else settings.db_path,
        research_db_path=(
            Path(args.research_db_path)
            if args.research_db_path
            else settings.research_db_path
        ),
        storage_mode=args.storage_mode or settings.storage_mode,
        corpus_root=settings.corpus_root,
        scheduler_only=args.only,
        web_dist_dir=web_dist_dir,
    )
    report = ops_deploy.deploy_macos(cfg, mode=args.mode, load=bool(args.load))
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if not report.get("ok"):
        raise SystemExit(1)


def _cmd_migrate_storage_v2(args: argparse.Namespace) -> None:
    """D-6：停服迁移旧三库至五域三纯净 STRICT SQLite 基线。"""
    settings = get_settings()
    state_root = Path(args.state_root) if args.state_root else settings.state_root
    ops_db = Path(args.db_path) if args.db_path else settings.db_path
    research_db = (
        Path(args.research_db_path)
        if args.research_db_path
        else settings.research_db_path
    )
    corpus_root = Path(args.corpus_root) if args.corpus_root else settings.corpus_root
    checkpoint_db = corpus_root / "checkpoint.db"
    layout = storage_layout.StorageLayout(
        state_root=state_root,
        lake_root=corpus_root,
        backup_dir=settings.backup_dir,
    )
    sources = storage_cutover.LegacySources(
        ops_db_path=ops_db,
        research_db_path=research_db,
        checkpoint_db_path=checkpoint_db,
    )
    repo_root = Path(__file__).resolve().parents[4]
    dry_run = not bool(args.yes)
    try:
        report = storage_cutover.migrate_storage_v2(
            layout,
            sources,
            dry_run=dry_run,
            force=bool(args.force),
            repo_root=repo_root,
        )
    except (
        storage_cutover.StorageMigrationError,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_ops_backup_core(args: argparse.Namespace) -> None:
    """D-6：执行 SQLite Online Backup API + SHA-256 + GFS 热备。"""
    settings = get_settings()
    state_root = Path(args.state_root) if args.state_root else settings.state_root
    layout = storage_layout.StorageLayout(
        state_root=state_root,
        lake_root=settings.corpus_root,
        backup_dir=Path(args.dest) if args.dest else settings.backup_dir,
    )
    policy = storage_backup.BackupPolicy(
        max_dir_bytes=(
            int(args.max_dir_bytes)
            if args.max_dir_bytes is not None
            else settings.backup_max_dir_bytes
        ),
        min_free_bytes=(
            int(args.min_free_bytes)
            if args.min_free_bytes is not None
            else settings.backup_min_free_bytes
        ),
        gfs_daily_keep=settings.backup_gfs_daily_keep,
        gfs_weekly_keep=settings.backup_gfs_weekly_keep,
    )
    try:
        dbs = [args.dbs] if args.dbs is not None else None
        receipt = storage_backup.backup_workstation(
            layout,
            profile=args.profile,
            dbs=dbs,
            env_enabled_dbs=settings.backup_enabled_dbs,
            backup_dir=Path(args.dest) if args.dest else None,
            policy=policy,
            force=bool(args.force),
        )
    except (storage_backup.BackupError, OSError, sqlite3.Error, ValueError) as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")


def _cmd_ops_restore_core(args: argparse.Namespace) -> None:
    """D-6：校验并安全恢复热备归档（活跃写锁 fail-closed 拒写）。"""
    settings = get_settings()
    state_root = Path(args.state_root) if args.state_root else settings.state_root
    layout = storage_layout.StorageLayout(
        state_root=state_root,
        lake_root=settings.corpus_root,
        backup_dir=settings.backup_dir,
    )
    repo_root = Path(__file__).resolve().parents[4]
    try:
        dbs = [args.dbs] if args.dbs is not None else None
        receipt = storage_backup.restore_workstation(
            Path(args.archive),
            layout,
            dbs=dbs,
            repo_root=repo_root,
            legacy_ops_path=(
                (state_root / "goalx.db") if args.state_root else settings.db_path
            ),
            legacy_research_path=(
                (state_root / "goalx-research.db")
                if args.state_root
                else settings.research_db_path
            ),
        )
    except (storage_backup.BackupError, OSError, sqlite3.Error, ValueError) as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")


def _cmd_ops_verify_backup(args: argparse.Namespace) -> None:
    """D-6：校验备份归档（.sha256 + integrity_check + logical hash）或单库。"""
    try:
        if args.archive:
            report = storage_backup.verify_backup_archive(Path(args.archive))
        elif args.database:
            report = storage_backup.inspect_sqlite(Path(args.database)).to_dict()
            report["ok"] = True
        else:
            raise storage_backup.BackupConfigError(
                "Specify either --archive or --database"
            )
    except (storage_backup.BackupError, OSError, sqlite3.Error, ValueError) as exc:
        sys.stdout.write(
            json.dumps(
                {"ok": False, "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_ops_relocate_rag_embeddings(args: argparse.Namespace) -> None:
    """Stop-service low-peak spool relocation of rag_embeddings to catalog.sqlite."""
    settings = get_settings()
    state_root = Path(args.state_root) if args.state_root else settings.state_root
    layout = storage_layout.StorageLayout(
        state_root=state_root,
        lake_root=settings.corpus_root,
        backup_dir=settings.backup_dir,
    )
    repo_root = Path(__file__).resolve().parents[4]
    dry_run = not bool(args.yes)
    try:
        report = storage_cutover.relocate_rag_embeddings(
            layout,
            dry_run=dry_run,
            repo_root=repo_root,
        )
    except (
        storage_cutover.StorageMigrationError,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from exc
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_ops(args: argparse.Namespace) -> None:
    """Dispatch ``ops`` subcommands explicitly."""
    handlers = {
        "deploy-macos": _cmd_ops_deploy_macos,
        "migrate-storage-v2": _cmd_migrate_storage_v2,
        "relocate-rag-embeddings": _cmd_ops_relocate_rag_embeddings,
        "backup-core": _cmd_ops_backup_core,
        "restore-core": _cmd_ops_restore_core,
        "verify-backup": _cmd_ops_verify_backup,
    }
    handler = handlers.get(str(args.ops_command))
    if handler is None:
        raise SystemExit(f"Unknown ops subcommand: {args.ops_command}")
    handler(args)


def _add_migrate_storage_v2_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state-root", default=None)
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--research-db-path", default=None)
    parser.add_argument("--corpus-root", default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅检查并输出迁移计划")
    mode.add_argument("--yes", action="store_true", help="确认停服执行迁移")
    parser.add_argument("--force", action="store_true", help="允许覆写已有 v2 目标库")


def _cmd_ops_alert_check(args: argparse.Namespace) -> None:
    """W0-2：常开单机健康巡检与双通道去重告警。"""
    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    with task_conn() as conn:
        try:
            report = ops_alerts.run_ops_alert_check(
                conn,
                store,
                settings,
                anchor_coverage=args.anchor_coverage,
                dry_run=bool(args.dry_run),
            )
        finally:
            store.close()
    if args.as_json:
        sys.stdout.write(
            json.dumps(asdict(report), ensure_ascii=False, indent=2) + "\n"
        )
        return
    sys.stdout.write(
        " ".join(
            (
                "ops-alert-check",
                f"checked_at={report.checked_at}",
                f"findings={len(report.findings)}",
                f"dispatched={len(report.dispatched)}",
                f"suppressed={len(report.suppressed_cooldown)}",
                f"dry_run={report.dry_run}\n",
            )
        )
    )


def _cmd_srct_identity_dispositions(args: argparse.Namespace) -> None:
    """
    票 02 第三批：研究目录非 strict 官方 ID 逐项处置 + 15 项阶段归属复核（只读）。

    ``--db`` 研究库以只读打开（不迁移、不写）；源T 侧证据见 ``_open_day_catalog``；
    官方终态取自竞彩 bronze（``--corpus-root``），``--no-official`` 跳过。
    ``--out`` JSONL 一行一 ID；``--phase-review`` 给则另出阶段复核 JSONL；
    ``--summary`` 给则计数落 JSON，计数恒出 stdout。
    """
    settings = get_settings()
    rconn = connect(args.db, readonly=True)
    rconn.execute("PRAGMA query_only=ON")
    try:
        with _open_day_catalog(args) as duck_con:
            finals = (
                None
                if args.no_official
                else jc_srct_identity.official_finals(
                    CorpusStore(
                        Path(args.corpus_root)
                        if args.corpus_root
                        else settings.corpus_root
                    )
                )
            )
            rows = jc_srct_dispositions.catalog_dispositions(
                rconn, duck_con, finals=finals, as_of=args.as_of or None
            )
            phases = (
                jc_srct_dispositions.phase_review(rconn, duck_con, finals=finals)
                if args.phase_review
                else []
            )
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                "".join(
                    json.dumps(row.as_dict(), ensure_ascii=False) + "\n" for row in rows
                ),
                encoding="utf-8",
            )
        if args.phase_review:
            phase_path = Path(args.phase_review)
            phase_path.parent.mkdir(parents=True, exist_ok=True)
            phase_path.write_text(
                "".join(
                    json.dumps(row.as_dict(), ensure_ascii=False) + "\n"
                    for row in phases
                ),
                encoding="utf-8",
            )
        summary: dict[str, object] = {
            "face": jc_srct_identity.catalog_state(rconn),
            "non_strict": len(rows),
            "dispositions": jc_srct_dispositions.disposition_counts(rows),
        }
        if args.phase_review:
            summary["phase_review"] = jc_srct_dispositions.phase_review_counts(phases)
        payload = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
        if args.summary:
            summary_path = Path(args.summary)
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            summary_path.write_text(payload + "\n", encoding="utf-8")
        sys.stdout.write(payload + "\n")
    finally:
        rconn.close()


def _cmd_propline_verify_bind(args: argparse.Namespace) -> None:
    """
    批 1：PropLine 事件双侧重验 + 显式绑定（dry-run 缺省，``--apply`` 落库）。

    证据=归档 raw（data/observations/propline）事件身份 × fixture 全源
    别名（批 0 排除生效）× 开球窗三关；不过即退出非零。绑定审计落
    propline_verified_binds；identity_exclusions 不动（自动 join 仍禁）。
    """
    settings = get_settings()
    conn = connect(settings.db_path, writable_peers=True)
    try:
        evidence = propline.verify_event_pair(
            conn,
            int(args.fixture),
            str(args.event),
            raw_root=settings.observations_dir,
        )
        sys.stdout.write(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        if not evidence["passed"]:
            raise SystemExit("双侧重验未通过（见上方 checks），不绑定")
        if args.apply:
            event = evidence["event"]
            propline.bind_verified(
                conn,
                int(args.fixture),
                str(args.event),
                str(event["sport_key"]) if event else "",
                evidence,
                raw_root=settings.observations_dir,
                reviewer=args.by,
                reference=args.evidence,
            )
            logger.info(
                "propline-verify-bind: fixture={} event={} 已显式绑定",
                args.fixture,
                args.event,
            )
    finally:
        conn.close()


def _cmd_propline_backfill_verified(args: argparse.Namespace) -> None:
    """
    批 3：已验证绑定的归档事件回填入哨兵面（683467 承接）。

    前置=propline_verified_binds 有行且 fixtures 当前绑定一致（bind_verified
    产物）；v70 已把 (722, propline:pinnacle) 收窄为行级隔离（写口重开）。
    零网络：逐观测重读归档 raw 抽取绑定事件价，``--apply`` 才落库；
    回填后哨兵第二源腿（propline_pinnacle_closing_triplet）由错价隔离集
    外的新行供数。
    """
    settings = get_settings()
    conn = connect(settings.db_path, writable_peers=True)
    try:
        report = propline.backfill_verified_binds(
            conn, raw_root=settings.observations_dir, apply=args.apply
        )
        # 承接验证（回填态）：哨兵第二源腿读数——错价行级隔离集外的行供数
        if args.apply:
            for bind in report["binds"]:
                if not bind["binding_current"] or not bind["events"]:
                    continue
                fixture = fx_store.get_fixture(conn, bind["fixture_id"])
                if fixture is None:
                    continue
                bind["sentinel_triplet_after"] = (
                    quote_evidence.propline_pinnacle_closing_triplet(
                        conn,
                        bind["fixture_id"],
                        str(fixture["kickoff_utc"]),
                        raw_root=settings.observations_dir,
                    )
                )
    finally:
        conn.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_settlement_audit(args: argparse.Namespace) -> None:
    """
    批 2：JC 终态与官方结算四节证据（170/88/24/23，纯读）。

    ``--baseline``=批 0 冻结底稿（88 另表段依赖）；``--out`` 给则 JSON
    落证据目录。验收判读（非零退出）：170 复现口径差、双挂 spec 钉
    sid 1130588 非 void_resale、基线 88 缺失。
    """
    settings = get_settings()
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先跑 srct-day-catalog）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
    store = CorpusStore(settings.corpus_root)
    rconn = connect_research(args.db)
    run_conn = connect(settings.db_path)
    baseline_rows = (
        jc_settlement.load_baseline_rows(args.baseline) if args.baseline else []
    )
    try:
        report = jc_settlement.settlement_audit_report(
            run_conn, rconn, store, duck_con, baseline_rows=baseline_rows
        )
        report["audit_version"] = "settlement_audit_batch2_v1"
        payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(payload + "\n", encoding="utf-8")
        sys.stdout.write(payload + "\n")
        problems: list[str] = []
        finalize = report["finalize_conflicts"]
        # 闸语义（correctness F2）：缺佐证族自洽（缺组合==窗内==in_play 数）+
        # 去向族白名单 + 分解完备（各族之和==总冲突）。已结算真冲突合法存在
        # （settled_conflict_review），不与 170 复现口径互斥。
        in_play_n = finalize["dispositions"].get("in_play_snapshot", 0)
        if not (
            in_play_n
            == finalize["conflicts_missing_settlement"]
            == finalize["conflicts_within_120min"]
        ):
            problems.append(
                "170 复现口径失守：in_play={} missing={} within_120={}".format(
                    in_play_n,
                    finalize["conflicts_missing_settlement"],
                    finalize["conflicts_within_120min"],
                )
            )
        unknown = set(finalize["dispositions"]) - jc_settlement.KNOWN_DISPOSITIONS
        if unknown:
            problems.append(f"170 段出现未知去向族：{sorted(unknown)}")
        if sum(finalize["dispositions"].values()) != finalize["conflicts"]:
            problems.append("170 段去向分解不完备（族和≠冲突数）")
        pin = cast("dict[str, str]", report["dual_claims"].get("pin_check") or {})
        if pin and pin.get("got") != pin.get("expect"):
            problems.append(f"双挂 spec 钉失守：{pin}")
        baseline_n = report["bridge_conflicts"]["baseline_conflicts"]
        if baseline_rows and baseline_n != jc_settlement.BASELINE_CONFLICT_COUNT:
            problems.append(f"基线 88 例缺失：{baseline_n}")
        if problems:
            raise SystemExit("settlement-audit 验收判读未过：\n" + "\n".join(problems))
    finally:
        duck_con.close()
        rconn.close()
        run_conn.close()


def _cmd_zucai_goals4_heal(args: argparse.Namespace) -> None:
    """
    批 2：GOALS4 错键 22 期 game=94 原证核验 + 治愈/隔离（dry-run 缺省）。

    ``--evidence-dir`` 原证 JSON 归档；``--apply`` 才落库（验证过的重落
    jqc 键、失败的隔离登记）。网络态失败不隔离留重跑；候选集动态推导
    （治愈后再跑=空集）。
    """
    settings = get_settings()
    conn = connect(settings.db_path, writable_peers=True)
    try:
        with httpx.Client() as client:
            result = zucai_official.heal_goals4_wrong_keys(
                conn,
                settings,
                client,
                evidence_dir=Path(args.evidence_dir) if args.evidence_dir else None,
                apply=args.apply,
            )
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        if result["failed"]:
            raise SystemExit("goals4-heal 存在网络态失败期（不隔离，重跑治愈）")
    finally:
        conn.close()


def _cmd_news_signal(args: argparse.Namespace) -> None:
    """事件信号 PIT 回放（票 05：事件×残差×price-in，观察性）。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        payload = nsw.build_news_signal_report(
            rconn, duck_con, store, run_id=args.run_id, fingerprint_conn=conn
        )
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "news-signal-report: run={}（{} 事件/{} 场）→ reports/{}.json/.md",
        payload["run_id"],
        payload["event_face"]["n_events"],
        payload["event_face"]["n_fixtures_with_events"],
        nsw.REPORT_BASENAME,
    )


def _cmd_guardian_news_funnel(args: argparse.Namespace) -> None:
    """扩样收敛表（票 07：表先行——候选→独立场次→可检验，预算另裁）。"""
    settings = get_settings()
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        # 票 07②：预测面读研究库；NewsContext 的运行面句柄（fixtures 等）仍走运行面库
        predicted, tested = ev.latest_done_run_prediction_sids(rconn)
        table = gs.convergence_table(
            gs.NewsContext(duck_con=duck_con, conn=conn, settings=settings),
            store,
            predicted,
            tested,
            competition=args.competition,
            seasons=tuple(args.seasons),
        )
    sys.stdout.write(json.dumps(table, ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "guardian-news-funnel: {} 候选 → {} 独立场次 → {} 可检验（表先行,预算另裁）",
        table["total"]["candidates"],
        table["total"]["fixtures_with_news"],
        table["total"]["fixtures_testable"],
    )


def _cmd_guardian_news_pilot(args: argparse.Namespace) -> None:
    """NewsShock P0 抽取器试点（票 04：卫报→事件 silver，有界范围）。"""
    settings = get_settings()
    with _corpus_handles() as (duck_con, store), task_conn() as conn:
        report = gs.build_news_events(
            gs.NewsContext(duck_con=duck_con, conn=conn, settings=settings),
            store,
            competition=args.competition,
            seasons=tuple(args.seasons),
            article_limit=args.limit,
            fixture_budget=args.fixture_budget,
            extractor=gx.make_extractor(conn, settings),
        )
    sys.stdout.write(json.dumps(report.as_dict(), ensure_ascii=False, indent=2) + "\n")
    logger.info(
        "guardian-news-pilot: {} 场链接 / {} 候选 / {} 事件（{} 次调用）",
        report.linked_sids,
        report.candidates,
        report.events,
        report.llm_calls,
    )


def _cmd_bucket_reaudit(args: argparse.Namespace) -> None:
    """错价桶方向映射限定复核（票 03：一次性，结论上限=探索性）。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        payload = bkt.build_bucket_reaudit_report(
            rconn, duck_con, store, run_id=args.run_id, fingerprint_conn=conn
        )
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "bucket-reaudit: run={} 桶臂 {} 注 roi {} vs 对照 roi {} → {}",
        payload["run_id"],
        payload["arm"]["n"],
        payload["arm"]["roi_flat"],
        payload["control"]["roi_flat"],
        payload["conclusion"],
    )


def _cmd_signal_attribution(args: argparse.Namespace) -> None:
    """信号级归因（票 21：残差×收盘族特征分桶，观察性探索报告）。"""
    with (
        _corpus_handles() as (duck_con, store),
        task_conn() as conn,
        _research_conn() as rconn,
    ):
        payload = sig.build_signal_attribution_report(
            rconn, duck_con, store, run_id=args.run_id, fingerprint_conn=conn
        )
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "signal-attribution-report: run={}（{} 样本）→ reports/{}.json/.md",
        payload["run_id"],
        payload["n_samples"],
        sig.REPORT_BASENAME,
    )


def _cmd_model_layers(args: argparse.Namespace) -> None:
    """模型层对照（model-iterate 票 01：校准变体 vs 基线十年对照）。"""
    treatments: list[tuple[str, int]] = []
    raw = list(args.treatment or [])
    for item in raw:
        spec = str(item)
        label, _, run_id = spec.rpartition(":")
        if not label or not run_id.isdigit():
            raise SystemExit(f"--treatment 格式 label:run_id（得到 {spec!r}）")
        treatments.append((label, int(run_id)))
    if not treatments:
        raise SystemExit("至少一个 --treatment label:run_id")
    store = CorpusStore(get_settings().corpus_root)
    try:
        with task_conn() as conn, _research_conn() as rconn:
            payload = mlp.build_model_layers_report(
                rconn,
                store,
                treatments=treatments,
                baseline_run_id=args.baseline_run_id,
                fingerprint_conn=conn,
            )
    finally:
        store.close()
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "model-layers-report: 基线 run={} × {} 变体 → reports/{}.json/.md",
        payload["baseline"]["run_id"],
        len(treatments),
        mlp.REPORT_BASENAME,
    )


def _cmd_market_lambda_report() -> None:
    """market-λ 联合反推 P1（票 16：1X2+OU 联合 vs 单 1X2 反推对照）。"""
    with _corpus_handles() as (duck_con, store):
        payload = market_lambda.build_market_lambda_report(store, duck_con)
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    logger.info(
        "market-lambda-p1: {} 场 → reports/{}.json/.md（转正=用户裁决）",
        payload["n_sampled"],
        market_lambda.REPORT_BASENAME,
    )


def _cmd_calibrate_haircut() -> None:
    """竞彩 vs 欧共识配对样本 → haircut 分布校准（票 05 分代：新场 corpus）。"""
    with task_conn() as conn, corpus_duckdb.reader() as duck_con:
        for row in hc.calibrate_haircuts(conn, duck_con=duck_con):
            logger.info("{}", row)


def _cmd_clv_reconcile() -> None:
    """已结算注单 CLV 对账 + 报表（票 75 起 srct 收盘锚接管）。"""
    with task_conn() as conn:
        with tasks.corpus_anchor() as anchor:
            stats = clv_mod.reconcile_clv(conn, duck_con=anchor)
        logger.info("recorded={} skipped={}", stats.recorded, len(stats.skipped))
        logger.info("report: {}", clv_mod.clv_report(conn).model_dump())


def _cmd_xg_compare(args: argparse.Namespace) -> None:
    """XG 融合实证对比（票 45）：报告打 stdout（语料须先 understat-sync 回填）。"""
    with task_conn() as conn:
        report = run_xg_comparison(
            conn,
            leagues=tuple(args.leagues) or rs_store.UNDERSTAT_DEFAULT_LEAGUES,
            seasons=tuple(args.seasons),
            train_seasons=args.train_seasons,
            shrink_k=tuple(float(k) for k in args.shrink_k),
        )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_pbo_feasibility(args: argparse.Namespace) -> None:
    """CSCV-PBO 可行性核验（票 33）：试验账只读分析，verdict JSON 打 stdout。"""
    verdict = pbo.assess_pbo_feasibility(pbo.load_trial_ledger(args.ledger))
    sys.stdout.write(
        json.dumps(pbo.verdict_payload(verdict), ensure_ascii=False, indent=2) + "\n"
    )


def _cmd_srct_collect(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> None:
    """
    源T轨迹语料按日采集（票 55 切片 11）：raw+checkpoint 断点闭环。

    settings/client 注入口只服务测试接缝；缺省走真实配置与连接。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        if client is None:
            with httpx.Client(verify=browser_ssl_context()) as owned:
                stats = srct.collect_day(store, resolved, owned, date=args.date)
        else:
            stats = srct.collect_day(store, resolved, client, date=args.date)
    finally:
        store.close()
    payload = {
        "date": stats.date,
        "scope_sids": stats.scope_sids,
        "day_page_cached": stats.day_page_cached,
        "requests": stats.requests,
        "raw_new": stats.raw_new,
        "skipped": stats.skipped,
        "parsed_ok": stats.parsed_ok,
        "parse_failed": stats.parse_failed,
        "parse_success_rate": _parse_success_rate(stats),
        "xg_matches": stats.xg_matches,
        "asian_odds_nonempty": stats.asian_odds_nonempty,
        "asian_odds_books": stats.asian_odds_books,
        "over_down_nonempty": stats.over_down_nonempty,
        "over_down_books": stats.over_down_books,
        "detail_nonempty": stats.detail_nonempty,
        "analysis_nonempty": stats.analysis_nonempty,
        "bronze_repaired": stats.bronze_repaired,
        "failed": stats.failed,
        "parse_version": srct.PARSE_VERSION,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _parse_success_rate(stats: srct.SrctCollectStats) -> float | None:
    """解析成功率（无解析样本返回 None——空日不折算成 1.0）。"""
    denom = stats.parsed_ok + len(stats.parse_failed)
    return round(stats.parsed_ok / denom, 4) if denom else None


def _cmd_srct_silver(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> None:
    """
    源T silver 重物化 + DuckDB 只读桥（票 55/56 切片 14/16）。

    fixture_universe + xg_observation 从 bronze 幂等重建（分区/排序/版本
    戳），corpus.duckdb 视图刷新（archive_538 已入库则一并挂视图），附跨面
    冒烟（运行面 hist_matches 经 ATTACH 只读计数）。构建走
    silver_build_lock（票 02）：与 srct-remat 定时构建互斥，撞锁立即退出
    报持锁信息。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with srct_remat.silver_build_lock(store):
            report = srct_silver.build_fixture_universe(store)
            xg_report = srct_silver.build_xg_observations(store)
            duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    except srct_remat.RematLockBusy as exc:
        raise _silver_lock_busy_exit("srct-silver", exc) from exc
    except sqlite3.OperationalError as exc:
        raise _silver_lock_unavailable_exit("srct-silver", exc) from exc
    finally:
        store.close()
    hist_count: int | None = None
    try:
        con = corpus_duckdb.connect(resolved)
        try:
            hist_count = corpus_duckdb.hist_matches_count(con)
        finally:
            con.close()
    except (duckdb.Error, OSError) as exc:
        logger.warning("srct-silver 跨面冒烟不可用：{}", exc)
    payload = {
        "fixture": asdict(report),
        "xg": asdict(xg_report),
        "duckdb": str(duckdb_path),
        "cross_face_smoke": {"goalx_hist_matches": hist_count},
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _silver_lock_busy_exit(cmd: str, exc: srct_remat.RematLockBusy) -> SystemExit:
    """手工 silver 构建撞锁（票 02 人裁决）：立即退出并报持锁信息。"""
    return SystemExit(f"{cmd}: silver 构建锁被占（{exc}），另一构建进行中，退出")


def _silver_lock_unavailable_exit(
    cmd: str, exc: sqlite3.OperationalError
) -> SystemExit:
    """
    获锁短事务撞锁表写锁忙（BEGIN IMMEDIATE 超时）。

    持锁方不可读，同样立即退出不构建（correctness F2，票 02）——裸栈
    不给人读信息。
    """
    return SystemExit(f"{cmd}: remat 锁表繁忙/不可读（{exc}），退出不构建")


def _cmd_srct_odds(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> None:
    """
    源T 赔率事件重物化 + DuckDB 只读桥（票 55/56 切片 15）。

    bookmaker 字典（数据派生全量，无 tier/is_core）+ odds_change_event
    （1x2+亚盘变化事件流）从 bronze 幂等重建，corpus.duckdb 视图刷新
    （含两新视图）。报告含门④转换完整性记账（unexplained_gap 须为 0）。
    构建走 silver_build_lock（票 02）：与 srct-remat/gold-rebuild 定时
    构建互斥，撞锁立即退出报持锁信息（人裁决 2026-11-02）。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with srct_remat.silver_build_lock(store):
            book_report = srct_odds.build_bookmakers(store)
            odds_report = srct_odds.build_odds_change_events(store)
            duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    except srct_remat.RematLockBusy as exc:
        raise _silver_lock_busy_exit("srct-odds", exc) from exc
    except sqlite3.OperationalError as exc:
        raise _silver_lock_unavailable_exit("srct-odds", exc) from exc
    finally:
        store.close()
    payload = {
        "bookmaker": asdict(book_report),
        "odds": asdict(odds_report),
        "duckdb": str(duckdb_path),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_market(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> None:
    """
    源T 规格v2 四新端点 silver 重物化 + DuckDB 桥（票 64）。

    market_quote（asian_odds+over_down 两 bronze → 初/即时/终报价表）、
    match_detail / match_analysis 按场摘要从 bronze 幂等重建，
    corpus.duckdb 视图刷新（含三新视图）。构建走 silver_build_lock
    （票 02）：与 gold-rebuild 定拍/其余手工构建互斥，撞锁立即退出报
    持锁信息。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with srct_remat.silver_build_lock(store):
            # 票 10 护栏：锁先于余量探测（票 07③ 同序）；不足即让位退出
            # 不硬跑（headroom_gib OSError fail-open，票 13 F1 同语义）
            gib = srct_remat.headroom_gib()
            min_gib = srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES // 1024**3
            if gib is not None and gib < min_gib:
                msg = (
                    f"srct-market: 余量 {gib:.1f}GiB < {min_gib}GiB，"
                    + "内存不足让位退出（票 10 护栏；稍后重试）"
                )
                raise SystemExit(msg) from None
            market_report = srct_market.build_market_quotes(store)
            detail_report = srct_market.build_detail_faces(store)
            analysis_report = srct_market.build_analysis_faces(store)
            duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    except srct_remat.RematLockBusy as exc:
        raise _silver_lock_busy_exit("srct-market", exc) from exc
    except sqlite3.OperationalError as exc:
        raise _silver_lock_unavailable_exit("srct-market", exc) from exc
    finally:
        store.close()
    payload = {
        "market": asdict(market_report),
        "detail": asdict(detail_report),
        "analysis": asdict(analysis_report),
        "duckdb": str(duckdb_path),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_backfill_lineup(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> None:
    """
    E-70 死区首发回补（edge-correct 票 11+14；零网络）。

    空 starters 行（票 11）或 pre-fix 垃圾形态行（票 14 判定式=任一侧
    starters≥12 且 bench==0，2019-20 E0/E1 732 场 v3 吞替补残留）的
    detail bronze latest-wins 行从 raw 存档重解析（解析器已修 v1 A/B
    形态 + v3 backupPlay2），追加修复行（append-only latest-wins，按
    BACKFILL_APPEND_BATCH/批批量落盘——correctness F5）。缺省 dry-run
    只读对账零写入；--apply 才写（生产写入属行为变更，走 PR+三轴
    review）。账目含逐队覆盖行（队名 meta 缺位以 corpus fixture_universe
    sid→(home,away) 兜底归属——correctness F4；duck 桥缺席 degraded 时
    兜底为空、账目 fallback_sides=0+「?」桶显形，不静默）随 stdout JSON
    交主会话落板。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        sid_teams: dict[str, tuple[str, str]] = {}
        with corpus_duckdb.reader(resolved) as duck_con:
            if duck_con is not None:
                sid_teams = srct_silver.sid_team_names(duck_con)
        report = srct.backfill_detail_lineups(
            store, sids=args.sids, dry_run=not args.apply, sid_teams=sid_teams
        )
    finally:
        store.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_gate(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> None:
    """
    Phase1 五门报告（票 55/56 切片 17）。

    三对账（fdhist×源T 场次 / PSC×cid177 / understat×源T xG）+ 门④转换
    完整性 + 门⑤管线健康 + 逐赛事×书商 coverage 矩阵；JSON/MD 两视图落
    语料树 reports/（数据面资产不进 repo），JSON 同步 stdout。门=报告+
    用户点头——overall 只给 provisional/pending_user，不放行。settings
    注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    # 门① 读运行面 admin_match_exclusions（A4 排除表）——先确保库已迁移到
    # 建表版本，缺表即炸（fail-closed），不静默跳过排除纪律。库文件缺失
    # 同样 fail-loud：connect 会新建空库，空面会出"全 insufficient"假报告
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    face = connect(resolved.db_path)
    try:
        migrate(face)
    finally:
        face.close()
    store = CorpusStore(resolved.corpus_root)
    try:
        report = corpus_gate.build_phase1_gate_report(store, resolved)
    finally:
        store.close()
    reports = store.root / corpus_gate.REPORTS_DIR
    payload = {**report, "md_path": str(reports / f"{corpus_gate.REPORT_BASENAME}.md")}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_morning_check() -> None:
    """09:05 晨检代码化（ingest-orchestration 票 01/05）：31 项只读红绿面。"""
    items = run_morning_check(get_settings())
    for item in items:
        sys.stdout.write(f"[{item.status}] {item.name}: {item.detail}\n")
    fails = sum(1 for item in items if item.is_fail)
    degraded = sum(1 for item in items if item.status == "degraded")
    ok = len(items) - fails - degraded
    sys.stdout.write(f"共 {len(items)} 项：fail={fails} degraded={degraded} ok={ok}\n")
    if fails:
        raise SystemExit(1)


def _cmd_watchdog(args: argparse.Namespace) -> None:
    """Serve 栈守护手动/演练触发（票 15；外置三联探活，定拍已移出栈内默认集）。"""
    rc = watchdog.main(probe_only=args.probe)
    if rc != 0:
        raise SystemExit(rc)


def _cmd_calibration_refresh(args: argparse.Namespace) -> None:
    """开发集受控滚动重算折外校准工件（严禁越界封存确认窗，不改写生效配置）。"""
    from goalx_backend.evaluation import oof_calibration  # noqa: PLC0415

    report = oof_calibration.refresh_calibration_from_json(
        samples_path=args.samples,
        output_path=args.output,
        touch_id=args.touch_id,
        train_until=args.train_until,
        policy_version=args.policy_version,
        valid_days=args.valid_days,
        sealed_start=args.sealed_start,
        report_output=args.report_output,
        min_matches=args.min_matches,
        min_weeks=args.min_weeks,
        n_folds=args.n_folds,
        validated=args.validated,
    )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_news_pit_beat(args: argparse.Namespace) -> None:
    """新闻/伤停 PIT 前向夜拍（票 17）：手动/冒烟触发（定拍面在 daily-wrap）。"""
    kwargs: dict[str, int] = {}
    if args.request_cap:
        kwargs["request_cap"] = args.request_cap
    payload = tasks.news_pit_beat(**kwargs)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_rag_embed(args: argparse.Namespace) -> None:
    """
    RAG 增量嵌入（vision-build 票 06）：夜拍/晨检后增量 embed 新语料/新教训。

    幂等：content_hash 相同跳过（同模型口径重跑零效果）；换模型=对新
    model_id 全量重嵌（rag_embeddings 主键吸收，旧口径原地保留）。首跑
    会拉 fastembed 模型（运行期下载，约 0.22GB，缓存后零下载）。
    --limit=最多嵌 N 条**新**条目（correctness F5：过滤已嵌后计数——
    同参数重跑能推进分段回填，非前缀截断；无 limit=全量）。
    """
    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    inferred = storage_layout.infer_domain_layout(settings.db_path)
    if inferred is not None:
        _dom, layout = inferred
        conn = connect_catalog(layout.catalog_db_path)
    else:
        conn = connect(settings.db_path)
    try:
        if inferred is not None:
            migrate_catalog(conn)
        else:
            migrate(conn)
        if args.namespace == "lessons":
            namespace = rag.NAMESPACE_LESSON
            items: Iterable[tuple[str, str]] = rag.lesson_texts()
        else:
            namespace = rag.NAMESPACE_GUARDIAN
            items = rag.guardian_article_texts(store)
        stats = rag.index_pending(
            conn,
            namespace=namespace,
            items=items,
            max_new=args.limit,
        )
    finally:
        conn.close()
        store.close()
    payload = {
        "namespace": namespace,
        "model_id": rag.namespace_model_id(namespace),
        **stats,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    logger.info("rag-embed: {}", payload)


def _cmd_guardian_status() -> None:
    """卫报双轨报告（autoresearch 票 17）：回填存量清单 + 增量通道夜拍面（只读）。"""
    payload = tasks.guardian_status()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _edge_scan_payload(
    conn: sqlite3.Connection,
    args: argparse.Namespace,
    duck_con: duckdb.DuckDBPyConnection | None,
    resolved: Settings,
) -> dict[str, Any]:
    """
    edge-scan 三面分派：--digest 周报 / --face decade 十年面 / 日扫。

    票 19：日扫 S4 与周报都接 corpus as-of 面——duck 桥在场时青铜重放
    注入（srct_asof 组合根注入，同 price-edge 先例）；缺席回退 silver
    最新视图口径（sharp_source 注记随读法）。
    """
    business_date = args.window_end or edge_scan.yesterday_business_date()
    if args.digest:
        store = CorpusStore(resolved.corpus_root)
        try:
            report = edge_scan.build_edge_digest(
                conn, week_end=business_date, store=store, duck_con=duck_con
            )
        finally:
            store.close()
        return {
            **report,
            "md_path": str(
                resolved.corpus_root
                / edge_scan.REPORTS_DIR
                / f"{edge_scan.REPORT_BASENAME}.md"
            ),
        }
    if args.face == "decade":
        research = connect_research(resolved.research_db_path)
        try:
            return edge_scan.run_s1_decade(conn, research_conn=research)
        finally:
            research.close()
    # corpus 在场才开语料树（青铜重放行源）；缺席不冷启建树
    store = CorpusStore(resolved.corpus_root) if duck_con is not None else None
    try:
        ctx = edge_scan.ScanContext(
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
        names = edge_scan.ACTIVE_SCANNERS if args.scanner == "all" else (args.scanner,)
        payload = {
            "business_date": business_date,
            **{name: edge_scan.SCANNERS[name].run(conn, ctx) for name in names},
        }
        # 票 06：s7 跑完即落档报告（窗冻结读数，run_params 随写）
        if "s7" in payload:
            payload["s7_report"] = str(
                six_axes.write_search_report(conn, resolved.corpus_root)
            )
        return payload
    finally:
        if store is not None:
            store.close()


def _cmd_edge_scan(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    探索轨扫描器阵列（autoresearch 票 01/04）：日扫/回填/十年面/周报。

    默认=全部在册扫描器对昨日观察日跑一轮（同 wrap 夜拍）；--scanner 单
    扫；--face decade=s1 研究库十年回放（口径验证面）；--digest=周报
    （含 --mark 台账状态人裁）。JSON 同步 stdout。settings 注入口只服务
    测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    if args.mark:
        scanner, segment, status = (p.strip() for p in args.mark.split(","))
        conn = connect(resolved.db_path)
        try:
            migrate(conn)
            updated = edge_scan.mark_finding_status(
                conn, scanner=scanner, segment_key=segment, status=status
            )
        finally:
            conn.close()
        payload: dict[str, Any] = {"mark": args.mark, "updated": updated}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return
    duck_con = None
    if not args.no_corpus:
        try:
            duck_con = corpus_duckdb.connect(resolved)
        except (duckdb.Error, OSError) as exc:
            sys.stderr.write(f"corpus.duckdb 不可用（S4 drift 将记零）: {exc}\n")
    try:
        conn = connect(resolved.db_path)
        try:
            migrate(conn)  # 写台账前确保 schema 在位（task_conn 同款）
            payload = _edge_scan_payload(conn, args, duck_con, resolved)
        finally:
            conn.close()
    finally:
        if duck_con is not None:
            duck_con.close()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_delay_audit(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    延迟生存率 Stage 1 到达率审计（票 07 预注册首跑/shadow 复跑）。

    四层分母+主指标（Wilson CI）按预注册口径只读账本出报告，落语料树
    reports/（JSON+MD 两视图），JSON 同步 stdout。收盘面=corpus duckdb
    源T 主锚收盘（clv.srct_closing_prob 同口径；缺桥 fail-loud——
    没有收盘的主指标不完整，不静默降级。--skip-close 仅供无语料环境
    的口径冒烟）。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    duck_con: duckdb.DuckDBPyConnection | None = None
    close_provider: delay_survival.CloseProvider | None = None
    if not args.skip_close:
        duck_con = corpus_duckdb.connect(resolved)
        duck_face = duck_con

        def provide(
            home: str, away: str, kickoff_utc: str, selection: str
        ) -> tuple[float, str, str] | None:
            # 身份边界（批 1）：本命令=**明确标记的历史研究**（预注册审计的
            # 首跑/复跑）——已确认链给 sid；只有完全无链行才走桥内旧两步
            # 兜底（旧报表可复现）；候选/拒绝/歧义不取价、不兜底
            sid, allow_fallback = mapping.research_sid_for_fixture_key(
                conn, home, away, kickoff_utc
            )
            return clv_mod.srct_closing_prob(
                duck_face,
                home,
                away,
                kickoff_utc,
                selection,
                sid=sid,
                allow_fallback=allow_fallback,
            )

        close_provider = provide
    store = CorpusStore(resolved.corpus_root)
    try:
        conn = connect(resolved.db_path, readonly=True)
        try:
            report = delay_survival.build_arrival_audit_report(
                conn,
                date_from=args.date_from,
                date_to=args.date_to,
                close_provider=close_provider,
                store=store,
            )
        finally:
            conn.close()
    finally:
        store.close()
        if duck_con is not None:
            duck_con.close()
    reports = store.root / delay_survival.REPORTS_DIR
    payload = {
        **report,
        "md_path": str(reports / f"{delay_survival.REPORT_BASENAME}.md"),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_price_edge_audit(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    价格存活检查点读数（票 09 预注册；双周检查点，11-13 首读）。

    按预注册口径只读运行面库出报告，落语料树 reports/（JSON+MD 两视图），
    JSON 同步 stdout。共识参考走 corpus duckdb（12 书均值+Shin，PIT
    as-of 确认时刻）；--no-corpus 仅供无语料环境的口径冒烟（corpus 有链
    场次全落 missing_reference，不冒充）。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    duck_con: duckdb.DuckDBPyConnection | None = None
    if not args.no_corpus:
        try:
            duck_con = corpus_duckdb.connect(resolved)
        except (duckdb.Error, OSError) as exc:
            sys.stderr.write(f"corpus.duckdb 不可用（先跑 gold-build 建桥）: {exc}\n")
            raise SystemExit(2) from exc
    store = CorpusStore(resolved.corpus_root)
    try:
        conn = connect(resolved.db_path, readonly=True)
        try:
            report = pe.build_price_edge_report(
                conn,
                date_from=args.date_from,
                date_to=args.date_to,
                duck_con=duck_con,
                store=store,
                asof_resolver=(
                    # 票 04：历史时点青铜重放（ingest 层实现，组合根注入；
                    # corpus 缺席时无历史重放面，回退最新视图口径）
                    partial(srct_asof.asof_rows, store, duck_con)
                    if duck_con is not None
                    else None
                ),
            )
        except sqlite3.OperationalError as exc:
            # <v39 未迁移库（correctness F6）：记录面缺席=管道未部署，
            # 干净退出给迁移提示，不裸栈
            sys.stderr.write(f"运行面库缺记录面（先 migrate 到 v39）: {exc}\n")
            raise SystemExit(2) from exc
        finally:
            conn.close()
    finally:
        store.close()
        if duck_con is not None:
            duck_con.close()
    reports = store.root / pe.REPORTS_DIR
    payload = {
        **report,
        "md_path": str(reports / f"{pe.REPORT_BASENAME}.md"),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_repair_sale_status(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    历史销售态语义一次性修正（票 09；dry-run 默认，--apply 才动库）。

    按计算器端点 raw 证据重解析（修正后 SELL_STATUS_MAP）对账
    sale_statuses 与 price_deviation_ledger 历史行：旧映射把在售记成
    停售、未开售记成 unknown。dry-run 数据面零改动（migrate 幂等 DDL
    先行）；--apply 前置=v32 已迁移，UPDATE 防线触发器在原子壳内
    摘除→改→按原文重建（中途崩全回滚）。JSON 审计同步 stdout。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    conn = connect(resolved.db_path, writable_peers=True)
    try:
        migrate(conn)
        report = sporttery.repair_sale_status_semantics(
            conn, raw_root=resolved.observations_dir, apply=bool(args.apply)
        )
    finally:
        conn.close()
    payload = {
        "applied": report.applied,
        "observations": report.observations,
        "payloads_read": report.payloads_read,
        "payloads_missing": report.payloads_missing,
        "sale_statuses": {
            "inspected": report.sale_statuses_inspected,
            "fixes": report.sale_statuses_fixes,
        },
        "ledger": {"inspected": report.ledger_inspected, "fixes": report.ledger_fixes},
        "unresolved_rows": report.unresolved_rows,
        "sale_statuses_unlinked": report.sale_statuses_unlinked,
        "ledger_unlinked": report.ledger_unlinked,
        "by_transition": report.by_transition,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_collect(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    竞彩官方 SP 历史采集（票 70）：getFixedBonusV1 → jc provider raw+bronze。

    一场一请求全量返回（幂等缓存）；oddsHistory={} 合法空只落 raw。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with httpx.Client(verify=browser_ssl_context()) as client:
            stats = jc.JcCollectStats()
            for match_id in args.match_id:
                jc.collect_match(store, resolved, client, match_id, stats=stats)
    finally:
        store.close()
    sys.stdout.write(json.dumps(asdict(stats), ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_backfill(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    JC 历史回填批（票 67）：uniform 按日反查 → fixedBonus 逐场（官方域）。

    --day-cap 抽样冒烟；done 日零成本跳过（裸键判据）。settings 注入口
    只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    budget = srct.NightBudget(request_cap=args.request_cap)
    stats = jc_backfill.JcBackfillStats(date_from=args.date_from, date_to=args.date_to)
    try:
        with httpx.Client(verify=browser_ssl_context()) as client:
            stats = jc_backfill.backfill_range(
                store,
                resolved,
                client,
                date_to=args.date_to,
                date_from=args.date_from,
                budget=budget,
                day_cap=args.day_cap,
            )
    except srct.NightStop as stop:
        stats.stopped = stop.reason  # 预算尽=正常停（进度已落库，独立窗可续）
    finally:
        store.close()
    sys.stdout.write(json.dumps(asdict(stats), ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_audit(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    JC audit 面（票 67）：TTG 按年密度 + 存档最早年限 + cid1129 对账。

    --date 抽样对账日（可多次，须为语料已有日页的日期）；存档探针二分
    约 5-10 请求（官方域）。报告 JSON 落 stdout。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    density = jc_audit.ttg_density_by_year(store)
    earliest: int | None = None
    report: dict[str, object] = {
        "ttg_density_by_year": {y: asdict(d) for y, d in density.by_year.items()},
    }
    try:
        if getattr(args, "pending_sync", False):
            # 票 04 对账：已采未进 Silver 的官方 ID 逐键清单（整装 Bronze，内存有界）
            report["pending_sync"] = jc_silver.pending_sync_detail(store)
            report["sp_coverage"] = jc_silver.sp_coverage_report(store)
            report["pending_sync_next_run_at"] = jc_silver_next_run_at()
        if args.probe_archive:
            with httpx.Client(verify=browser_ssl_context()) as client:
                earliest = jc_audit.earliest_archive_year(client, resolved)
        if args.date:
            with httpx.Client(verify=browser_ssl_context()) as client:
                recon = jc_audit.reconcile_cid1129(
                    store, resolved, client, dates=args.date
                )
            report["reconcile"] = {
                "matched": recon.matched,
                "unmatched_names": recon.unmatched_names,
                "comparable": recon.comparable,
                "consistent": recon.consistent,
                "consistency_rate": recon.consistency_rate,
                "rows": [asdict(r) for r in recon.rows],
            }
    finally:
        store.close()
    report["earliest_archive_year"] = earliest
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_silver(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    Jc silver 重物化 + DuckDB 桥（票 72）：jc_sp_change_event 幂等重建。

    变化事件流语义与书商层 odds_change_event 同构（心跳丢/A→B→A 保留/
    同刻并列规则）；报告含门④记账（unexplained_gap 须为 0）。
    kickoff 冗余列优先注入源T canonical 覆写（票 77 映射链；无链场次回退 jc
    台账值）。覆写**降级**时（语料桥缺席 / 全集读不出、读空而库里有依赖它的链）
    不构建、银层不动、具名退出——与周定拍 ``jc-silver-rebuild`` 同一则：降级的
    输入不发布（票 11）。``--allow-degraded-kickoff`` 显式越过时才按台账开球
    构建（历史回填场 kickoff 为 NULL），报告带 ``kickoff_overrides_degraded``，
    落盘的 ``_meta.json`` 同带这个键——手工路径不落发布账，产物自己留血缘。
    """
    resolved = settings if settings is not None else get_settings()
    with task_conn() as conn, corpus_anchor() as duck_con:
        kickoffs = mapping.srct_kickoff_overrides(conn, duck_con)
    if kickoffs.degraded is not None and not args.allow_degraded_kickoff:
        raise SystemExit(
            f"jc-silver 不构建：开球覆写降级（{kickoffs.degraded}），银层未动；"
            + "修复语料桥/全集后重跑，或 --allow-degraded-kickoff 显式按台账开球构建"
        )
    store = CorpusStore(resolved.corpus_root)
    try:
        report = jc_silver.build_sp_change_events(
            store,
            kickoff_overrides=kickoffs.overrides,
            # 走到这里 degraded 非 None ⟺ 带旗标越过：产物在 _meta 里自称降级
            kickoff_overrides_degraded=kickoffs.degraded,
        )
        duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    finally:
        store.close()
    payload = {
        **asdict(report),
        "duckdb": str(duckdb_path),
        "kickoff_overrides": len(kickoffs.overrides),
    }
    if kickoffs.degraded is not None:
        payload["kickoff_overrides_degraded"] = kickoffs.degraded
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_results(args: argparse.Namespace) -> None:
    """源T 日页赛果物化 + 覆盖差集报告（票 76，零新请求）。"""
    payload: dict[str, object]
    with task_conn() as conn, corpus_anchor() as duck_con:
        coverage = srct_results.coverage_diff_report(conn, duck_con)
        if args.coverage_only:
            payload = {"coverage": coverage}
        else:
            stats = srct_results.materialize_results(conn, duck_con)
            payload = {**stats.as_dict(), "coverage_after": coverage}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_elo_build(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    自算 Elo 全量重算 + silver 物化 + DuckDB 桥（票 78，幂等零请求）。

    fd hist 热身（英文名空间）→ 重叠期配对桥 → fixture_universe 折叠
    （中文名空间）→ elo_self 数据集；报告含逐留出季 RPS 对照与头部排名。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        with task_conn() as conn, corpus_anchor() as duck_con:
            if duck_con is None:
                sys.stderr.write("corpus.duckdb unavailable, cannot build\n")
                raise SystemExit(2)
            report = elo_silver.build_elo_self(store, conn, duck_con)
        duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    finally:
        store.close()
    payload = {**asdict(report), "duckdb": str(duckdb_path)}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_gold_build(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    Gold 特征面全量重算（backtest-decade B 相，幂等零请求）。

    委派 tasks.gold_rebuild（ADR-0005 单一实现，misprice 票 03① 起定拍
    08:40 同源）：余量护栏先行（<6GiB 整轮 deferred 零写入），银段先重物化
    market_quote（remat 不覆盖，曾停摆月余），再 gold 全量重算 +
    corpus.duckdb 刷新。settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    try:
        payload = tasks.gold_rebuild(settings=resolved)
    except FileNotFoundError:
        # 运行面库缺失（任务体首查）：原样 fail-loud，不并入桥断线文案
        raise
    except (duckdb.Error, OSError) as exc:
        message = "corpus.duckdb unavailable（先跑 srct-silver/"
        sys.stderr.write(message + "srct-odds/srct-market）: " + str(exc) + "\n")
        raise SystemExit(2) from exc
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_gold_repair_diff(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    批 3 Gold 重接前后差分（srct-identity-repair 票 04）。

    before=现行 gold parquet 快照 → 新配对面全量重建（生产同实现）→
    after 快照 → 三面差分（逐 sid 特征列/滚动特征/回测输入）+ understat
    配对溯源账。缺省证据落板 evidence 目录；结束后刷新 corpus.duckdb 桥
    使消费面看到新数据。--out '-' 抑制写盘只打印摘要。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    face = connect(resolved.db_path)
    research = connect_research(resolved.research_db_path)
    try:
        migrate(face)
        # 依赖回测清单（历史版本保留不重算；差分=其输入面变化）——
        # backtest_runs SQL 归 evaluation（ADR-0008）
        runs = [
            run.model_dump() for run in validation_view.list_backtest_runs(research)
        ]
        duck_con = corpus_duckdb.connect(resolved)
        try:
            report = gold_repair.gold_repair_diff(
                store, face, duck_con, backtest_runs=runs
            )
        finally:
            duck_con.close()
    finally:
        research.close()
        face.close()
    corpus_duckdb.build_corpus_duckdb(store)
    summary = {
        "gold_version": report["gold_version"],
        "before": report["before"],
        "after_build": report["after"]["build"],
        "changed_rows": report["changed_rows"],
        "changed_buckets": report["changed_buckets"],
        "rolling": {
            k: v for k, v in report["rolling"].items() if k != "changed_by_sid"
        },
        "backtest_runs": len(report["backtest_runs"]),
        "understat_ledger": {
            "rows": report["understat_ledger"]["rows"],
            "paired": len(report["understat_ledger"]["paired"]),
            "dropped": len(report["understat_ledger"]["dropped"]),
        },
    }
    out = str(args.out)
    if out != "-":
        # 全量账落数据侧（corpus reports/，不受仓内 1MB 门）；仓内证据=
        # 裁剪视图（样本 + 审计复核位 + xG 变化行）
        full_out = store.root / "reports" / "gold-repair-batch3.json"
        gold_repair.write_diff_evidence(report, full_out)
        repo_out = Path(out) if out else gold_repair.default_evidence_path()
        gold_repair.write_diff_evidence(gold_repair.trim_for_repo(report), repo_out)
        summary["evidence_full_path"] = str(full_out)
        summary["evidence_path"] = str(repo_out)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_mapping_sync(args: argparse.Namespace) -> None:
    """跨源映射同步（票 77）：物化链 + kickoff 校准 + 别名补源。"""
    report = mapping_sync()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_identity_audit(args: argparse.Namespace) -> None:
    """存量身份复核（续修批 1）：逐链判定 + 非自身 srct 别名出证 + 影响读口。"""
    report = tasks.identity_inventory_audit(apply=args.apply)
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = dict(report["summary"])
    summary["degraded"] = int(report["degraded"])
    summary["affected_read_ports"] = len(report["affected_read_ports"])
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_identity_impact(args: argparse.Namespace) -> None:
    """
    错链已传播的逐条定位（quant-data-repair 票 02；只读，只列不改）。

    每条被撤回/降级/改指的链版本，列旧版本有效窗内可能引用了它的下游事实：
    (读口, 行键, 产生时刻, 所记身份版本, 处置建议)。完整报告落 --out；
    stdout 出汇总与逐条事实（--quiet 只出汇总）。--db/--research-db 显式指
    两个库（给绝对路径；缺省 Settings）。
    """
    resolved = get_settings()
    if args.db or args.research_db:
        resolved = resolved.model_copy(
            update={
                "db_path": Path(args.db) if args.db else resolved.db_path,
                "research_db_path": (
                    Path(args.research_db)
                    if args.research_db
                    else resolved.research_db_path
                ),
            }
        )
    report = tasks.identity_impact(
        sid=args.sid,
        fixture_id=args.fixture_id,
        official_id=args.official_id,
        recorded_from=args.record_from,
        recorded_to=args.record_to,
        settings=resolved,
    )
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = {
        key: report[key]
        for key in (
            "sid",
            "fixture_id",
            "official_id",
            "recorded_from",
            "recorded_to",
            "chains",
            "by_kind",
            "facts",
            "by_port",
            "by_disposition",
            "degraded",
        )
    }
    if not args.quiet:
        summary["impacts"] = [
            {**{k: v for k, v in item.items() if k != "facts"}, "facts": item["facts"]}
            for item in report["impacts"]
        ]
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_menu(args: argparse.Namespace, *, settings: Settings | None = None) -> None:
    """同锚菜单（票 03；只读）：前向按归档原文回放，历史按 Silver 源时钟。"""
    resolved = settings if settings is not None else get_settings()
    anchor_ms = (
        args.anchor_ms if args.anchor_ms is not None else jc_menu.iso_to_ms(args.anchor)
    )
    menu = None
    if args.match_id:
        with corpus_duckdb.reader(resolved) as duck_con:
            if duck_con is None:
                raise SystemExit(2)  # corpus.duckdb 被写方锁占：降级即不可读
            menu = jc_menu.menu_at_anchor_silver(duck_con, args.match_id, anchor_ms)
    else:
        conn = connect(resolved.db_path, readonly=True)
        try:
            menu = jc_menu.menu_at_anchor(
                conn, resolved.observations_dir, args.fixture_id, anchor_ms
            )
        finally:
            conn.close()
    _write_json(asdict(menu) if menu is not None else {"menu": None}, args.out)


def _cmd_jc_menu_baseline(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    同拍完整菜单基线（票 03；只读）：逐场在名义停售锚回放原文。

    ``--as-of`` 钉测量时点（ISO，北京时间写 +08:00）：复现复审快照用——复审
    跑的时候有些场还没停售，不带它重跑窗口列会偏大。
    """
    resolved = settings if settings is not None else get_settings()
    as_of_ms = None if args.as_of is None else jc_menu.iso_to_ms(args.as_of)
    conn = connect(resolved.db_path, readonly=True)
    try:
        report = menu_baseline.menu_baseline(
            conn,
            resolved.observations_dir,
            window_ms=args.window_minutes * 60_000,
            fixture_ids=set(args.fixture_id) if args.fixture_id else None,
            as_of_ms=as_of_ms,
        )
    finally:
        conn.close()
    _write_json(report, args.out)
    summary = {
        key: report[key]
        for key in (
            "window_ms",
            "as_of_ms",
            "fixtures",
            "excluded_no_kickoff",
            "by_market",
        )
    }
    summary["skipped_captures"] = sum(
        sum(d["skipped"].values()) for d in report["detail"]
    )
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_ticket_funnel(args: argparse.Namespace) -> None:
    """
    整票逐级减量与税后报告（票 03；只读）。窗口按北京日，止日含。

    缺省把归档原文的前向销售证据叠到历史菜单上；``--no-status-overlay`` 走
    纯源时钟口径（状态与过关许可全是未知）。
    """
    overlay = not args.no_status_overlay
    if args.all_history:
        # 全历史：逐 ID 台账落在报告旁边的 <报告名>.ids.jsonl
        report = all_history_funnel_report(
            ledger_path=f"{args.out.rsplit('.', 1)[0]}.ids.jsonl",
            status_overlay=overlay,
        )
        _write_json(report, args.out)
        return
    bj = ZoneInfo("Asia/Shanghai")
    from_ms = int(
        datetime.fromisoformat(args.from_day).replace(tzinfo=bj).timestamp() * 1000
    )
    to_day = datetime.fromisoformat(args.to_day).replace(tzinfo=bj)
    to_ms = int((to_day + timedelta(days=1)).timestamp() * 1000)
    report = ticket_funnel_report(
        from_ms=from_ms,
        to_ms=to_ms,
        business_date_from=args.from_day,
        business_date_to=args.to_day,
        status_overlay=overlay,
    )
    _write_json(report, args.out)


def _cmd_jc_sale_timeline(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """销售状态时间线（票 03；只读）：逐份回放原文，按观测时刻给状态段与证据引用。"""
    resolved = settings if settings is not None else get_settings()
    until_ms = None if args.until is None else jc_menu.iso_to_ms(args.until)
    conn = connect(resolved.db_path, readonly=True)
    try:
        timeline = jc_menu.sale_timeline(
            conn,
            resolved.observations_dir,
            args.fixture_id,
            args.market,
            until_ms=until_ms,
        )
    finally:
        conn.close()
    _write_json(asdict(timeline), args.out)


def _cmd_jc_raw_coverage(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """归档原文覆盖面（票 03；只读）：抓取数、时间范围、能叠出状态的场次数。"""
    resolved = settings if settings is not None else get_settings()
    conn = connect(resolved.db_path, readonly=True)
    try:
        summary = jc_menu.raw_coverage_summary(conn, resolved.observations_dir)
    finally:
        conn.close()
    _write_json(summary, args.out)


def _recollect_sids(args: argparse.Namespace) -> tuple[list[str], dict[str, object]]:
    """核取清单来源二选一：``--sids-file`` 逐行 / ``--from-census`` 按分类名筛。"""
    if bool(args.sids_file) == bool(args.from_census):
        raise SystemExit(
            "srct-odds-recollect：--sids-file 与 --from-census 必须且只能给一个"
        )
    if args.sids_file:
        sids = [
            line.strip()
            for line in Path(args.sids_file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        return sids, {}
    classes = {name.strip() for name in (args.classes or "").split(",") if name.strip()}
    if not classes:
        raise SystemExit("srct-odds-recollect：--from-census 须配 --classes 分类名")
    return srct.recollect_sids_from_census(Path(args.from_census), classes), {
        "census": args.from_census,
        "classes": sorted(classes),
    }


def _cmd_srct_odds_recollect(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> None:
    """源T 1X2 欧赔定向核取（票 05）：空页/仅摘要原件的重取，留痕不覆盖。"""
    resolved = settings if settings is not None else get_settings()
    budget = srct.NightBudget(request_cap=args.request_cap)
    sids, origin = _recollect_sids(args)
    if not args.apply:
        text = json.dumps(
            {"sids": sids, "apply": False, "reason": args.reason, **origin},
            ensure_ascii=False,
        )
        sys.stdout.write(text + "\n")
        return
    store = CorpusStore(resolved.corpus_root)
    try:
        if client is None:
            with httpx.Client(verify=browser_ssl_context()) as owned:
                report = srct.recollect_odds(
                    store,
                    resolved,
                    owned,
                    sids,
                    reason=args.reason,
                    budget=budget,
                )
        else:
            report = srct.recollect_odds(
                store, resolved, client, sids, reason=args.reason, budget=budget
            )
    finally:
        store.close()
    _write_json(asdict(report), args.out)


def _write_json(payload: object, out: str | None) -> None:
    """报告落盘（给了 --out 才写并回显路径；否则回显正文）。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    if not out:
        sys.stdout.write(text)
        return
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    sys.stdout.write(json.dumps({"written": out}, ensure_ascii=False) + "\n")


def _cmd_srct_odds_time_audit(args: argparse.Namespace) -> None:
    """源T 欧赔时点审计（quant-data-repair 票 01/04；只读）：远期事件与下游暴露。"""
    report = odds_time_audit(min_days=args.min_days, replay=args.replay)
    replay = report.pop("replay", {})
    if args.out:
        Path(args.out).write_text(
            json.dumps(
                {**report, "replay": replay}, ensure_ascii=False, indent=2, default=str
            )
            + "\n",
            encoding="utf-8",
        )
    summary = {
        key: report[key]
        for key in (
            "snapshot_at",
            "min_days",
            "silver_version",
            "silver_built_at",
            "outlier_sids",
            "outlier_rows",
        )
    }
    summary["by_market"] = dict(
        sorted(Counter(row["market"] for row in report["outliers"]).items())
    )
    summary["downstream"] = {
        key: (len(value) if key == "baseline_rows" else value)
        for key, value in report["downstream"].items()
    }
    if replay:
        summary["replay"] = {
            "sids": len(replay),
            "far_rows_after": sum(c["far_rows"] for c in replay.values()),
            "post_kickoff_rows_after": sum(
                c["post_kickoff_rows"] for c in replay.values()
            ),
            "undated_rows_after": sum(c["undated_rows"] for c in replay.values()),
        }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_core15_coverage_audit(args: argparse.Namespace) -> None:
    """15 项赛事硬验收审计（quant-data-repair；只读）：三个分母与逐键去向。"""
    report = core15_coverage_audit(skip_raw=args.skip_raw)
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = {
        key: value for key, value in report.items() if not key.startswith("gaps")
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_draw_results_publish_time(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """DrawResult 源发布时刻证据提取（票 05）：缺省只读试跑，--apply 才回填。"""
    report = draw_results_publish_time_audit(apply=args.apply, settings=settings)
    rows = cast("list[dict[str, object]]", report.pop("rows"))
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {**report, "rows": rows}, ensure_ascii=False, indent=2, default=str
            )
            + "\n",
            encoding="utf-8",
        )
    sys.stdout.write(
        json.dumps(
            {**report, "row_count": len(rows)},
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n"
    )


def _cmd_srct_odds_silver_diff(args: argparse.Namespace) -> None:
    """两层语料前后差分（票 04；只读）：汇总回显并落 --out，逐键明细另落 jsonl。"""
    report = corpus_layer_diff(
        layer=args.layer,
        before=args.before,
        after=args.after,
        out=args.out,
        chunk_sids=args.chunk_sids,
    )
    slim = {**report, "outlier_sids": len(report.get("outlier_sids", []))}
    sys.stdout.write(json.dumps(slim, ensure_ascii=False, indent=2, default=str) + "\n")


def _cmd_standings_watermark(args: argparse.Namespace) -> None:
    """逐联赛积分榜水位（票 04；只读）：应有/现有/仍缺及原因，重算前后各跑一次。"""
    report = standings_watermark_report()
    if args.out:
        _write_json(report, args.out)
        report = {**report, "written": args.out}
    sys.stdout.write(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    )


def _cmd_srct_held_classify(args: argparse.Namespace) -> None:
    """已持有项逐键分类（票 04；只读）：汇总/逐键/缺原件三份清单落 --out-dir。"""
    report = srct_held_classify(out_dir=args.out_dir)
    slim = {
        key: value
        for key, value in report.items()
        if key not in {"by_competition", "time_criteria"}
    }
    sys.stdout.write(json.dumps(slim, ensure_ascii=False, indent=2, default=str) + "\n")


def _cmd_srct_endpoint_census(args: argparse.Namespace) -> None:
    """单项赛事端点盘点（票 05；只读）：逐 sid 三态落 jsonl，汇总落 --out。"""
    report = srct_endpoint_census(
        competition=args.competition,
        out=args.out,
        expected_missing=args.expected_missing,
    )
    sys.stdout.write(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    )


def _replay_progress(message: str) -> None:
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


def _cmd_baseline_replay_audit(args: argparse.Namespace) -> None:
    """
    冻结基准逐条重放（quant-data-repair 票 01；只读）：同一锚的几个输入版本。

    ``--by-day`` 按业务日分批跑完全部冻结行（全量重放审计），进度逐批写
    stderr——stdout 只有报告 JSON。``--db`` 显式指运行库（给绝对路径；缺省
    settings）。完整报告落盘含逐批汇总档与逐条重放。
    """
    resolved = get_settings()
    if args.db:
        resolved = resolved.model_copy(update={"db_path": Path(args.db)})
    report = baseline_replay_audit(
        business_date=args.business_date,
        anchor_label=args.anchor_label,
        settings=resolved,
        by_day=args.by_day,
        progress=_replay_progress,
    )
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = {
        key: report[key]
        for key in (
            "total",
            "explained",
            "unexplained",
            "recorded_mismatch",
            "degraded",
            "strict_replay",
            "classification",
            "identity_state",
            "isolated_far",
        )
        if key in report
    }
    if "batches" in report:
        summary["batches"] = report["batches"]
    if not args.quiet:
        summary["replays"] = [
            {
                key: replay[key]
                for key in (
                    "business_date",
                    "fixture_id",
                    "anchor_label",
                    "cutoff_at",
                    "classification",
                    "strict_replay",
                    "identity_state",
                    "sid",
                    "recorded_match",
                    "source_clock_match",
                    "bronze_capture_match",
                    "isolated_far",
                )
                if key in replay
            }
            for replay in report["replays"]
        ]
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_identity_closure() -> None:
    """七日结案窗读数（续修批 3）：连续绿日/周末覆盖/生命周期/重起日。"""
    report = tasks.identity_closure()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_identity_recompute(args: argparse.Namespace) -> None:
    """期末隔离全量复算（续修批 3）：快照上强制全量重建，逐 ID 对账。"""
    report = tasks.identity_recompute_audit(isolate=args.isolate)
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = {
        "through_day": report["through_day"],
        "consistent": report["consistent"],
        "degraded": report.get("degraded"),  # 非空=有面没真算，对平不可信
        "catalog_different": report["catalog"]["different"],
        "links_different": report["run_links_and_strategy_reads"]["different"],
        "isolated": report["isolated_fixture_ids"],
        "closure_ready": report["closure"]["closure_ready"],
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_cutover_recompute(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> None:
    """
    期末同输入隔离复算（quant-data-repair 票 06；只读）：成员与指纹逐键对平。

    生产库以只读连接打开并钉 ``PRAGMA query_only``——复算全程对生产库零写入；
    隔离重跑的临时文件（研究库备份、重训工件、成员清单 sidecar）落 ``--work-dir``
    下的一次性子目录，用完即删。``status`` 只在各层全对平、无漂移无降级无缺口
    时才是 matched；没真算的层在 ``not_recomputed`` 具名，成员是否对平另看
    ``members_matched``。报告不带 ``--out`` 时落语料树
    ``reports/batch5-observe/cutover-{截至日}.json``——结案门读的就是这一份。

    回测/训练/漏斗估值/策略查询四层的成员取观测窗内（切换当日的次日起，从
    语料树的日账推）；窗前的行只进 ``out_of_window`` 的参考分布，不比、不拦结案。
    回测重跑期间整段时间持有语料桥（corpus.duckdb）的只读锁：DuckDB 单写锁，
    持有期内写方开不了库——避开会写语料树的定拍（08:10 物化、08:40 gold 重建
    等）再跑，否则那一拍会因锁让位/失败。
    settings/now 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else get_settings()
    out_path = (
        Path(args.out)
        if args.out
        else identity_ledger.cutover_report_path(resolved.corpus_root, args.through)
    )
    conn = connect(resolved.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        report = tasks.cutover_recompute_audit(
            conn,
            through_day=args.through,
            out_path=out_path,
            settings=resolved,
            now=now,
            work_dir=Path(args.work_dir) if args.work_dir else None,
            reference_rerun=args.reference_rerun,
        )
    finally:
        conn.close()
    payload = report.to_dict()
    summary = {
        "through_day": payload["through_day"],
        "status": payload["status"],
        "members_matched": payload["members_matched"],
        "layers": {
            name: {
                key: layer[key]
                for key in ("matched", "mismatched", "unresolvable", "drifted")
                if key in layer
            }
            for name, layer in payload["layers"].items()
        },
        "drifted_inputs": {
            name: item["keys"] for name, item in payload["drifted_inputs"].items()
        },
        "degraded_inputs": payload["degraded_inputs"],
        "not_recomputed": payload["not_recomputed"],
        "report": str(out_path),
        "window": payload["window"],
        "out_of_window": payload["out_of_window"],
        "details": payload["details"],
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_identity_at(args: argparse.Namespace) -> None:
    """时点身份查询（续修规格 story 6）：当时有效的链接与可见报价证据（只读）。"""
    if args.fixture is None and args.jc is None:
        raise SystemExit("须给 --fixture 或 --jc 之一")
    if args.at is not None:
        try:
            mapping.normalize_instant(args.at)
        except ValueError:
            raise SystemExit(
                f"--at 不是可解析的 ISO 时刻(未带时区的按 UTC 读): {args.at}"
            ) from None
    report = tasks.identity_at(fixture_id=args.fixture, jc_match_id=args.jc, at=args.at)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_mapping_audit(args: argparse.Namespace) -> None:
    """映射审计报告（票 77）：分桶未映射/歧义率 + 起步门。"""
    report = mapping_audit()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_clubelo_elo(args: argparse.Namespace) -> None:
    """点时 Elo 按中文 canonical 队名查询（票 77 别名桥验收）。"""
    report = clubelo_elo_for_team(args.team, date.fromisoformat(args.date))
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_tm_coach_report() -> None:
    """TM 教练层覆盖报告（autoresearch 票 18 验收①；只读）。"""
    report = tm_coach_report()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_tm_coach_crosscheck(args: argparse.Namespace) -> None:
    """交叉核验报告（autoresearch 票 18 验收②；srct 教练名，只读）。"""
    report = tm_coach_crosscheck(window_days=args.window_days)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_tm_snapshot_sync(args: argparse.Namespace) -> None:
    """
    A1 冻结快照 → 研究库 bronze（feature-mining 票 08）。

    下载物走 --downloads-dir 独立目录（已存在且校验过的档零网络重下）。
    """
    settings = get_settings()
    conn = connect_research(args.db or settings.research_db_path)
    try:
        summary = tm_snapshot.sync_snapshot(
            conn,
            downloads_dir=Path(args.downloads_dir),
            base_url=args.base_url or tm_snapshot.DEFAULT_BASE_URL,
        )
    finally:
        conn.close()
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def _cmd_tm_player_bridge(args: argparse.Namespace) -> None:
    """
    身份桥 v1：源T pid×中文名锚 → 快照 player_id（票 08；语料只读）。

    输出 = 桥接率账（按 tier/联赛）+ 链接样例（含锚核对样本）+ 队列摘要。
    """
    settings = get_settings()
    conn = connect_research(args.db or settings.research_db_path)
    try:
        result, run_id = tpi.run_bridge(
            conn, corpus_root=Path(args.corpus_root or settings.corpus_root)
        )
        samples = tpi.sample_links(conn, limit=args.samples)
        report = {
            "run_id": run_id,
            "anchor_fixtures": result.anchor_fixtures,
            "pid_dob_conflicts": result.pid_dob_conflicts,
            "player_links": len(result.player_links),
            "player_queue": len(result.player_queue),
            "club_links": len(result.club_links),
            "club_queue": len(result.club_queue),
            "tiers": {
                tier: {
                    **asdict(stat),
                    "pid_bridge_rate": (
                        round(stat.pids_linked / stat.distinct_pids, 4)
                        if stat.distinct_pids
                        else None
                    ),
                }
                for tier, stat in result.account.tiers.items()
            },
            "leagues": {
                league: asdict(stat) for league, stat in result.account.leagues.items()
            },
            "queue_reasons": dict(
                sorted(Counter(item.reason for item in result.player_queue).items())
            ),
            "sample_links": samples,
        }
    finally:
        conn.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_tenure_silver() -> None:
    """源T 任期/队籍 silver 两表重建（票 09；语料→v61 两表，幂等）。"""
    report = srct_tenure_silver_rebuild()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_prematch_standings(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    赛前积分榜派生面重建（edge-deep 票 12 / E-48 H13 先行；幂等零请求）。

    fixture_universe 已结算赛果构造性重建（内容 PIT，票 29 设计稿）→
    prematch_standings（v63）；match_analysis 快照构建期 cross-validation
    （逐格一致率 ≥0.90，fail→quarantine 落 face_derive_state 可查）。
    settings 注入口只服务测试接缝（connect/migrate 走 settings.db_path，
    duck 桥缺席 degraded 零动作）。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        conn = connect(resolved.db_path, writable_peers=True)
        try:
            migrate(conn)
            with corpus_duckdb.reader(resolved) as duck_con:
                report = prematch_standings.rebuild_prematch_standings(
                    conn, store, duck_con
                )
        finally:
            conn.close()
    finally:
        store.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_decade_context(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    十年 as-of 四件套重建（feature-mining 票 07；幂等零请求，只写研究库）。

    fixture_universe 全量（含杯赛/未结算）→ 榜快照（PIT 12h 窗）/轮次/
    密集度/未来赛程 → 研究库 decade_* 三表（research v3）。--db 指定研究库
    路径（缺省 settings.research_db_path，worktree 本地新建即隔离）；
    --crosscheck 追加与主库 prematch_standings 2023+ 段偏差账（主库只读）。
    settings 注入口只服务测试接缝（duck 桥走 settings.corpus_root）。
    """
    resolved = settings if settings is not None else get_settings()
    with corpus_duckdb.reader(resolved) as duck_con:
        research = connect_research(args.db) if args.db else connect_research()
        try:
            report: dict[str, object] = decade_context.rebuild_decade_context(
                research, duck_con
            )
            if args.crosscheck and "degraded" not in report:
                main_conn = connect(
                    args.main_db if args.main_db else resolved.db_path, readonly=True
                )
                try:
                    report["crosscheck_prematch_standings"] = (
                        decade_context.crosscheck_prematch_standings(
                            research, main_conn
                        )
                    )
                finally:
                    main_conn.close()
        finally:
            research.close()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_tenure_reconcile(args: argparse.Namespace) -> None:
    """两源对账报告（票 09；只读，ADR-0012 报告不硬配）。"""
    report = srct_tenure_two_source_report(db_path=args.db_path)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_srct_tenure_replay(args: argparse.Namespace) -> None:
    """教练面映射率内存重放（票 11；只读，run_params 留痕）。"""
    report = srct_tenure_coach_replay(
        db_path=args.db_path,
        season_from=args.season_from,
        season_to=args.season_to,
        competitions=tuple(args.competitions),
    )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_six_axes_derive() -> None:
    """六轴 ②④ 两面重建（vision-build 票 09 运维步；幂等全量）。"""
    report = six_axes_derive()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_six_axes_report() -> None:
    """六轴只读报告（票 09 验收面：②覆盖切片 + ④派生现态）。"""
    report = six_axes_report()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_archive_538(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    csv_path: Path | None = None,
) -> None:
    """
    538 终版档案一次性入库（票 55/56 切片 16）。

    原档进 raw + CorpusScope silver 小表（幂等重建；树内已有 raw 时源档
    缺席也可重建）。settings/csv_path 注入口只服务测试接缝；缺省源档取
    research/21 留档。
    """
    resolved = settings if settings is not None else get_settings()
    store = CorpusStore(resolved.corpus_root)
    try:
        report = archive538.ingest_archive_538(
            store, csv_path if csv_path is not None else args.csv
        )
        duckdb_path = corpus_duckdb.build_corpus_duckdb(store)
    finally:
        store.close()
    payload = {**asdict(report), "duckdb": str(duckdb_path)}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def completeness_report(
    conn: sqlite3.Connection,
    *,
    competitions: tuple[str, ...],
    seasons: tuple[str, ...],
) -> dict[str, Any]:
    """Fdhist 语料完整性：每联赛每季行数/收盘缺口；缺季即缺口（显式列出）。"""
    coverage = {
        (str(row["competition"]), str(row["season"])): row
        for row in rs_store.hist_season_coverage(conn, competitions)
    }
    per_competition: dict[str, dict[str, dict[str, int]]] = {}
    total_rows = 0
    for competition in competitions:
        entry: dict[str, dict[str, int]] = {}
        for season in seasons:
            row = coverage.get((competition, season))
            if row is None:
                entry[season] = {"rows": 0}
                continue
            total_rows += int(row["rows"])
            entry[season] = {
                "rows": int(row["rows"]),
                "psc_missing": int(row["psc_missing"]),
                "avgc_missing": int(row["avgc_missing"]),
            }
        per_competition[competition] = entry
    return {
        "seasons": list(seasons),
        "total_rows": total_rows,
        "per_competition": per_competition,
    }


def _cmd_corpus_report(args: argparse.Namespace) -> None:
    """十年语料报表（票 46）：完整性 + 可选 openfootball 交叉验证。"""
    seasons = tuple(args.seasons) if args.seasons else fdhist.SEASONS
    with task_conn() as conn:
        report: dict[str, object] = {
            "completeness": completeness_report(
                conn, competitions=fdhist.FD_COMPETITIONS, seasons=seasons
            )
        }
        if args.cross_check:
            with httpx.Client(verify=browser_ssl_context()) as client:
                report["cross_check"] = openfootball.cross_check_dict(
                    openfootball.cross_check_fdhist(
                        conn, get_settings(), client, seasons=seasons
                    )
                )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_pool_replay_report(args: argparse.Namespace) -> None:
    """彩池 v2 搏冷十年复验报告（票 51）：只读，纯函数确定性。"""
    seasons = tuple(args.seasons) if args.seasons else fdhist.SEASONS
    with task_conn() as conn:
        report = pool_replay_report(
            conn, competitions=fdhist.FD_COMPETITIONS, seasons=seasons
        )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_drift_replay_report(args: argparse.Namespace) -> None:
    """开→收漂移复验报告（票 54）：只读，纯函数确定性。"""
    seasons = tuple(args.seasons) if args.seasons else fdhist.SEASONS
    with task_conn() as conn:
        report = drift_replay_report(
            conn, competitions=fdhist.FD_COMPETITIONS, seasons=seasons
        )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_pool_backfill(args: argparse.Namespace) -> None:
    """彩池历史彩果回填：官方 V2 逐期倒查（票 68；已有官方面自动跳过）。"""
    payload = tasks.pool_backfill(periods=args.periods)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_set_alias(args: argparse.Namespace) -> None:
    """人工覆盖：给 canonical 球队追加 manual 别名（即时生效，票 25）。"""
    with task_conn() as conn:
        try:
            team_align.set_manual_alias(conn, args.team, args.alias)
        except LookupError as exc:
            raise SystemExit(str(exc)) from exc
        logger.info("alias set: {} -> {}", args.alias, args.team)


def _cmd_align_report() -> None:
    """五大 hist 队名对当前别名的覆盖率报告。"""
    with task_conn() as conn:
        report = team_align.build_alignment_report(conn)
        for competition, item in sorted(report.per_competition.items()):
            logger.info(
                "{}: {}/{} matched", competition, item["matched"], item["total"]
            )
        logger.info("overall coverage: {:.1%} ({})", report.coverage, report.status)
        if report.status == "degraded":
            logger.warning(
                "alignment degraded：覆盖率 < {:.0%}（identity 票 02 守门阈值）",
                team_align.ALIGNMENT_DEGRADED_COVERAGE,
            )
        if report.unmatched:
            logger.warning("unmatched: {}", report.unmatched)


def _cmd_accuracy_score() -> None:
    """前瞻准确率评分（auto-paper 票 02）：已结算 ML 覆盖场逐玩法评（幂等）。"""
    from goalx_backend.evaluation import accuracy  # noqa: PLC0415

    with task_conn() as conn:
        stats = accuracy.score_settled_fixtures(conn)
    logger.info("accuracy scores: {}", stats)


def _cmd_seed_demo() -> None:
    """写入演示/E2E 种子（拒绝非隔离库；票 36）。"""
    from goalx_backend.data.ingest.demo import seed_demo  # noqa: PLC0415

    conn = connect(writable_peers=True)
    try:
        migrate(conn)
        info = seed_demo(conn)
        logger.info("demo seeded: {}", info)
    finally:
        conn.close()


def _cmd_e2e_corpus() -> None:
    """生成 corpus 主链 e2e 夹具（boundary-hardening 票 06；须隔离库）。"""
    from goalx_backend.data.ingest.e2e_corpus import (  # noqa: PLC0415
        build,
        ensure_isolated_db,
        require_isolated_paths,
    )

    require_isolated_paths(get_settings())  # 裸跑守卫:缺省路径=主库/真实语料树,拒
    conn = connect(writable_peers=True)
    try:
        migrate(conn)
        ensure_isolated_db(conn)  # 同 seed-demo 红线：拒绝写主库伪造实采
    finally:
        conn.close()
    manifest = build(get_settings())
    logger.info("e2e corpus fixture: {}", manifest["manifest_path"])


def build_parser() -> argparse.ArgumentParser:  # noqa: PLR0915 随票累加的平铺 argparse
    """CLI 参数。"""
    parser = argparse.ArgumentParser(prog="goalx", description="goalx 运维命令")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="执行 schema 迁移")
    sub.add_parser("ingest-jingcai", help="手动拉一次竞彩快照")
    sub.add_parser(
        "reprocess-sporttery",
        help="重解析 sporttery 原始证据入库(票 38 存量单固修正,幂等)",
    )
    sub.add_parser("ingest-odds", help="手动拉一次欧赔(走 credit 护栏)")
    sub.add_parser(
        "propline-capture", help="手动拉一次 PropLine 快照(备用源重启入口,票 06)"
    )
    sub.add_parser("ingest-hist", help="导入五大三季历史底座")
    sub.add_parser("audit-ledger", help="只读核查旧账与更正历史")
    ledger_digest_parser = sub.add_parser(
        "ledger-digest",
        help="「当前有效裁决」digest 渲染(edge-iterate 票 03:陈旧门 fail-loud)",
    )
    ledger_digest_parser.add_argument(
        "--check",
        action="store_true",
        help="只跑陈旧/指针门校验,不写 digest",
    )
    ledger_digest_parser.add_argument(
        "--allow-stale",
        action="store_true",
        help="陈旧时仍输出草稿到 stdout(不写盘),仅供检查",
    )
    sub.add_parser("settle", help="手动结算批跑")
    sub.add_parser(
        "sync-draw-results",
        help="手动跑一次赛果自动同步(官方源,票 44)",
    )
    sub.add_parser(
        "official-reconcile",
        help="赛果日终审计+清单报告(源D+openfootball,票 44)",
    )
    train = sub.add_parser("train-models", help="训练五大 DC 模型(票 26)")
    train.add_argument(
        "--competitions",
        nargs="*",
        default=list(TIER1_COMPETITIONS),
        help="fd 联赛代码(默认五大,可加 N1 荷甲)",
    )
    train.add_argument(
        "--half-life", type=float, default=365.0, help="时间衰减半衰期(天)"
    )
    train.add_argument(
        "--bootstrap", type=int, default=50, help="bootstrap 重采样数(0 关闭)"
    )
    forecast = sub.add_parser("forecast", help="生成一个业务日的 ML Forecast(票 27)")
    forecast.add_argument("--date", help="业务日 YYYY-MM-DD(默认今天,北京时间)")
    sub.add_parser("align-report", help="hist 队名对齐覆盖率报告(票 25)")
    sub.add_parser(
        "accuracy-score",
        help="前瞻准确率评分(已结算ML覆盖场,幂等,auto-paper票02)",
    )
    alias = sub.add_parser("set-alias", help="人工覆盖球队别名(票 25)")
    alias.add_argument("team", help="canonical 球队名(中文)")
    alias.add_argument("alias", help="外部别名(如 fd 英文名)")
    backtest = sub.add_parser(
        "backtest", help="跑一次十年回测(gold 消费,walk-forward,票 13)"
    )
    sub.add_parser(
        "research-backfill",
        help="运行面库 backtest 历史一次性搬入研究库(票 07②,幂等)",
    )
    backtest.add_argument("--label", default="manual", help="run 标签")
    backtest.add_argument(
        "--haircut",
        type=float,
        default=None,
        help="auto=校准值(不足回落默认) 或直接给数值(如 0.10)；缺省=auto",
    )
    backtest.add_argument(
        "--competitions",
        nargs="*",
        default=list(bt.DECADE_COMPETITIONS),
        help="fd 联赛代码(缺省=11 重叠联赛全量)",
    )
    backtest.add_argument(
        "--start",
        default=bt.DECADE_START,
        help="窗口起点(北京墙钟日,含端点;此前场次只进训练池)",
    )
    backtest.add_argument(
        "--end",
        default=None,
        help="窗口终点(北京墙钟日,含端点;缺省=数据尾)",
    )
    backtest.add_argument("--no-parlay", action="store_true", help="关闭 2串1 模拟")
    backtest.add_argument(
        "--markets",
        nargs="*",
        default=["had", "hhad", "ttg"],
        help="下注玩法(2026-10-10 解锁裁决后缺省三玩法)",
    )
    backtest.add_argument(
        "--min-train",
        type=int,
        default=100,
        help="每周最小训练样本",
    )
    backtest.add_argument(
        "--fair-source",
        choices=("auto", "psc", "avgc"),
        default="auto",
        help="公允基准来源: auto=时代感知正典链; psc/avgc=只用该源(票 34)",
    )
    backtest.add_argument(
        "--bet-filter",
        choices=list(bt.VALID_BET_FILTERS),
        default="off",
        help="下注过滤(票 04):off=缺省;buckets=错价桶门控;random=同接受率安慰剂",
    )
    backtest.add_argument(
        "--model",
        choices=list(bt.VALID_MODELS),
        default="dc",
        help="模型线(票 02):dc=缺省 Dixon-Coles;gbm=lightgbm had-only",
    )
    backtest.add_argument(
        "--gbm-tuning",
        choices=list(bt.VALID_GBM_TUNINGS),
        default="off",
        help=(
            "GBM 调参(method-audit 票 08):off=缺省不调参;"
            "grid=prereg 冻结 9 格小网格+窗内验证 early stopping(仅 model=gbm)"
        ),
    )
    backtest.add_argument(
        "--calibration",
        choices=list(CALIBRATION_KINDS),
        default="off",
        help="校准层(票 01):off=缺省不变;temperature/isotonic=按联赛walk-forward",
    )
    backtest.add_argument(
        "--calibration-min-samples",
        type=int,
        default=200,
        help="校准冷启动阈值(联赛内历史不足即透传)",
    )
    backtest.add_argument(
        "--calibration-window",
        type=int,
        default=1000,
        help="校准拟合尾随窗样本数(0=全历史)",
    )
    backtest.add_argument(
        "--fusion",
        choices=list(FUSION_MODES),
        default="off",
        help="市场融合层(票 02):off=缺省不变;global/era=α 尾随窗网格学习",
    )
    backtest.add_argument(
        "--fusion-min-samples",
        type=int,
        default=200,
        help="融合冷启动阈值(联赛内历史不足即不融合)",
    )
    backtest.add_argument(
        "--fusion-window",
        type=int,
        default=1000,
        help="α 学习尾随窗样本数(0=全历史)",
    )
    backtest.add_argument(
        "--residual",
        choices=list(RESIDUAL_MODES),
        default="off",
        help="判别层(票 03):off=缺省不变;on=错价桶特征残差调整;"
        + "placebo=特征错位安慰剂对照",
    )
    backtest.add_argument(
        "--residual-min-samples",
        type=int,
        default=300,
        help="判别层冷启动阈值(联赛内历史不足即透传)",
    )
    backtest.add_argument(
        "--residual-window",
        type=int,
        default=1000,
        help="判别层拟合尾随窗样本数(0=全历史)",
    )
    sub.add_parser("baseline-compare", help="基准分期质检+psc/avgc 对照新 run(票 34)")
    guardrail = sub.add_parser(
        "guardrail-report",
        help="护栏十年复验(票 18:触发面+被拦结局,只描述不改参数)",
    )
    guardrail.add_argument(
        "--haircut",
        type=float,
        default=0.10,
        help="护栏阈值用的 haircut(与引擎 run 同值复验;默认 0.10)",
    )
    sub.add_parser(
        "haircut-decade",
        help="haircut 十年重估(票 17:JC SP×gold 收盘,sp-close:* 行,引擎默认不动)",
    )
    sub.add_parser(
        "market-lambda-report",
        help="market-λ 联合反推 P1(票 16:1X2+OU 联合 vs 单反推,不接引擎)",
    )
    sub.add_parser(
        "unlock-report",
        help="hhad/ttg 解锁判定报告(票 15:真实线 vs 反推,分era×联赛,不改动引擎)",
    )
    decade_skill_parser = sub.add_parser(
        "decade-skill-report",
        help="十年分时代技能报告(票 19:era×联赛×玩法,预测面+下注面)",
    )
    decade_skill_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;冒烟 run 会顶替同名报告,"
        + "十年报告建议显式指定 run-id)",
    )
    clv_decade_parser = sub.add_parser(
        "clv-decade-report",
        help="CLV 十年仪表盘(票 20:结构校验+早锁价值+线漂移,观察性)",
    )
    clv_decade_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;十年报告建议显式指定)",
    )
    book_close_parser = sub.add_parser(
        "book-close-align",
        help="书商×每场收盘对齐件物化(fm 票 05:研究库面,增量+覆盖率账)",
    )
    book_close_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path;worktree 跑传本地路径)",
    )
    book_close_parser.add_argument(
        "--full", action="store_true", help="全量重建(缺省按水位增量)"
    )
    book_close_parser.add_argument(
        "--coverage-only",
        action="store_true",
        help="跳物化只出 top-8×14 联赛覆盖率账",
    )
    jc_srct_parser = sub.add_parser(
        "jc-srct-identity",
        help="JC SP↔源T sid 历史身份对齐件(fm 票 06:研究库面,增量+对齐率账)",
    )
    jc_srct_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path;worktree 跑传本地路径)",
    )
    jc_srct_parser.add_argument(
        "--full",
        action="store_true",
        help="全量重建(缺省输入指纹不变则零动作)",
    )
    jc_srct_parser.add_argument(
        "--account-only",
        action="store_true",
        help="跳物化只出按季对齐率账",
    )
    stoploss_parser = sub.add_parser(
        "srct-stoploss-report",
        help="批0止损对账:排除名单/解绑/错价逐项账/读口守卫/基线分母复核(srct-identity-repair)",
    )
    stoploss_parser.add_argument(
        "--baseline",
        default="",
        help="逐ID基线底稿路径(缺省不复核分母)",
    )
    stoploss_parser.add_argument(
        "--bridge-db",
        default="",
        help="桥研究库路径(缺省不对账桥面)",
    )
    freeze_parser = sub.add_parser(
        "srct-freeze-baseline",
        help="批0冻结:完整桥表+源T维表+manifest 落证据目录(srct-identity-repair)",
    )
    freeze_parser.add_argument(
        "--out",
        required=True,
        help="证据输出目录(板内 evidence/)",
    )
    freeze_parser.add_argument(
        "--bridge-db",
        default="",
        help="桥研究库路径(缺省 settings.research_db_path)",
    )
    sub.add_parser(
        "srct-day-catalog",
        help="批1全赛事日页目录 day_catalog 重物化(srct-identity-repair:无scope过滤)",
    )
    reconcile_parser = sub.add_parser(
        "srct-identity-reconcile",
        help="批1 v2目录身份面物化+全官方ID对平报告(srct-identity-repair)",
    )
    reconcile_parser.add_argument(
        "--baseline",
        default="",
        help="批0冻结逐ID底稿 jsonl.gz(缺省跳过新旧对照段)",
    )
    reconcile_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path)",
    )
    reconcile_parser.add_argument(
        "--out",
        default="",
        help="报告 JSON 落盘路径(附 .detail.jsonl.gz 逐ID明细;缺省仅 stdout)",
    )
    reconcile_parser.add_argument(
        "--full",
        action="store_true",
        help="绕过输入指纹强制全量重建",
    )
    reconcile_parser.add_argument(
        "--league-free-census",
        default="",
        help="高风险官方ID普查JSONL落盘路径(一行一ID;计数入报告;缺省不出)",
    )
    alerts_parser = sub.add_parser(
        "ops-alert-check",
        help="W0-2: 常开单机健康巡检与 macOS/SMTP 双通道去重告警",
    )
    ops_parser = sub.add_parser(
        "ops",
        help=(
            "D-5/D-6: 运维命令组（deploy-macos / migrate-storage-v2 / "
            "backup-core / restore-core / verify-backup）"
        ),
    )
    ops_sub = ops_parser.add_subparsers(dest="ops_command", required=True)
    deploy_parser = ops_sub.add_parser(
        "deploy-macos",
        help="D-5: 单进程 Granian+APScheduler macOS LaunchAgent 预检/安装/卸载",
    )
    deploy_parser.add_argument(
        "--mode",
        choices=("precheck", "install", "uninstall"),
        default="precheck",
    )
    deploy_parser.add_argument(
        "--plist-path",
        default=str(ops_deploy.DEFAULT_LAUNCHAGENT_PLIST),
    )
    deploy_parser.add_argument("--host", default="127.0.0.1")
    deploy_parser.add_argument("--port", type=int, default=8000)
    deploy_parser.add_argument("--log-dir", default=None)
    deploy_parser.add_argument("--db-path", default=None)
    deploy_parser.add_argument("--research-db-path", default=None)
    deploy_parser.add_argument(
        "--storage-mode", choices=("auto", "legacy", "v2"), default=None
    )
    deploy_parser.add_argument("--only", default=None)
    deploy_parser.add_argument("--web-dist", default=None)
    deploy_parser.add_argument("--load", action="store_true")
    deploy_parser.add_argument("--yes", action="store_true")

    migrate_top_parser = sub.add_parser(
        "migrate-storage-v2",
        help="D-6: 停服迁移旧三库至五域三纯净 STRICT SQLite 基线",
    )
    _add_migrate_storage_v2_args(migrate_top_parser)

    ops_migrate_parser = ops_sub.add_parser(
        "migrate-storage-v2",
        help="D-6: 停服迁移旧三库至五域三纯净 STRICT SQLite 基线",
    )
    _add_migrate_storage_v2_args(ops_migrate_parser)

    ops_relocate_rag = ops_sub.add_parser(
        "relocate-rag-embeddings",
        help="停服低峰值迁出 rag_embeddings 至 catalog 并压缩 workstation",
    )
    ops_relocate_rag.add_argument("--state-root", default=None)
    relocate_mode = ops_relocate_rag.add_mutually_exclusive_group()
    relocate_mode.add_argument(
        "--dry-run", action="store_true", help="仅检查并输出迁出计划"
    )
    relocate_mode.add_argument(
        "--yes", action="store_true", help="确认停服执行低峰值迁出"
    )

    backup_parser = ops_sub.add_parser(
        "backup-core",
        help="D-6: 执行 SQLite Online Backup API + SHA-256 + GFS 热备",
    )
    backup_parser.add_argument("--profile", choices=("core", "full"), default="core")
    backup_parser.add_argument("--state-root", default=None)
    backup_parser.add_argument("--dest", default=None)
    backup_parser.add_argument("--dbs", default=None)
    backup_parser.add_argument("--max-dir-bytes", type=int, default=None)
    backup_parser.add_argument("--min-free-bytes", type=int, default=None)
    backup_parser.add_argument("--force", action="store_true")

    restore_parser = ops_sub.add_parser(
        "restore-core",
        help="D-6: 校验并安全恢复热备归档（活跃锁 fail-closed）",
    )
    restore_parser.add_argument("--archive", required=True)
    restore_parser.add_argument("--state-root", default=None)
    restore_parser.add_argument("--dbs", default=None)

    verify_parser = ops_sub.add_parser(
        "verify-backup",
        help="D-6: 校验热备归档或单库 SQLite 完整性",
    )
    verify_target = verify_parser.add_mutually_exclusive_group(required=True)
    verify_target.add_argument("--archive", default=None)
    verify_target.add_argument("--database", default=None)
    alerts_parser.add_argument(
        "--dry-run", action="store_true", help="只检查并打印，不发通知不落账"
    )
    alerts_parser.add_argument(
        "--anchor-coverage",
        type=float,
        default=None,
        help="当日在售尖锐锚覆盖率 [0, 1]（不传则该项保持未评估，不触发误恢复）",
    )
    alerts_parser.add_argument(
        "--json", action="store_true", dest="as_json", help="输出 JSON 报告"
    )
    dispositions_parser = sub.add_parser(
        "srct-identity-dispositions",
        help="票02第三批:研究目录非strict官方ID逐项处置+15项阶段归属复核(只读)",
    )
    dispositions_parser.add_argument(
        "--db", required=True, help="研究库路径(只读打开,不迁移)"
    )
    dispositions_parser.add_argument(
        "--out", required=True, help="处置 JSONL 落盘路径(一行一ID)"
    )
    dispositions_parser.add_argument(
        "--day-catalog-parquet",
        default="",
        help="源T 日页目录 parquet(内存视图;缺省开语料桥只读)",
    )
    dispositions_parser.add_argument(
        "--corpus-root",
        default="",
        help="语料树根(读竞彩 bronze 官方终态;缺省 settings)",
    )
    dispositions_parser.add_argument(
        "--no-official",
        action="store_true",
        help="不读竞彩 bronze(不判无效/取消、不核结算比分)",
    )
    dispositions_parser.add_argument(
        "--phase-review", default="", help="阶段归属复核 JSONL 落盘路径(缺省不出)"
    )
    dispositions_parser.add_argument(
        "--summary", default="", help="计数 JSON 落盘路径(缺省仅 stdout)"
    )
    dispositions_parser.add_argument(
        "--as-of", default="", help="待源窗基准日 YYYY-MM-DD(缺省取面的最近构建日)"
    )
    restore_parser = sub.add_parser(
        "srct-restore-audit",
        help="批4恢复对账:五玩法/首发/Elo/Understat四面只读复算(srct-identity-repair)",
    )
    restore_parser.add_argument(
        "--out", default="", help="证据 JSON 落盘路径(缺省仅 stdout)"
    )
    adjudicate_parser = sub.add_parser(
        "identity-adjudicate",
        help="批5人工裁决通道:--queue 待裁队列/落账须 --apply(append-only)",
    )
    adjudicate_parser.add_argument(
        "--db", default="", help="研究库路径(缺省 settings.research_db_path)"
    )
    adjudicate_parser.add_argument(
        "--queue", action="store_true", help="只出待裁队列(默认行为的显式位)"
    )
    adjudicate_parser.add_argument(
        "--subject", default="", help="裁决对象键(jc_match_id 等)"
    )
    adjudicate_parser.add_argument(
        "--kind",
        default="",
        choices=list(jc_srct_identity.ADJUDICATION_KINDS),
        help="裁决族",
    )
    adjudicate_parser.add_argument(
        "--decision",
        default="",
        choices=list(jc_srct_identity.ADJUDICATION_DECISIONS),
        help="裁定",
    )
    adjudicate_parser.add_argument("--sid", default="", help="force_link 目标 sid")
    adjudicate_parser.add_argument("--reason", default="", help="裁定理由(必填)")
    adjudicate_parser.add_argument("--evidence", default="", help="证据引用(必填)")
    adjudicate_parser.add_argument("--by", default="", help="裁决人(必填)")
    adjudicate_parser.add_argument(
        "--supersedes", type=int, default=None, help="修订旧行 id(append-only 修订链)"
    )
    adjudicate_parser.add_argument(
        "--apply", action="store_true", help="显式落账(不带则拒绝写)"
    )
    variant_parser = sub.add_parser(
        "identity-variant",
        help="手动名变体通道(v10):--list 全表/落账须 --apply(append-only)",
    )
    variant_parser.add_argument(
        "--db", default="", help="研究库路径(缺省 settings.research_db_path)"
    )
    variant_parser.add_argument(
        "--list", action="store_true", help="列出全部变体行(默认行为的显式位)"
    )
    variant_parser.add_argument("--jc", default="", help="JC 侧名(必填)")
    variant_parser.add_argument("--srct", default="", help="源T 侧名(必填)")
    variant_parser.add_argument("--evidence", default="", help="证据引用(必填)")
    variant_parser.add_argument("--by", default="", help="裁决人(必填)")
    variant_parser.add_argument("--note", default="", help="注记(可选)")
    variant_parser.add_argument(
        "--apply", action="store_true", help="显式落账(不带则拒绝写)"
    )
    verify_bind_parser = sub.add_parser(
        "propline-verify-bind",
        help="批1 PropLine事件双侧重验+显式绑定(srct-identity-repair;--apply才落库)",
    )
    verify_bind_parser.add_argument("--by", default="", help="裁决人（--apply 必填）")
    verify_bind_parser.add_argument(
        "--evidence", default="", help="双方独立证据来源（--apply 必填）"
    )
    verify_bind_parser.add_argument("--fixture", required=True, help="fixtures.id")
    verify_bind_parser.add_argument("--event", required=True, help="PropLine event_id")
    verify_bind_parser.add_argument(
        "--apply",
        action="store_true",
        help="验证通过后执行绑定(缺省 dry-run)",
    )
    backfill_parser = sub.add_parser(
        "propline-backfill-verified",
        help="批3 已验证绑定归档回填入哨兵面(683467承接;--apply才落库)",
    )
    backfill_parser.add_argument(
        "--apply",
        action="store_true",
        help="回填落库(缺省 dry-run 只盘点)",
    )
    settlement_parser = sub.add_parser(
        "jc-settlement-audit",
        help="批2 JC终态与官方结算四节证据170/88/24/23(srct-identity-repair)",
    )
    settlement_parser.add_argument(
        "--baseline",
        default="",
        help="批0冻结逐ID底稿 jsonl.gz(88另表段依赖;缺省跳过该段验收)",
    )
    settlement_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path)",
    )
    settlement_parser.add_argument(
        "--out",
        default="",
        help="报告 JSON 落盘路径(缺省仅 stdout)",
    )
    goals4_parser = sub.add_parser(
        "zucai-goals4-heal",
        help="批2 GOALS4错键22期game=94原证核验+治愈/隔离(srct-identity-repair)",
    )
    goals4_parser.add_argument(
        "--evidence-dir",
        default="",
        help="原证 JSON 归档目录(缺省不落盘)",
    )
    goals4_parser.add_argument(
        "--apply",
        action="store_true",
        help="核验通过期重落 jqc 键+失败期隔离登记(缺省 dry-run)",
    )
    jc_gold_parser = sub.add_parser(
        "jc-hhad-gold",
        help="JC hhad gold 接线面物化(hhad-impl I-03:五特征+距停售时长+singleList 旗)",
    )
    jc_gold_parser.add_argument(
        "--db",
        default="",
        help="桥研究库路径(缺省 settings.research_db_path;须先跑 jc-srct-identity)",
    )
    hhad_replay_parser = sub.add_parser(
        "hhad-replay",
        help="hhad 并列臂回放(hhad-impl I-05:prereg 冻结口径,一读不回头)",
    )
    hhad_replay_parser.add_argument(
        "--out",
        default=".scratch/hhad-impl-20261115/i05-hhad-replay.json",
        help="report JSON 落盘路径(单次落盘,重跑仅限复现门失败)",
    )
    signal_parser = sub.add_parser(
        "signal-attribution-report",
        help="信号级归因(票 21:残差×收盘族特征分桶,观察性探索)",
    )
    signal_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;十年报告建议显式指定)",
    )
    news_parser = sub.add_parser(
        "guardian-news-pilot",
        help="NewsShock P0 抽取器试点(票 04:卫报→事件silver,有界)",
    )
    news_parser.add_argument(
        "--competition", default="E0", help="fd 联赛码(缺省 E0 英超)"
    )
    news_parser.add_argument(
        "--seasons",
        nargs="*",
        default=["2024-25", "2025-26"],
        help="试点赛季(缺省 2024-25+2025-26;注意 E0 轨迹收盘自 2024-25 起,"
        + "2023-24 无引擎预测面)",
    )
    news_parser.add_argument(
        "--limit",
        type=int,
        default=400,
        help="LLM 抽取文章上限(成本护栏)",
    )
    news_parser.add_argument(
        "--fixture-budget",
        type=int,
        default=None,
        help="按独立场次的有界预算(票07;预算在 --limit 文章池内生效)",
    )
    funnel_parser = sub.add_parser(
        "guardian-news-funnel",
        help="扩样收敛表(票07:候选→独立场次→可检验;表先行预算另裁)",
    )
    funnel_parser.add_argument(
        "--competition",
        type=str,
        default="E0",
        help="联赛码(缺省 E0)",
    )
    funnel_parser.add_argument(
        "--seasons",
        type=str,
        nargs="+",
        default=["2024-25", "2025-26"],
        help="赛季(缺省 2024-25+2025-26 两季,票07 裁决)",
    )
    bucket_reaudit_parser = sub.add_parser(
        "bucket-reaudit",
        help="错价桶方向映射限定复核(票03:严格正侧+等量分层对照,一次性)",
    )
    bucket_reaudit_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="源 run(须与 signal-attribution 报告同 run;缺省=最新 done)",
    )
    news_signal_parser = sub.add_parser(
        "news-signal-report",
        help="事件信号PIT回放(票 05:事件×残差×price-in,观察性)",
    )
    news_signal_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="预测 run(残差来源;缺省=最新 done)",
    )
    model_layers_parser = sub.add_parser(
        "model-layers-report",
        help="模型层对照(model-iterate 票 01:校准变体 vs 基线)",
    )
    model_layers_parser.add_argument(
        "--baseline-run-id",
        type=int,
        required=True,
        help="基线 run(通常=十年基线 run=5)",
    )
    model_layers_parser.add_argument(
        "--treatment",
        action="append",
        required=True,
        help="变体 label:run_id(可重复,如 t01-iso:6)",
    )
    sub.add_parser("calibrate-haircut", help="haircut 配对样本校准(票 30)")
    sub.add_parser("clv-reconcile", help="已结算注单 CLV 对账+报表(票 32)")
    elo_query = sub.add_parser(
        "clubelo-elo",
        help="点时 Elo 按中文 canonical 队名查询(票 77 别名桥)",
    )
    elo_query.add_argument("--team", required=True, help="canonical 中文队名")
    elo_query.add_argument("--date", required=True, help="查询日 YYYY-MM-DD")
    sub.add_parser(
        "tm-coach-report",
        help="TM教练层联赛×赛季覆盖报告(autoresearch票18;只读)",
    )
    tm_cross = sub.add_parser(
        "tm-coach-crosscheck",
        help="srct教练名交叉核验(autoresearch票18;只读,诚实小样本)",
    )
    tm_cross.add_argument(
        "--window-days", type=int, default=45, help="边界前后观察窗(默认 45 日)"
    )
    tm_snap = sub.add_parser(
        "tm-snapshot-sync",
        help="A1冻结快照→研究库bronze(feature-mining票08;校验+落库,可重跑)",
    )
    tm_snap.add_argument(
        "--downloads-dir",
        required=True,
        help="下载档独立目录(已存在且校验过的档零网络复用)",
    )
    tm_snap.add_argument(
        "--db", default="", help="研究库路径(缺省 Settings.research_db_path)"
    )
    tm_snap.add_argument("--base-url", default="", help="R2 基 URL(缺省内置冻结基线桶)")
    tm_bridge = sub.add_parser(
        "tm-player-bridge",
        help="身份桥v1:源Tpid×中文名锚→快照player_id(feature-mining票08)",
    )
    tm_bridge.add_argument(
        "--corpus-root", default="", help="语料树根(缺省 Settings.corpus_root;只读)"
    )
    tm_bridge.add_argument(
        "--db", default="", help="研究库路径(缺省 Settings.research_db_path)"
    )
    tm_bridge.add_argument(
        "--samples", type=int, default=10, help="输出锚核对样例行数(默认 10)"
    )
    sub.add_parser(
        "srct-tenure-silver",
        help="源T任期/队籍silver两表重建(mining-loop票09;语料→v61,幂等)",
    )
    tenure_recon = sub.add_parser(
        "srct-tenure-reconcile",
        help="源T×TM任期两源对账(mining-loop票09;只读,报告不硬配)",
    )
    tenure_recon.add_argument(
        "--db-path",
        default=None,
        help="TM侧库路径覆盖(缺省settings.db_path;只读URI打开)",
    )
    tenure_replay = sub.add_parser(
        "srct-tenure-replay",
        help=("教练面映射率内存重放(mining-loop票11;只读,hist窗→双侧/任一侧率)"),
    )
    tenure_replay.add_argument(
        "--db-path",
        default=None,
        help="hist侧库路径覆盖(缺省settings.db_path;只读URI打开)",
    )
    tenure_replay.add_argument(
        "--season-from",
        default=srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[0],
        help=f"hist起始季码(默认{srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[0]}=S7搜索窗)",
    )
    tenure_replay.add_argument(
        "--season-to",
        default=srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[1],
        help=f"hist结束季码(默认{srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[1]}=S7搜索窗)",
    )
    tenure_replay.add_argument(
        "--competitions",
        nargs="*",
        default=["E0", "E1"],
        help="fd联赛域(默认E0 E1=GB双联赛)",
    )
    sub.add_parser(
        "prematch-standings",
        help="赛前积分榜派生面重建(edge-deep票12/E-48 H13;构造性PIT,幂等)",
    )
    decade_parser = sub.add_parser(
        "decade-context",
        help="十年as-of四件套重建(feature-mining票07;榜/轮/密集度/赛程,研究库,幂等)",
    )
    decade_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省settings.research_db_path;worktree本地新建即隔离)",
    )
    decade_parser.add_argument(
        "--crosscheck",
        action="store_true",
        help="追加与主库prematch_standings 2023+段交叉对账偏差账(主库只读)",
    )
    decade_parser.add_argument(
        "--main-db",
        default="",
        help="对账主库路径(缺省settings.db_path;只读)",
    )
    sub.add_parser(
        "six-axes-derive",
        help="六轴②阵型族条件面+④底蕴硬层重建(vision-build票09;幂等)",
    )
    sub.add_parser(
        "six-axes-report",
        help="六轴只读报告(票09验收:②覆盖英超/英冠切片+④派生现态)",
    )
    sub.add_parser(
        "mapping-sync",
        help="跨源映射同步:sid 链+kickoff 校准+别名补源(含 srct_en 英文活水与普查)",
    )
    sub.add_parser(
        "mapping-audit",
        help="映射审计:分桶未映射/歧义率+起步门(票 77)",
    )
    idaudit = sub.add_parser(
        "identity-audit",
        help="存量身份复核(续修批 1):逐链判定+srct 别名出证+影响读口",
    )
    idaudit.add_argument(
        "--apply", action="store_true", help="先全量重解析+独立结算核验(写链面)"
    )
    idaudit.add_argument("--out", help="完整报告落盘路径(JSON)")
    sub.add_parser(
        "identity-closure",
        help="七日结案窗读数(续修批 3):连续绿日/周末覆盖/生命周期/重起日",
    )
    breplay = sub.add_parser(
        "baseline-replay-audit",
        help="冻结基准逐条重放(只读):同一锚在记录/源时钟/原件信封各版本下的值",
    )
    breplay.add_argument("--business-date", help="只看这个业务日(如 2026-11-28)")
    breplay.add_argument("--anchor-label", help="只看这个锚(12:30/16:30/21:00)")
    breplay.add_argument(
        "--by-day",
        action="store_true",
        help="按业务日分批跑完缩域内的全部冻结行(控内存;进度逐批写 stderr)",
    )
    breplay.add_argument(
        "--db", default="", help="运行库路径(给绝对路径;缺省 Settings.db_path)"
    )
    breplay.add_argument("--out", help="完整报告落盘路径(JSON)")
    breplay.add_argument("--quiet", action="store_true", help="只出汇总,不逐条列")
    impact = sub.add_parser(
        "identity-impact",
        help="错链已传播的逐条定位(只读):旧链有效窗内可能引用它的下游事实",
    )
    impact.add_argument("--sid", help="旧版本指向这个源T sid 的全部链版本终点")
    impact.add_argument("--fixture-id", type=int, help="只看这一场竞彩场次")
    impact.add_argument("--official-id", help="体彩官方 MatchCode → 竞彩场次")
    impact.add_argument("--from", dest="record_from", help="终点事件记录时刻下界(ISO)")
    impact.add_argument(
        "--to", dest="record_to", help="终点事件记录时刻上界(ISO, 开区间)"
    )
    impact.add_argument(
        "--db", default="", help="运行库路径(给绝对路径;缺省 Settings.db_path)"
    )
    impact.add_argument(
        "--research-db",
        default="",
        help="研究库路径(给绝对路径;缺省 Settings.research_db_path)",
    )
    impact.add_argument("--out", help="完整报告落盘路径(JSON)")
    impact.add_argument("--quiet", action="store_true", help="只出汇总,不逐条列")
    core15 = sub.add_parser(
        "core15-coverage-audit",
        help="15 项赛事硬验收审计(只读):赛历母体×源T 赛前欧赔×官方 ID 同场确认",
    )
    core15.add_argument("--out", help="完整报告含逐键去向落盘路径(JSON)")
    core15.add_argument(
        "--skip-raw", action="store_true", help="不重解析归档日页(不扫非完赛成员)"
    )
    dpt = sub.add_parser(
        "draw-results-publish-time",
        help="DrawResult 源发布时刻证据提取(票 05;只读试跑):各来源可取数与精度分布",
    )
    dpt.add_argument("--out", help="完整报告含逐键拟回填值落盘路径(JSON)")
    held = sub.add_parser(
        "srct-held-classify",
        help="已持有项逐键分类(票 04;只读):转正/未解析/有冲突/只适合赛后/缺原件",
    )
    held.add_argument(
        "--out-dir", required=True, help="汇总 json、逐键 jsonl、缺原件 jsonl 落此目录"
    )
    swm = sub.add_parser(
        "standings-watermark",
        help="逐联赛积分榜水位(票 04;只读):应有/现有/仍缺及原因",
    )
    swm.add_argument("--out", help="报告落盘路径(JSON)")
    odiff = sub.add_parser(
        "srct-odds-silver-diff",
        help="两层语料前后差分(票 04;只读):--layer odds|gold|elo",
    )
    odiff.add_argument("--layer", default="odds", choices=list(corpus_diff.LAYERS))
    odiff.add_argument("--before", required=True, help="重算前的数据集目录")
    odiff.add_argument("--after", required=True, help="重算后的数据集目录")
    odiff.add_argument(
        "--out",
        required=True,
        help="汇总落盘路径(JSON，建议绝对路径)；逐 sid/键明细另落同名 .detail.jsonl",
    )
    odiff.add_argument(
        "--chunk-sids",
        type=int,
        default=corpus_diff.DEFAULT_CHUNK_SIDS,
        help="行级差分每块的 sid 数(odds 层)",
    )
    census = sub.add_parser(
        "srct-endpoint-census",
        help="单项赛事端点盘点(票 05;只读):亚盘/大小/技统/xG 的声明→原件→bronze→银层",
    )
    census.add_argument("--competition", required=True, help="赛事规范名(如 瑞超)")
    census.add_argument(
        "--out", required=True, help="汇总 json 落盘路径(逐 sid 另落同名 jsonl)"
    )
    census.add_argument(
        "--expected-missing",
        type=int,
        help="规格冻结的每端点缺项数(给了才做对账，如瑞超 2631)",
    )
    dpt.add_argument(
        "--apply",
        action="store_true",
        help="带上才回填发布时刻/精度/证据引用三列元数据(事实列不动)",
    )
    otime = sub.add_parser(
        "srct-odds-time-audit",
        help="源T 欧赔时点审计(只读):距开球异常远的变价事件与下游暴露面",
    )
    otime.add_argument(
        "--min-days",
        type=int,
        default=DEFAULT_MIN_DAYS,
        help="距开球天数阈值",
    )
    otime.add_argument("--replay", action="store_true", help="再按当前转换重放这些 sid")
    otime.add_argument("--out", help="完整报告落盘路径(JSON)")
    jmenu = sub.add_parser(
        "jc-menu", help="同锚菜单(只读):--fixture-id 或 --match-id 配 --anchor"
    )
    jmenu.add_argument("--fixture-id", type=int, help="运行面场次(前向归档回放)")
    jmenu.add_argument("--match-id", help="官方 matchId(历史 Silver 源时钟)")
    jmenu.add_argument("--anchor", help="锚时刻(ISO;北京时间写 +08:00)")
    jmenu.add_argument(
        "--anchor-ms", type=int, help="锚时刻(epoch 毫秒;优先于 --anchor)"
    )
    jmenu.add_argument("--out", help="完整菜单落盘路径(JSON)")
    jbase = sub.add_parser(
        "jc-menu-baseline", help="同拍完整菜单基线(只读):名义停售锚回放"
    )
    jbase.add_argument(
        "--window-minutes",
        type=int,
        default=menu_baseline.DEFAULT_WINDOW_MS // 60_000,
        help="锚前窗口(分钟)",
    )
    jbase.add_argument("--fixture-id", type=int, action="append", help="只看这些场次")
    jbase.add_argument(
        "--as-of",
        help="测量时点(ISO;北京时间写 +08:00):晚于它的抓取不算证据",
    )
    jbase.add_argument("--out", help="完整报告含逐场明细落盘路径(JSON)")
    tfunnel = sub.add_parser("ticket-funnel", help="整票逐级减量与税后报告(只读)")
    tfunnel.add_argument(
        "--all-history",
        action="store_true",
        help="全历史逐级减量与复审 69,559 对账(分批;此时不填窗口)",
    )
    tfunnel.add_argument("--from-day", help="窗口起(北京日 YYYY-MM-DD)")
    tfunnel.add_argument("--to-day", help="窗口止(北京日,含)")
    tfunnel.add_argument("--out", required=True, help="报告落盘路径(JSON)")
    tfunnel.add_argument(
        "--no-status-overlay",
        action="store_true",
        help="不叠前向原文的销售证据(纯源时钟口径)",
    )
    jtimeline = sub.add_parser(
        "jc-sale-timeline", help="销售状态时间线(只读):--fixture-id 配 --market"
    )
    jtimeline.add_argument("--fixture-id", type=int, required=True, help="运行面场次")
    jtimeline.add_argument(
        "--market", required=True, help="玩法(had/hhad/ttg/crs/hafu)"
    )
    jtimeline.add_argument("--until", help="测量时点(ISO;之后的抓取不算)")
    jtimeline.add_argument("--out", help="时间线落盘路径(JSON)")
    jcov = sub.add_parser("jc-raw-coverage", help="归档原文覆盖面(只读)")
    jcov.add_argument("--out", help="摘要落盘路径(JSON)")
    orecollect = sub.add_parser(
        "srct-odds-recollect", help="源T 1X2 欧赔定向核取(留痕)"
    )
    orecollect.add_argument(
        "--sids-file", help="每行一个 sid（与 --from-census 二选一）"
    )
    orecollect.add_argument(
        "--from-census",
        help="原件普查产物(JSONL：sid/state 逐行)替代 --sids-file",
    )
    orecollect.add_argument(
        "--classes",
        help="--from-census 的分类名(逗号分隔，如 empty_page,summary_only)",
    )
    orecollect.add_argument("--reason", required=True, help="核取原因(入账)")
    orecollect.add_argument(
        "--apply", action="store_true", help="不带=只列清单不发请求"
    )
    orecollect.add_argument(
        "--request-cap",
        type=int,
        default=srct.NIGHT_REQUEST_CAP,
        help="本次请求上限(超出即让位；缺省同夜班)",
    )
    orecollect.add_argument("--out", help="报告落盘路径(JSON)")
    irecompute = sub.add_parser(
        "identity-recompute",
        help="期末隔离全量复算(续修批 3):快照上强制全量重建+逐ID对账",
    )
    irecompute.add_argument("--out", help="完整报告落盘路径(JSON)")
    idat = sub.add_parser(
        "identity-at",
        help="时点身份查询(续修批 3):按 SaleStop/决策时刻查当时有效链接与可见报价",
    )
    idat.add_argument("--fixture", type=int, help="运行面 fixture_id")
    idat.add_argument("--jc", help="官方 MatchCode")
    idat.add_argument("--at", help="决策时刻(ISO)；缺省=现在")
    irecompute.add_argument(
        "--isolate",
        action="store_true",
        help=" ".join(
            (
                "未对平时把运行面上发布为已确认、复算不再确认的链降回候选(显式运维动作);",
                "复算读的是当下的语料输入,",
                "只在生产 mapping_sync 定拍刚跑完、且没有重建在跑的静默窗内用",
                "(输入在上一拍之后又变了,正确的链也会显示成差异)",
            )
        ),
    )
    cutover = sub.add_parser(
        "cutover-recompute",
        help=" ".join(
            (
                "期末同输入隔离复算(quant-data-repair 票 06;只读):",
                "固定输入指纹,逐键对平身份/价格/决策/回测/训练/漏斗估值成员;",
                "回测重跑期间持有语料桥只读锁(约十余分钟),避开写语料树的定拍",
            )
        ),
    )
    cutover.add_argument(
        "--through", required=True, help="截至日(YYYY-MM-DD;北京时须已结束)"
    )
    cutover.add_argument(
        "--out",
        help="完整报告落盘路径(JSON);缺省落语料树 reports/batch5-observe/"
        + "cutover-{截至日}.json(结案门读这一份)",
    )
    cutover.add_argument(
        "--reference-rerun",
        action="store_true",
        help="观测窗外的生产回测也整跑一次作参考(约占十余分钟语料桥只读锁;"
        + "结果只进 out_of_window 参考分布,不进判定)",
    )
    cutover.add_argument(
        "--work-dir",
        help="隔离重跑临时文件(研究库备份/重训工件/成员清单)的父目录;"
        + "缺省系统临时目录;用完即删",
    )
    xgcmp = sub.add_parser(
        "xg-compare", help="xG 融合实证对比报告(票 45;语料先 understat-sync)"
    )
    xgcmp.add_argument("--seasons", nargs="+", required=True, help="目标赛季起始年")
    xgcmp.add_argument(
        "--leagues", nargs="*", default=[], help="understat slug(默认五大)"
    )
    xgcmp.add_argument(
        "--train-seasons", type=int, default=3, help="训练窗赛季数(默认 3)"
    )
    xgcmp.add_argument(
        "--shrink-k", nargs="*", default=["6"], help="收缩先验 k 值列表(默认 6)"
    )
    pbo_parser = sub.add_parser(
        "pbo-feasibility",
        help="CSCV-PBO 可行性核验(票 33;试验账只读,verdict JSON)",
    )
    pbo_parser.add_argument(
        "--ledger", required=True, help="EM 试验账 CSV 路径(轮 1 冻结档)"
    )
    corpus = sub.add_parser(
        "corpus-report", help="十年语料报表(票 46;完整性+可选交叉验证)"
    )
    corpus.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    corpus.add_argument(
        "--cross-check",
        action="store_true",
        help="附 openfootball 比分对 fdhist 交叉验证(拉重叠联赛赛季文件)",
    )
    backfill = sub.add_parser(
        "pool-backfill",
        help="彩池历史彩果回填(票68;官方V2逐期倒查,已有官方面跳过)",
    )
    backfill.add_argument("--periods", type=int, default=20, help="回溯期数(默认 20)")
    replay = sub.add_parser(
        "pool-replay-report",
        help="彩池v2搏冷十年复验报告(票 51;冷门EV分布/分期/早期镜,只读)",
    )
    replay.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    drift = sub.add_parser(
        "drift-replay-report",
        help="开→收漂移复验报告(票 54;早锁vs等待/价值蒸发/实测ROI,只读)",
    )
    drift.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    srct_collect = sub.add_parser(
        "srct-collect",
        help="源T轨迹语料按日采集(票55切片11;端点模板须进本地.env,断点可续)",
    )
    srct_collect.add_argument("--date", required=True, help="业务日 YYYY-MM-DD")
    srct_results_parser = sub.add_parser(
        "srct-results",
        help="源T日页赛果物化+覆盖差集报告(票76;零新请求,--coverage-only只读)",
    )
    srct_results_parser.add_argument(
        "--coverage-only",
        action="store_true",
        help="只出竞彩待出×源T覆盖差集报告,不落事实",
    )
    sub.add_parser(
        "elo-build",
        help="自算Elo全量重算+silver物化(票78;fd热身+配对桥+语料折叠,幂等)",
    )
    sub.add_parser(
        "multiline-bounds-report",
        help="OU 端点敏感性分析+AH 联合一致性(measure-10:B线可行性,抽样口径)",
    )
    sub.add_parser(
        "frozen-reconcile",
        help="冻结决策对账批跑(measure-01:结算+收盘回填,已结算缺收盘行独立补齐,幂等)",
    )
    sub.add_parser(
        "funnel-report",
        help="机会漏斗日拍(票04:五级分母+轨一估值;判活=漏斗表最新业务日)",
    ).add_argument(
        "--as-of",
        type=str,
        default=None,
        help="冻结时点 ISO(缺省=当前时刻;重放历史日拍用)",
    )
    sub.add_parser(
        "freshness-shadow-day",
        help="新鲜度双口径影子日拍(票08:五时钟+规则/观测双结论,仅记录不改规则)",
    ).add_argument(
        "--date",
        type=str,
        default=None,
        help="业务日 北京日期(缺省=今天;仅当日/未来日——过去日无冻结回放会销毁原始快照)",
    )
    sub.add_parser(
        "gold-build",
        help="gold特征面全量重算(票03起=market_quote保鲜+gold重建同一实现,幂等)",
    )
    sub.add_parser(
        "srct-silver",
        help="源T silver 重物化+DuckDB 只读桥(票56切片14/16;fixture+xg 幂等重建)",
    )
    gold_diff = sub.add_parser(
        "gold-repair-diff",
        help="批3 Gold重接前后差分(逐sid/滚动/回测输入+understat溯源账,重建后刷桥)",
    )
    gold_diff.add_argument(
        "--out",
        type=str,
        default="",
        help="差分证据 JSON 路径（缺省=板 evidence 目录；'-' 只打印摘要）",
    )
    sub.add_parser(
        "srct-odds",
        help="源T 赔率事件重物化(票56切片15;bookmaker 字典+odds_change_event 幂等重建)",
    )
    sub.add_parser(
        "srct-market",
        help="重物化 market_quote/detail/analysis silver + duckdb 桥（票 64）",
    )
    sub.add_parser(
        "srct-gate",
        help="Phase1 五门报告(票56切片17;三对账+转换完整性+管线健康,JSON/MD 两视图)",
    )
    lineup_backfill = sub.add_parser(
        "srct-backfill-lineup",
        help="E-70死区空starters行raw零网络重解析回补(edge-correct票11;"
        + "缺省dry-run只读对账,--apply写bronze,账目含逐队覆盖行)",
    )
    lineup_backfill.add_argument(
        "--apply",
        action="store_true",
        help="执行写入(缺省dry-run零写入);生产写入走PR+三轴review纪律",
    )
    lineup_backfill.add_argument(
        "--sids",
        nargs="*",
        default=None,
        help="限定sid子集(缺省全目标集=空starters行;与目标集取交)",
    )
    delay_audit = sub.add_parser(
        "delay-audit",
        help="延迟生存率Stage1到达率审计(票07;四层分母+主指标Wilson CI,预注册口径)",
    )
    delay_audit.add_argument(
        "--date-from", required=True, help="回看窗起始日 YYYY-MM-DD(含)"
    )
    delay_audit.add_argument(
        "--date-to", required=True, help="回看窗截止日 YYYY-MM-DD(含)"
    )
    delay_audit.add_argument(
        "--skip-close",
        action="store_true",
        help="跳过收盘面(无语料环境口径冒烟;主指标收盘列如实置空)",
    )
    price_edge = sub.add_parser(
        "price-edge-audit",
        help="价格存活检查点读数(票09;确认价EV中位数+簇bootstrap,预注册口径)",
    )
    price_edge.add_argument(
        "--date-from",
        required=True,
        help="协议窗起始日 YYYY-MM-DD(含;累计销售日门槛自该日起算)",
    )
    price_edge.add_argument(
        "--date-to", required=True, help="读数截止日 YYYY-MM-DD(含)"
    )
    price_edge.add_argument(
        "--no-corpus",
        action="store_true",
        help="不开语料duckdb(参考仅legacy欧赔行可算;冒烟用,生产勿用)",
    )
    rag_embed_parser = sub.add_parser(
        "rag-embed",
        help=(
            "RAG增量嵌入(票06;幂等content_hash跳过;"
            "--namespace lessons|guardian [--limit N];首跑拉模型约0.22GB)"
        ),
    )
    rag_embed_parser.add_argument(
        "--namespace",
        required=True,
        choices=("lessons", "guardian"),
        help="索引命名空间（教训条目/卫报语料）",
    )
    rag_embed_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="最多嵌 N 条新条目(过滤已嵌后计数,同参重跑可推进分段回填;缺省全量)",
    )
    sub.add_parser(
        "morning-check",
        help="09:05晨检代码化(ingest-orchestration票01/05;31项只读红绿面,任何fail退出1)",
    )
    watchdog_parser = sub.add_parser(
        "watchdog",
        help="serve栈守护手动/演练触发(票15;--probe只读报栈态;定拍*/30在栈内)",
    )
    watchdog_parser.add_argument(
        "--probe",
        action="store_true",
        help="只读：报栈三态与进程清单，不拉起",
    )
    cal_refresh = sub.add_parser(
        "calibration-refresh",
        help="开发集受控滚动重算折外校准工件（不改写生产配置）",
    )
    cal_refresh.add_argument(
        "--samples", type=Path, required=True, help="开发集样本 JSON"
    )
    cal_refresh.add_argument(
        "--output", type=Path, required=True, help="候选签名工件输出路径"
    )
    cal_refresh.add_argument(
        "--touch-id", required=True, help="非空接触登记号 (touch_registration_id)"
    )
    cal_refresh.add_argument(
        "--train-until", required=True, help="训练截止 UTC ISO-8601（严格早于封存窗）"
    )
    cal_refresh.add_argument(
        "--policy-version", default="strict_change_5m", help="准入策略版本"
    )
    cal_refresh.add_argument(
        "--valid-days", type=int, default=60, help="候选工件有效天数"
    )
    cal_refresh.add_argument(
        "--sealed-start", default=None, help="可选覆盖封存窗起点 UTC ISO-8601"
    )
    cal_refresh.add_argument(
        "--report-output",
        type=Path,
        default=None,
        help="ECE/LogLoss 审计报告 JSON 路径",
    )
    cal_refresh.add_argument("--min-matches", type=int, default=1, help="桶最小场次数")
    cal_refresh.add_argument("--min-weeks", type=int, default=1, help="桶最小周数")
    cal_refresh.add_argument("--n-folds", type=int, default=3, help="滚动折数")
    cal_refresh.add_argument(
        "--validated", action="store_true", help="标记已核验（默认未核验候选）"
    )
    news_pit_parser = sub.add_parser(
        "news-pit-beat",
        help="新闻/伤停 PIT 前向夜拍手动触发(票17;定拍面挂 daily-wrap 23:30)",
    )
    news_pit_parser.add_argument(
        "--request-cap",
        type=int,
        default=None,
        help=f"单拍请求上限(默认 {news_pit.BEAT_REQUEST_CAP})",
    )
    sub.add_parser(
        "guardian-status",
        help="卫报双轨报告(autoresearch票17;回填存量清单+增量通道夜拍,只读)",
    )
    edge_parser = sub.add_parser(
        "edge-scan",
        help="探索轨扫描器阵列(autoresearch票01/04;S1校准/S4陈盘/S5滚存,发现台账+周报)",
    )
    edge_parser.add_argument(
        "--scanner",
        choices=("all", *edge_scan.SCANNERS),
        default="all",
        help="单扫描器重跑(默认全部在册)",
    )
    edge_parser.add_argument(
        "--window-end",
        help="观察日 YYYY-MM-DD(默认北京业务日昨日;回填用)",
    )
    edge_parser.add_argument(
        "--face",
        choices=("runtime", "decade"),
        default="runtime",
        help="s1 数据面:运行面滚动窗/研究库十年回放(口径验证)",
    )
    edge_parser.add_argument(
        "--digest",
        action="store_true",
        help="出周报 digest(窗口统计+新台账行+晋升建议,两视图落语料树)",
    )
    edge_parser.add_argument(
        "--mark",
        help="台账状态人裁: scanner,segment,status(promoted|dead)",
    )
    edge_parser.add_argument(
        "--no-corpus",
        action="store_true",
        help="不开语料duckdb(S4 drift记零;冒烟用,生产勿用)",
    )
    repair_parser = sub.add_parser(
        "repair-sale-status",
        help="历史销售态语义修正(票09;旧映射在售误记停售,dry-run默认)",
    )
    repair_parser.add_argument(
        "--apply",
        action="store_true",
        help="实改(前置v32迁移;UPDATE防线触发器摘除后按原文重建)",
    )
    jc_audit_parser = sub.add_parser(
        "jc-audit",
        help="JC audit 面(票67;TTG 按年密度+存档最早年限+官方vs cid1129 对账)",
    )
    jc_audit_parser.add_argument(
        "--date", action="append", help="对账抽样日 YYYY-MM-DD(可多次)"
    )
    jc_audit_parser.add_argument(
        "--probe-archive", action="store_true", help="二分探存档最早年限(~10 请求)"
    )
    jc_audit_parser.add_argument(
        "--pending-sync", action="store_true", help="已采未进 Silver 的官方 ID 逐键清单"
    )
    jc_backfill_parser = sub.add_parser(
        "jc-backfill",
        help="JC 历史回填批(票67;uniform 按日反查→逐场,done 日零成本跳过)",
    )
    jc_backfill_parser.add_argument(
        "--date-to", required=True, help="起始日(新) YYYY-MM-DD"
    )
    jc_backfill_parser.add_argument(
        "--date-from", required=True, help="截止日(旧) YYYY-MM-DD"
    )
    jc_backfill_parser.add_argument(
        "--request-cap", type=int, default=srct.NIGHT_REQUEST_CAP
    )
    jc_backfill_parser.add_argument(
        "--day-cap", type=int, default=None, help="单日 mid 上限(抽样冒烟)"
    )
    jc_silver_parser = sub.add_parser(
        "jc-silver",
        help="jc_sp_change_event silver 重物化(票72;与书商层事件流同构,幂等)",
    )
    jc_silver_parser.add_argument(
        "--allow-degraded-kickoff",
        action="store_true",
        help=(
            "开球覆写降级(语料桥缺席/全集读空)时仍按台账开球构建(缺省拒绝:降级的输入不发布;"
            + "产物_meta.json带kickoff_overrides_degraded自称降级)"
        ),
    )
    jc_collect = sub.add_parser(
        "jc-collect",
        help="竞彩官方SP历史采集(票70;jc provider 独立落,HAD/HHAD/TTG+CRS/HAFU 留档)",
    )
    jc_collect.add_argument(
        "--match-id", action="append", required=True, help="uniform matchId(可多次)"
    )
    archive = sub.add_parser(
        "archive-538",
        help="538 终版档案一次性入库(票56切片16;原档进raw+CorpusScope silver 小表)",
    )
    archive.add_argument(
        "--csv",
        type=Path,
        default=archive538.DEFAULT_CSV_PATH,
        help="原档 CSV 路径(默认 research/21 留档)",
    )
    sub.add_parser(
        "seed-demo", help="写入演示/E2E 种子(只允许隔离库, 拒绝写主库伪造实采)"
    )
    sub.add_parser(
        "e2e-corpus",
        help="生成 corpus 主链 e2e 夹具(四场制式, 只允许隔离库; 票 06)",
    )
    version_register_parser = sub.add_parser(
        "version-register",
        help="策略版本注册(vision票01;三元组幂等落账,人CLI)",
    )
    version_register_parser.add_argument(
        "--estimator", required=True, help="估计器版本标识(dc 工件身份)"
    )
    version_register_parser.add_argument(
        "--calibration", required=True, help="校准口径标识"
    )
    version_register_parser.add_argument(
        "--params", required=True, help="参数指纹(auto_strategy 参数内容寻址)"
    )
    version_register_parser.add_argument(
        "--label", required=True, help="人读标签(如 auto-v2)"
    )
    version_promote_parser = sub.add_parser(
        "version-promote",
        help="策略版本晋升/转移(vision票01;恒人审写transitions,非法转移拒)",
    )
    version_promote_parser.add_argument("--id", type=int, required=True)
    version_promote_parser.add_argument(
        "--to",
        required=True,
        choices=tuple(state.value for state in versioning.StrategyState),
        help="目标状态",
    )
    version_promote_parser.add_argument(
        "--reason", required=True, help="转移理由(落 transitions 审计)"
    )
    quality_gate_parser = sub.add_parser(
        "quality-gate-evaluate",
        help="challenger质量门评估(vision票11;回放窗校准对比,落账+报告)",
    )
    quality_gate_parser.add_argument(
        "--challenger-version", type=int, required=True, help="challenger 策略版本 id"
    )
    quality_gate_parser.add_argument(
        "--champion-run", type=int, required=True, help="champion 回放 run id(研究库)"
    )
    quality_gate_parser.add_argument(
        "--challenger-run",
        type=int,
        required=True,
        help="challenger 回放 run id(研究库)",
    )
    quality_gate_parser.add_argument(
        "--champion-version",
        type=int,
        default=None,
        help="champion 策略版本 id(缺省=当前 live 态版本)",
    )
    hypothesis_mark_parser = sub.add_parser(
        "hypothesis-mark",
        help="假设注册表状态翻转(vision票02;终态恒人审,agent不自动定生死)",
    )
    hypothesis_mark_parser.add_argument(
        "--h-id", required=True, help="假设 id（如 H1）"
    )
    hypothesis_mark_parser.add_argument(
        "--to",
        required=True,
        choices=tuple(state.value for state in hypothesis_registry.HypothesisState),
        help="目标状态（supported|refuted=终态，仅人审）",
    )
    hypothesis_mark_parser.add_argument(
        "--reason", required=True, help="翻转理由(落账审计)"
    )
    contraction_set_parser = sub.add_parser(
        "contraction-set",
        help="收缩级别切换(vision票08;恒人CLI写transitions,相邻一级)",
    )
    contraction_set_parser.add_argument(
        "--level",
        required=True,
        choices=tuple(level.value for level in contraction.ContractionLevel),
        help="目标收缩级别(L0 全速…L4 全停只留漂移监测)",
    )
    contraction_set_parser.add_argument(
        "--reason", required=True, help="切换理由(落账审计)"
    )
    sub.add_parser(
        "contraction-read",
        help="收缩双钟读数+落账(vision票08;首读/月读口,每次读每钟一行观测流水)",
    )
    proposal_register_parser = sub.add_parser(
        "proposal-register",
        help="周批提案人审注册(vision票03;缺省=checklist清单,--proposal-id/--h-id=freeze进注册表)",
    )
    proposal_register_parser.add_argument(
        "proposal_file", help="提案文件路径（周拍 JSON，语料树 reports/proposals/）"
    )
    proposal_register_parser.add_argument(
        "--proposal-id", help="要注册的提案 id（如 P-20261116-01）"
    )
    proposal_register_parser.add_argument(
        "--h-id", help="注册用的假设 id（新 h_id，改预测=新 h_id）"
    )
    proposal_register_parser.add_argument(
        "--family", help="假设族（缺省=h_id；家族复试继承 attempt 计数）"
    )
    quant = sub.add_parser("quant-audit", help="开发接触账、隔离快照与只读盘点")
    reports = quant.add_subparsers(dest="report", required=True)
    intake = reports.add_parser("register", help="导入已接触的隔离资料")
    for path_arg in ("journal", "database", "attempts", "edge", "menu"):
        intake.add_argument("--" + path_arg, type=Path, required=True)
    capacity = reports.add_parser("menu-capacity", help="仅已登记的开发菜单，不读赛果")
    capacity.add_argument("--journal", type=Path, required=True)
    capacity.add_argument("--menu", type=Path, required=True)
    backup_ledger = reports.add_parser("ledger-backup", help="新建接触账的独立副本")
    backup_ledger.add_argument("--journal", type=Path, required=True)
    backup_ledger.add_argument("--out", type=Path, required=True)
    inventory = reports.add_parser("inventory", help="只读存储与资源核验")
    inventory.add_argument("--root", type=Path, required=True)
    inventory.add_argument("--lake", type=Path)
    queue = reports.add_parser("queue", help="隔离历史目录待裁基线")
    queue.add_argument("--database", type=Path, required=True)
    queue.add_argument("--prior", type=Path)
    reopen = reports.add_parser(
        "reopen-gate", help="四重前瞻重开门禁只读核验（不接触留出确认窗）"
    )
    reopen.add_argument("--since-utc", default=None, help="前瞻起算 UTC ISO 时刻")
    reopen.add_argument("--out", type=Path, default=None, help="可选 JSON 报告落盘路径")
    cid177 = reports.add_parser(
        "cid177-diagnosis", help="在售 cid177 尖锐锚五环只读断供诊断"
    )
    cid177.add_argument("--days", type=int, default=3, help="在售前瞻天数（缺省 3）")
    cid177.add_argument("--out", type=Path, default=None, help="可选 JSON 报告落盘路径")
    pricing_confirm_parser = sub.add_parser(
        "pricing-confirm",
        help="开发集同刻定价诊断（严格按证据等级分表，不揭封）",
    )
    pricing_confirm_parser.add_argument(
        "--ledger", type=Path, help="开发接触账，未指定时不读样本"
    )
    pricing_confirm_parser.add_argument(
        "--out", help="输出 JSON 报告路径（缺省打印到 stdout）"
    )
    pricing_confirm_parser.add_argument(
        "--limit", type=int, default=None, help="符合证据的开发样本上限"
    )
    pricing_confirm_parser.add_argument(
        "--source-clock-research",
        action="store_true",
        help="显式启用 B 级源端时钟探索，禁晋级",
    )
    sub.add_parser(
        "venues-extract",
        help="零网络从本地源T detail 归档原件提取球场覆盖报告",
    )
    # 注册数据集子命令（票 02 起：guardian-sync / pool-sync / srct-night）
    datasets.add_cli_subparsers(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 入口。"""
    args = build_parser().parse_args(argv)
    handlers: dict[str, Callable[[], None]] = {
        "migrate": _cmd_migrate,
        "venues-extract": _cmd_venues_extract,
        "ingest-jingcai": _cmd_ingest_jingcai,
        "reprocess-sporttery": _cmd_reprocess_sporttery,
        "ingest-odds": _cmd_ingest_odds,
        "propline-capture": _cmd_propline_capture,
        "ingest-hist": _cmd_ingest_hist,
        "settle": _cmd_settle,
        "funnel-report": lambda: _cmd_funnel_report(args),
        "freshness-shadow-day": lambda: _cmd_freshness_shadow(args),
        "multiline-bounds-report": _cmd_multiline_bounds,
        "frozen-reconcile": _cmd_frozen_reconcile,
        "guardian-news-funnel": lambda: _cmd_guardian_news_funnel(args),
        "sync-draw-results": _cmd_sync_draw_results,
        "official-reconcile": _cmd_official_reconcile,
        "audit-ledger": _cmd_audit_ledger,
        "ledger-digest": lambda: _cmd_ledger_digest(args),
        "train-models": lambda: _cmd_train_models(args),
        "forecast": lambda: _cmd_forecast(args),
        "align-report": _cmd_align_report,
        "accuracy-score": _cmd_accuracy_score,
        "set-alias": lambda: _cmd_set_alias(args),
        "backtest": lambda: _cmd_backtest(args),
        "research-backfill": _cmd_research_backfill,
        "baseline-compare": _cmd_baseline_compare,
        "unlock-report": _cmd_unlock_report,
        "market-lambda-report": _cmd_market_lambda_report,
        "haircut-decade": _cmd_haircut_decade,
        "guardrail-report": lambda: _cmd_guardrail_report(args),
        "decade-skill-report": lambda: _cmd_decade_skill(args),
        "clv-decade-report": lambda: _cmd_clv_decade(args),
        "book-close-align": lambda: _cmd_book_close_align(args),
        "jc-srct-identity": lambda: _cmd_jc_srct_identity(args),
        "srct-stoploss-report": lambda: _cmd_srct_stoploss_report(args),
        "srct-day-catalog": lambda: _cmd_srct_day_catalog(args),
        "srct-identity-reconcile": lambda: _cmd_srct_identity_reconcile(args),
        "srct-identity-dispositions": lambda: _cmd_srct_identity_dispositions(args),
        "ops-alert-check": lambda: _cmd_ops_alert_check(args),
        "ops": lambda: _cmd_ops(args),
        "migrate-storage-v2": lambda: _cmd_migrate_storage_v2(args),
        "srct-restore-audit": lambda: _cmd_srct_restore_audit(args),
        "identity-adjudicate": lambda: _cmd_identity_adjudicate(args),
        "identity-variant": lambda: _cmd_identity_variant(args),
        "propline-verify-bind": lambda: _cmd_propline_verify_bind(args),
        "propline-backfill-verified": lambda: _cmd_propline_backfill_verified(args),
        "jc-settlement-audit": lambda: _cmd_jc_settlement_audit(args),
        "zucai-goals4-heal": lambda: _cmd_zucai_goals4_heal(args),
        "srct-freeze-baseline": lambda: _cmd_srct_freeze_baseline(args),
        "jc-hhad-gold": lambda: _cmd_jc_hhad_gold(args),
        "hhad-replay": lambda: _cmd_hhad_replay(args),
        "signal-attribution-report": lambda: _cmd_signal_attribution(args),
        "model-layers-report": lambda: _cmd_model_layers(args),
        "guardian-news-pilot": lambda: _cmd_guardian_news_pilot(args),
        "news-signal-report": lambda: _cmd_news_signal(args),
        "bucket-reaudit": lambda: _cmd_bucket_reaudit(args),
        "calibrate-haircut": _cmd_calibrate_haircut,
        "clv-reconcile": _cmd_clv_reconcile,
        "pool-backfill": lambda: _cmd_pool_backfill(args),
        "xg-compare": lambda: _cmd_xg_compare(args),
        "pbo-feasibility": lambda: _cmd_pbo_feasibility(args),
        "corpus-report": lambda: _cmd_corpus_report(args),
        "pool-replay-report": lambda: _cmd_pool_replay_report(args),
        "drift-replay-report": lambda: _cmd_drift_replay_report(args),
        "srct-collect": lambda: _cmd_srct_collect(args),
        "srct-results": lambda: _cmd_srct_results(args),
        "elo-build": lambda: _cmd_elo_build(args),
        "gold-build": lambda: _cmd_gold_build(args),
        "gold-repair-diff": lambda: _cmd_gold_repair_diff(args),
        "srct-silver": lambda: _cmd_srct_silver(args),
        "srct-odds": lambda: _cmd_srct_odds(args),
        "srct-market": lambda: _cmd_srct_market(args),
        "srct-gate": lambda: _cmd_srct_gate(args),
        "srct-backfill-lineup": lambda: _cmd_srct_backfill_lineup(args),
        "delay-audit": lambda: _cmd_delay_audit(args),
        "price-edge-audit": lambda: _cmd_price_edge_audit(args),
        "edge-scan": lambda: _cmd_edge_scan(args),
        "morning-check": _cmd_morning_check,
        "watchdog": lambda: _cmd_watchdog(args),
        "calibration-refresh": lambda: _cmd_calibration_refresh(args),
        "news-pit-beat": lambda: _cmd_news_pit_beat(args),
        "guardian-status": _cmd_guardian_status,
        "rag-embed": lambda: _cmd_rag_embed(args),
        "repair-sale-status": lambda: _cmd_repair_sale_status(args),
        "jc-collect": lambda: _cmd_jc_collect(args),
        "jc-silver": lambda: _cmd_jc_silver(args),
        "jc-backfill": lambda: _cmd_jc_backfill(args),
        "jc-audit": lambda: _cmd_jc_audit(args),
        "mapping-sync": lambda: _cmd_mapping_sync(args),
        "mapping-audit": lambda: _cmd_mapping_audit(args),
        "identity-audit": lambda: _cmd_identity_audit(args),
        "identity-impact": lambda: _cmd_identity_impact(args),
        "identity-at": lambda: _cmd_identity_at(args),
        "identity-closure": _cmd_identity_closure,
        "baseline-replay-audit": lambda: _cmd_baseline_replay_audit(args),
        "core15-coverage-audit": lambda: _cmd_core15_coverage_audit(args),
        "draw-results-publish-time": lambda: _cmd_draw_results_publish_time(args),
        "srct-held-classify": lambda: _cmd_srct_held_classify(args),
        "standings-watermark": lambda: _cmd_standings_watermark(args),
        "srct-odds-silver-diff": lambda: _cmd_srct_odds_silver_diff(args),
        "srct-endpoint-census": lambda: _cmd_srct_endpoint_census(args),
        "srct-odds-time-audit": lambda: _cmd_srct_odds_time_audit(args),
        "jc-menu": lambda: _cmd_jc_menu(args),
        "jc-menu-baseline": lambda: _cmd_jc_menu_baseline(args),
        "ticket-funnel": lambda: _cmd_ticket_funnel(args),
        "jc-sale-timeline": lambda: _cmd_jc_sale_timeline(args),
        "jc-raw-coverage": lambda: _cmd_jc_raw_coverage(args),
        "srct-odds-recollect": lambda: _cmd_srct_odds_recollect(args),
        "identity-recompute": lambda: _cmd_identity_recompute(args),
        "cutover-recompute": lambda: _cmd_cutover_recompute(args),
        "clubelo-elo": lambda: _cmd_clubelo_elo(args),
        "tm-coach-report": _cmd_tm_coach_report,
        "tm-coach-crosscheck": lambda: _cmd_tm_coach_crosscheck(args),
        "tm-snapshot-sync": lambda: _cmd_tm_snapshot_sync(args),
        "tm-player-bridge": lambda: _cmd_tm_player_bridge(args),
        "srct-tenure-silver": _cmd_srct_tenure_silver,
        "srct-tenure-reconcile": lambda: _cmd_srct_tenure_reconcile(args),
        "srct-tenure-replay": lambda: _cmd_srct_tenure_replay(args),
        "prematch-standings": lambda: _cmd_prematch_standings(args),
        "decade-context": lambda: _cmd_decade_context(args),
        "six-axes-derive": _cmd_six_axes_derive,
        "six-axes-report": _cmd_six_axes_report,
        "archive-538": lambda: _cmd_archive_538(args),
        "seed-demo": _cmd_seed_demo,
        "e2e-corpus": _cmd_e2e_corpus,
        "version-register": lambda: _cmd_version_register(args),
        "version-promote": lambda: _cmd_version_promote(args),
        "quality-gate-evaluate": lambda: _cmd_quality_gate_evaluate(args),
        "hypothesis-mark": lambda: _cmd_hypothesis_mark(args),
        "contraction-set": lambda: _cmd_contraction_set(args),
        "contraction-read": _cmd_contraction_read,
        "proposal-register": lambda: _cmd_proposal_register(args),
        "pricing-confirm": lambda: _cmd_pricing_confirm(args),
        "quant-audit": lambda: _cmd_quant_audit(args),
    }
    # 注册数据集命令（票 02 起）：dispatch 与手写面向同一 tasks 函数；
    # cli=False 记录不派生（official-reconcile 手写 handler 带 pending_manual 走查）
    for spec in datasets.cli_specs():
        handlers[spec.command] = partial(datasets.run_cli, spec, args)
    handlers[args.command]()
    return 0


def _cmd_quant_audit(args: argparse.Namespace) -> None:
    from goalx_backend.data import research_ledger  # noqa: PLC0415
    from goalx_backend.evaluation import (  # noqa: PLC0415
        research_audit,
        research_intake,
    )

    if args.report == "register":
        report = research_intake.register_baseline(
            journal=args.journal,
            database=args.database,
            attempts=args.attempts,
            edge=args.edge,
            menu=args.menu,
        )
    elif args.report == "menu-capacity":
        from goalx_backend.evaluation import menu_capacity  # noqa: PLC0415

        with research_ledger.ledger(args.journal, readonly=True) as journal:
            report = menu_capacity.audit(args.menu, journal.access())
    elif args.report == "ledger-backup":
        report = {"sha256": research_ledger.backup(args.journal, args.out)}
    elif args.report == "inventory":
        report = research_audit.inventory(
            storage_layout.StorageLayout(args.root, args.lake),
            disk_warning_gib=get_settings().alert_min_free_disk_gib,
        )
    elif args.report == "queue":
        prior = json.loads(args.prior.read_bytes())["items"] if args.prior else []
        report = research_audit.review_queue(
            args.database, (str(x["jc_match_id"]) for x in prior)
        )
    elif args.report == "reopen-gate":
        from goalx_backend.evaluation import reopen_gate  # noqa: PLC0415

        report = reopen_gate.evaluate_reopen_gate(since_utc=args.since_utc)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    elif args.report == "cid177-diagnosis":
        from goalx_backend.data import cid177_diagnosis  # noqa: PLC0415

        settings = get_settings()
        inferred = storage_layout.infer_domain_layout(settings.db_path)
        conn = connect(settings.db_path, readonly=True)
        store = CorpusStore(
            settings.corpus_root,
            checkpoint_path=inferred[1].catalog_db_path
            if inferred is not None
            else None,
        )
        try:
            report = cid177_diagnosis.diagnose_onsale_cid177(
                conn, store=store, days=args.days
            )
        finally:
            store.close()
            conn.close()
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    else:
        raise ValueError("unknown audit report")
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_pricing_confirm(args: argparse.Namespace) -> None:
    out_path = Path(args.out) if args.out else None
    report = tasks.pricing_confirm(
        out_path=out_path,
        limit=args.limit,
        source_clock_research=args.source_clock_research,
        ledger_path=args.ledger,
    )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    sys.exit(main())
