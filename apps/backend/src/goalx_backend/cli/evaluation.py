"""GoalX CLI domain handlers: evaluation."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
from loguru import logger

from goalx_backend import (
    tasks,
)
from goalx_backend.cli.runtime import (
    _corpus_handles,
    _replay_progress,
    _research_conn,
    _write_json,
    require_v1_table_or_exit,
    resolve_settings,
)
from goalx_backend.config import Settings
from goalx_backend.data import (
    close_alignment,
    corpus_duckdb,
    delay_survival,
    mapping,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    fdhist,
    srct_asof,
)
from goalx_backend.db import (
    connect,
    connect_research,
    migrate,
)
from goalx_backend.evaluation import backtest as bt
from goalx_backend.evaluation import (
    baseline,
    edge_scan,
    market_lambda,
    six_axes,
    unlock_report,
)
from goalx_backend.evaluation import bucket_reaudit as bkt
from goalx_backend.evaluation import clv as clv_mod
from goalx_backend.evaluation import clv_decade as clvd
from goalx_backend.evaluation import decade_skill as dsk
from goalx_backend.evaluation import guardrail_report as gr
from goalx_backend.evaluation import haircut as hc
from goalx_backend.evaluation import haircut_decade as hcd
from goalx_backend.evaluation import metrics as ev
from goalx_backend.evaluation import model_layers as mlp
from goalx_backend.evaluation import pbo_feasibility as pbo
from goalx_backend.evaluation import price_edge as pe
from goalx_backend.evaluation import signal_attribution as sig
from goalx_backend.evaluation.drift_replay import drift_replay_report
from goalx_backend.evaluation.pool_replay import pool_replay_report
from goalx_backend.evaluation.xg_compare import run_xg_comparison
from goalx_backend.tasks import (
    all_history_funnel_report,
    baseline_replay_audit,
    task_conn,
    ticket_funnel_report,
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
    settings = resolve_settings()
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
    store = CorpusStore(resolve_settings().corpus_root)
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
    settings = resolve_settings()
    rconn = connect_research(args.db)
    require_v1_table_or_exit(
        rconn,
        "book_close_alignment",
        command="book-close-align",
        table_desc="旧表 book_close_alignment",
        replacement="收盘共识直接经银层/金层 DuckDB 视图读取",
        close_on_exit=True,
    )
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        rconn.close()
        raise SystemExit(f"corpus.duckdb 不存在（先建桥）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        rconn.close()
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    apply_resource_limits(duck_con, settings.corpus_root / "tmp")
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
    store = CorpusStore(resolve_settings().corpus_root)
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
    resolved = settings if settings is not None else resolve_settings()
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    if args.mark:
        scanner, segment, status = (p.strip() for p in args.mark.split(","))
        conn = connect(resolved.db_path, writable_peers=True)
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
        conn = connect(resolved.db_path, writable_peers=True)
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_baseline_replay_audit(args: argparse.Namespace) -> None:
    """
    冻结基准逐条重放（quant-data-repair 票 01；只读）：同一锚的几个输入版本。

    ``--by-day`` 按业务日分批跑完全部冻结行（全量重放审计），进度逐批写
    stderr——stdout 只有报告 JSON。``--db`` 显式指运行库（给绝对路径；缺省
    settings）。完整报告落盘含逐批汇总档与逐条重放。
    """
    resolved = resolve_settings()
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


def _cmd_accuracy_score() -> None:
    """前瞻准确率评分（auto-paper 票 02）：已结算 ML 覆盖场逐玩法评（幂等）。"""
    from goalx_backend.evaluation import accuracy  # noqa: PLC0415

    with task_conn() as conn:
        stats = accuracy.score_settled_fixtures(conn)
    logger.info("accuracy scores: {}", stats)
