"""GoalX CLI domain handlers: ingest_srct."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import duckdb
import httpx
from loguru import logger

from goalx_backend import (
    run_fingerprint,
)
from goalx_backend.cli.runtime import (
    _parse_success_rate,
    _recollect_sids,
    _silver_lock_busy_exit,
    _silver_lock_unavailable_exit,
    _write_json,
    require_v1_table_or_exit,
    resolve_settings,
)
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    identity_repair,
)
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    srct,
    srct_market,
    srct_odds,
    srct_remat,
    srct_results,
    srct_silver,
)
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.db import (
    connect,
    connect_research,
)
from goalx_backend.tasks import (
    corpus_anchor,
    corpus_layer_diff,
    odds_time_audit,
    srct_endpoint_census,
    srct_held_classify,
    task_conn,
)


def _cmd_srct_freeze_baseline(args: argparse.Namespace) -> None:
    """
    批 0 冻结：完整桥表三件 + 源 T 维表 + manifest 落证据目录。

    重跑覆盖同名工件（确定性 gzip）；代码版本取 git HEAD（失败=空串）。
    """
    settings = resolve_settings()
    rconn = connect_research(args.bridge_db)
    require_v1_table_or_exit(
        rconn,
        "jc_srct_identity",
        command="srct-freeze-baseline",
        table_desc="批 0 历史桥表 jc_srct_identity",
        replacement="日常灾备请改用 ops backup-core",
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
    settings = resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_srct_odds_recollect(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> None:
    """源T 1X2 欧赔定向核取（票 05）：空页/仅摘要原件的重取，留痕不覆盖。"""
    resolved = settings if settings is not None else resolve_settings()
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
