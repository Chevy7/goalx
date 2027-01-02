"""GoalX CLI domain handlers: identity."""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import cast

import duckdb
from loguru import logger

from goalx_backend import (
    tasks,
)
from goalx_backend.cli.runtime import (
    _open_day_catalog,
    require_v1_table_or_exit,
    resolve_settings,
)
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    identity_ledger,
    identity_repair,
    jc_srct_dispositions,
    jc_srct_identity,
    mapping,
    reconcile,
    restore_audit,
)
from goalx_backend.data import team_aliases as team_align
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    caiguo,
    openfootball,
    sporttery,
    uniform,
)
from goalx_backend.db import (
    connect,
    connect_research,
    migrate,
)
from goalx_backend.tasks import (
    draw_results_publish_time_audit,
    mapping_audit,
    mapping_sync,
    srct_tenure_coach_replay,
    srct_tenure_two_source_report,
    task_conn,
)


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


def _cmd_jc_srct_identity(args: argparse.Namespace) -> None:
    """
    JC SP↔源T sid 历史身份对齐件物化（feature-mining 票 06：研究库面）。

    **批 5 起 v1 桥冻结退役**（读口已切 ``jc_srct_catalog``——批 5 报告）：
    本命令保留为取证/复现工具，生产不再定拍重建；活性身份面走
    ``srct-identity-reconcile``（目录 v4）。直开 corpus.duckdb 只读（同
    book-close-align）；输入指纹不变=零动作，``--account-only`` 跳物化
    只出按季对齐率账。报告 JSON 落 stdout。
    """
    settings = resolve_settings()
    rconn = connect_research(args.db)
    require_v1_table_or_exit(
        rconn,
        "jc_srct_identity",
        command="jc-srct-identity",
        table_desc="v1 桥表 jc_srct_identity",
        replacement="现役身份目录请改用 srct-identity-reconcile",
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
    store = CorpusStore(settings.corpus_root)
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
    settings = resolve_settings()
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
    settings = resolve_settings()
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
    settings = resolve_settings()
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


def _cmd_srct_identity_dispositions(args: argparse.Namespace) -> None:
    """
    票 02 第三批：研究目录非 strict 官方 ID 逐项处置 + 15 项阶段归属复核（只读）。

    ``--db`` 研究库以只读打开（不迁移、不写）；源T 侧证据见 ``_open_day_catalog``；
    官方终态取自竞彩 bronze（``--corpus-root``），``--no-official`` 跳过。
    ``--out`` JSONL 一行一 ID；``--phase-review`` 给则另出阶段复核 JSONL；
    ``--summary`` 给则计数落 JSON，计数恒出 stdout。
    """
    settings = resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
