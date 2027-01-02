"""GoalX CLI domain handlers: ops."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from loguru import logger

from goalx_backend import (
    ops_deploy,
    storage_backup,
    storage_cutover,
    storage_layout,
    tasks,
    watchdog,
)
from goalx_backend.betting import funnel as fn
from goalx_backend.betting.ledger_audit import audit_ledger
from goalx_backend.cli.runtime import (
    _corpus_handles,
    resolve_settings,
)
from goalx_backend.data import (
    ops_alerts,
)
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.db import (
    connect,
    migrate,
)
from goalx_backend.evaluation import haircut as hc
from goalx_backend.evaluation import (
    ledger_digest as ldg,
)
from goalx_backend.evaluation import multiline_bounds as mlb
from goalx_backend.morning_check import run_morning_check
from goalx_backend.tasks import (
    task_conn,
)


def _repo_root() -> Path:
    """Resolve repository root from ``apps/backend/src/goalx_backend/cli/ops.py``."""
    return Path(__file__).resolve().parents[5]


def _cmd_migrate() -> None:
    """执行 schema 迁移。"""
    conn = connect(writable_peers=True)
    version = migrate(conn)
    conn.close()
    logger.info("schema at version {}", version)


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
    settings = resolve_settings()
    repo_root = _repo_root()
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
    settings = resolve_settings()
    base_layout = storage_layout.StorageLayout.from_settings(settings)
    state_root = Path(args.state_root) if args.state_root else base_layout.state_root
    ops_db = Path(args.db_path) if args.db_path else settings.db_path
    research_db = (
        Path(args.research_db_path)
        if args.research_db_path
        else settings.research_db_path
    )
    corpus_root = Path(args.corpus_root) if args.corpus_root else settings.corpus_root
    checkpoint_db = corpus_root / "checkpoint.db"
    layout = replace(
        base_layout,
        state_root=state_root,
        lake_root=corpus_root,
    )
    sources = storage_cutover.LegacySources(
        ops_db_path=ops_db,
        research_db_path=research_db,
        checkpoint_db_path=checkpoint_db,
    )
    repo_root = _repo_root()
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
    settings = resolve_settings()
    base_layout = storage_layout.StorageLayout.from_settings(settings)
    layout = replace(
        base_layout,
        state_root=Path(args.state_root) if args.state_root else base_layout.state_root,
        backup_dir=Path(args.dest) if args.dest else base_layout.backup_dir,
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
    settings = resolve_settings()
    base_layout = storage_layout.StorageLayout.from_settings(settings)
    state_root = Path(args.state_root) if args.state_root else base_layout.state_root
    override_obs = getattr(args, "observations_dir", None)
    override_cal = getattr(args, "calibration_artifact_path", None)
    is_alternate_root = bool(
        args.state_root
        and state_root.expanduser().resolve(strict=False)
        != base_layout.state_root.expanduser().resolve(strict=False)
    )
    obs_target = (
        Path(override_obs)
        if override_obs
        else (state_root / "observations")
        if is_alternate_root
        else base_layout.observations_dir
    )
    cal_name = (
        base_layout.calibration_artifact_path.name
        if base_layout.calibration_artifact_path is not None
        else "calibration.json"
    )
    cal_target = (
        Path(override_cal)
        if override_cal
        else (state_root / "models" / cal_name)
        if is_alternate_root
        else base_layout.calibration_artifact_path
    )
    layout = replace(
        base_layout,
        state_root=state_root,
        observations_dir=obs_target,
        calibration_artifact_path=cal_target,
    )
    repo_root = _repo_root()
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
    settings = resolve_settings()
    base_layout = storage_layout.StorageLayout.from_settings(settings)
    state_root = Path(args.state_root) if args.state_root else base_layout.state_root
    layout = replace(base_layout, state_root=state_root)
    repo_root = _repo_root()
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
    settings = resolve_settings()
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


def _cmd_morning_check() -> None:
    """09:05 晨检代码化（ingest-orchestration 票 01/05）：31 项只读红绿面。"""
    items = run_morning_check(resolve_settings())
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
