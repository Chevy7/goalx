"""GoalX CLI domain handlers: governance."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, cast

from loguru import logger

from goalx_backend import (
    storage_layout,
    tasks,
)
from goalx_backend.betting import versioning
from goalx_backend.cli.runtime import (
    resolve_settings,
)
from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.db import (
    atomic,
    connect,
    connect_research,
    migrate,
)
from goalx_backend.evaluation import (
    contraction,
    hypothesis_registry,
    quality_gate,
    weekly_agent,
)


def _cmd_version_register(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    策略版本注册（vision-build 票 01，人 CLI）：三元组幂等落账。

    estimator/calibration/params 三元组=版本身份（内容寻址标识：dc 工件
    身份 / 校准口径 / auto_strategy 参数指纹）；重复注册同三元组返回同 id。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
            disk_warning_gib=resolve_settings().alert_min_free_disk_gib,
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

        settings = resolve_settings()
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
