"""GoalX CLI domain handlers: ingest_feeds."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import cast

import duckdb
import httpx
from loguru import logger

from goalx_backend import (
    tasks,
)
from goalx_backend.cli.runtime import (
    _corpus_handles,
    _research_conn,
    _write_json,
    require_v1_table_or_exit,
    resolve_corpus_anchor,
    resolve_settings,
    resolve_task_conn,
)
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    jc_menu,
    jc_settlement,
    mapping,
    quote_evidence,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import (
    tm_player_identity as tpi,
)
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    archive538,
    jc,
    jc_audit,
    jc_backfill,
    jc_silver,
    propline,
    sporttery,
    srct,
    tm_snapshot,
    zucai_official,
)
from goalx_backend.data.ingest import guardian_silver as gs
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.db import (
    connect,
    connect_research,
)
from goalx_backend.evaluation import (
    menu_baseline,
)
from goalx_backend.evaluation import metrics as ev
from goalx_backend.evaluation import news_signal as nsw
from goalx_backend.llm import guardian_extract as gx
from goalx_backend.tasks import (
    clubelo_elo_for_team,
    jc_silver_next_run_at,
    standings_watermark_report,
    task_conn,
    tm_coach_crosscheck,
    tm_coach_report,
)


def _cmd_venues_extract() -> None:
    """Zero-network scan of archived Source T match_detail bronze venue labels."""
    from goalx_backend.data import venues as venues_mod  # noqa: PLC0415
    from goalx_backend.data.corpus_store import CorpusStore  # noqa: PLC0415

    settings = resolve_settings()
    conn = connect(settings.db_path, writable_peers=True)
    store = CorpusStore(settings.corpus_root)
    try:
        report = venues_mod.extract_venues_from_srct_archive(store, conn)
        sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    finally:
        store.close()
        conn.close()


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
    settings = resolve_settings()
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


def _cmd_propline_verify_bind(args: argparse.Namespace) -> None:
    """
    批 1：PropLine 事件双侧重验 + 显式绑定（dry-run 缺省，``--apply`` 落库）。

    证据=归档 raw（data/observations/propline）事件身份 × fixture 全源
    别名（批 0 排除生效）× 开球窗三关；不过即退出非零。绑定审计落
    propline_verified_binds；identity_exclusions 不动（自动 join 仍禁）。
    """
    settings = resolve_settings()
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
    settings = resolve_settings()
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
    settings = resolve_settings()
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
    settings = resolve_settings()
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
    settings = resolve_settings()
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


def _cmd_news_pit_beat(args: argparse.Namespace) -> None:
    """新闻/伤停 PIT 前向夜拍（票 17）：手动/冒烟触发（定拍面在 daily-wrap）。"""
    kwargs: dict[str, int] = {}
    if args.request_cap:
        kwargs["request_cap"] = args.request_cap
    payload = tasks.news_pit_beat(**kwargs)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_guardian_status() -> None:
    """卫报双轨报告（autoresearch 票 17）：回填存量清单 + 增量通道夜拍面（只读）。"""
    payload = tasks.guardian_status()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _cmd_jc_collect(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """
    竞彩官方 SP 历史采集（票 70）：getFixedBonusV1 → jc provider raw+bronze。

    一场一请求全量返回（幂等缓存）；oddsHistory={} 合法空只落 raw。
    settings 注入口只服务测试接缝。
    """
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
    with resolve_task_conn() as conn, resolve_corpus_anchor() as duck_con:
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


def _cmd_jc_menu(args: argparse.Namespace, *, settings: Settings | None = None) -> None:
    """同锚菜单（票 03；只读）：前向按归档原文回放，历史按 Silver 源时钟。"""
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_jc_sale_timeline(
    args: argparse.Namespace, *, settings: Settings | None = None
) -> None:
    """销售状态时间线（票 03；只读）：逐份回放原文，按观测时刻给状态段与证据引用。"""
    resolved = settings if settings is not None else resolve_settings()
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
    resolved = settings if settings is not None else resolve_settings()
    conn = connect(resolved.db_path, readonly=True)
    try:
        summary = jc_menu.raw_coverage_summary(conn, resolved.observations_dir)
    finally:
        conn.close()
    _write_json(summary, args.out)


def _cmd_standings_watermark(args: argparse.Namespace) -> None:
    """逐联赛积分榜水位（票 04；只读）：应有/现有/仍缺及原因，重算前后各跑一次。"""
    report = standings_watermark_report()
    if args.out:
        _write_json(report, args.out)
        report = {**report, "written": args.out}
    sys.stdout.write(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    )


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
    settings = resolve_settings()
    conn = connect_research(args.db or settings.research_db_path)
    try:
        require_v1_table_or_exit(
            conn,
            "tm_snap_runs",
            command="tm-snapshot-sync",
            table_desc="旧快照表 tm_snap_*",
            replacement=(
                "现役任期身份请改用 srct-tenure-silver / srct-tenure-reconcile"
            ),
        )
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
    settings = resolve_settings()
    conn = connect_research(args.db or settings.research_db_path)
    try:
        require_v1_table_or_exit(
            conn,
            "tm_player_links",
            command="tm-player-bridge",
            table_desc="旧桥表 tm_player_links",
            replacement="现役任期身份请改用 srct-tenure-reconcile",
        )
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
    resolved = settings if settings is not None else resolve_settings()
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


def _cmd_pool_backfill(args: argparse.Namespace) -> None:
    """彩池历史彩果回填：官方 V2 逐期倒查（票 68；已有官方面自动跳过）。"""
    payload = tasks.pool_backfill(periods=args.periods)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
