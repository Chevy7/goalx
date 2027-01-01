"""GoalX CLI domain handlers: corpus."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import duckdb
import httpx
from loguru import logger

from goalx_backend import (
    storage_layout,
    tasks,
)
from goalx_backend.cli.runtime import (
    resolve_settings,
)
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    corpus_gate,
    decade_context,
    gold_repair,
    jc_hhad_gold,
    prematch_standings,
)
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import (
    GOLD_JC_HHAD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    elo_silver,
    fdhist,
    openfootball,
)
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.db import (
    connect,
    connect_catalog,
    connect_research,
    enrich_inferred_layout,
    migrate,
    migrate_catalog,
    table_exists,
)
from goalx_backend.evaluation import backtest as bt
from goalx_backend.evaluation import hhad_replay as hhr
from goalx_backend.evaluation import (
    rag,
)
from goalx_backend.evaluation import validation as validation_view
from goalx_backend.tasks import (
    core15_coverage_audit,
    corpus_anchor,
    six_axes_derive,
    six_axes_report,
    srct_tenure_silver_rebuild,
    task_conn,
)


def _cmd_research_backfill() -> None:
    """
    研究库历史回填（票 07②）：运行面库 backtest 四表一次性搬入研究库。

    保 id、幂等可重跑（研究库已有该 id 即跳过）；SQL 归 evaluation
    包（表归属闸），本入口只做编排。
    """
    settings = resolve_settings()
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


def _cmd_jc_hhad_gold(args: argparse.Namespace) -> None:
    """
    JC hhad gold 接线面物化（hhad-impl I-03）。

    五收盘特征+距停售时长+singleList 旗 → gold/goalx/jc_hhad_close；
    依赖 jc-srct-identity 桥面已在（本 CLI 先跑）。报告 JSON 落 stdout。
    """
    settings = resolve_settings()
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
    settings = resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_rag_embed(args: argparse.Namespace) -> None:
    """
    RAG 增量嵌入（vision-build 票 06）：夜拍/晨检后增量 embed 新语料/新教训。

    幂等：content_hash 相同跳过（同模型口径重跑零效果）；换模型=对新
    model_id 全量重嵌（rag_embeddings 主键吸收，旧口径原地保留）。首跑
    会拉 fastembed 模型（运行期下载，约 0.22GB，缓存后零下载）。
    --limit=最多嵌 N 条**新**条目（correctness F5：过滤已嵌后计数——
    同参数重跑能推进分段回填，非前缀截断；无 limit=全量）。
    """
    settings = resolve_settings()
    store = CorpusStore(settings.corpus_root)
    inferred = storage_layout.infer_domain_layout(settings.db_path)
    if inferred is not None:
        _dom, layout = inferred
        layout = enrich_inferred_layout(layout)
        conn = connect_catalog(layout.catalog_db_path)
    else:
        layout = None
        conn = connect(settings.db_path)
    try:
        if layout is not None:
            migrate_catalog(conn, layout=layout)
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


def _cmd_elo_build(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    自算 Elo 全量重算 + silver 物化 + DuckDB 桥（票 78，幂等零请求）。

    fd hist 热身（英文名空间）→ 重叠期配对桥 → fixture_universe 折叠
    （中文名空间）→ elo_self 数据集；报告含逐留出季 RPS 对照与头部排名。
    """
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_six_axes_derive() -> None:
    """六轴 ②④ 两面重建（vision-build 票 09 运维步；幂等全量）。"""
    report = six_axes_derive()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_six_axes_report() -> None:
    """六轴只读报告（票 09 验收面：②覆盖切片 + ④派生现态）。"""
    report = six_axes_report()
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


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
                        conn, resolve_settings(), client, seasons=seasons
                    )
                )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _cmd_e2e_corpus() -> None:
    """生成 corpus 主链 e2e 夹具（boundary-hardening 票 06；须隔离库）。"""
    from goalx_backend.data.ingest.e2e_corpus import (  # noqa: PLC0415
        build,
        ensure_isolated_db,
        require_isolated_paths,
    )

    require_isolated_paths(resolve_settings())  # 裸跑守卫:缺省路径=主库/真实语料树,拒
    conn = connect(writable_peers=True)
    try:
        migrate(conn)
        ensure_isolated_db(conn)  # 同 seed-demo 红线：拒绝写主库伪造实采
    finally:
        conn.close()
    manifest = build(resolve_settings())
    logger.info("e2e corpus fixture: {}", manifest["manifest_path"])
