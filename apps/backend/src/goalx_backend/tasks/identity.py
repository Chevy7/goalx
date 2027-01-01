"""Cross-source identity, observation ledger, and isolated/cutover recompute audits."""

from __future__ import annotations

import json
import math
import sqlite3
import tempfile
import time
import zlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Never, cast

import duckdb
from loguru import logger

from goalx_backend.betting import auto_strategy as au
from goalx_backend.betting import frozen as frozen_mod
from goalx_backend.betting import funnel as funnel_mod
from goalx_backend.betting import probes
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.funnel import (
    track2_srct_consumptions,
    track2_srct_fixture_ids,
)
from goalx_backend.betting.settle import evaluate_bet
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    cutover_recompute,
    duck_limits,
    far_rows,
    gold_reader,
    identity_audit,
    identity_ledger,
    identity_repair,
    jc_hhad_gold,
    jc_srct_identity,
    mapping,
    price_ledger,
    publications,
    quote_evidence,
    read_manifest,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data import results as rs
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    clubelo,
    jc,
    jc_silver,
    srct,
    srct_asof,
    srct_remat,
    srct_shift,
    srct_silver,
    understat,
    uniform,
)
from goalx_backend.db import (
    connect,
    connect_research,
    current_version,
    migrate,
    readonly_sqlite_uri,
    table_exists,
    utc_now_iso,
)
from goalx_backend.evaluation import backtest as bt_mod
from goalx_backend.evaluation import baseline_freeze as baseline_freeze_mod
from goalx_backend.evaluation import clv as clv_mod
from goalx_backend.evaluation import (
    isolated_recompute,
)
from goalx_backend.evaluation.replay_clock import sale_stop_ms
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.forecast import (
    forecasts_for_fixture_between,
)
from goalx_backend.modelling.team_align import (
    english_alias_census,
    nonself_srct_aliases,
    record_srct_aliases,
    record_srct_en_aliases,
    srct_alias_rows_for_teams,
    srct_en_team_ids,
    sync_clubelo_aliases,
)
from goalx_backend.modelling.team_align import (
    trusted_alias_sets as team_align_trusted_sets,
)
from goalx_backend.models import BetMode
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    StorageLayout,
    infer_domain_layout,
)
from goalx_backend.tasks._shared import (
    _IDENTITY_RECONCILE_CRON,
    _JC_SILVER_CRON,
    _SRCT_ODDS_SILVER,
    _SRCT_UNIVERSE_SILVER,
    _catalog_identity,
    _maybe_silver_lock,
    _next_run,
    _peak_rss_mb,
    _record_publication,
    corpus_anchor,
    pkg_attr,
    task_conn,
)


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
    conn_cm = (
        pkg_attr("task_conn", task_conn)(settings)
        if settings is not None
        else pkg_attr("task_conn", task_conn)()
    )
    anchor_cm = (
        pkg_attr("corpus_anchor", corpus_anchor)(settings)
        if settings is not None
        else pkg_attr("corpus_anchor", corpus_anchor)()
    )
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
    store = CorpusStore(
        corpus_root or pkg_attr("get_settings", get_settings)().corpus_root
    )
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
    root = corpus_root or pkg_attr("get_settings", get_settings)().corpus_root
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
    with (
        pkg_attr("task_conn", task_conn)() as conn,
        pkg_attr("corpus_anchor", corpus_anchor)() as duck_con,
    ):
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
    with pkg_attr("task_conn", task_conn)() as conn:
        return mapping.audit_mapping(conn)


def identity_reconcile_run(
    *, settings: Settings | None = None, lock_held: bool = False
) -> dict[str, object]:
    """
    批 4 在售发现接线（spec story 6）：day_catalog 重建 + 目录身份面物化。

    未预期的异常同样先落 ``failed`` 账（HHAD Gold 记让位：本拍没拿新桥重算）
    再原样上抛——失败不得记成「没跑」。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    try:
        return pkg_attr("_identity_reconcile_run", _identity_reconcile_run)(
            resolved, lock_held=lock_held
        )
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
                inputs={
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _IDENTITY_RECONCILE_CRON
                    )
                },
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
                inputs={
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _IDENTITY_RECONCILE_CRON
                    )
                },
            )
            return {"mode": "deferred", "detail": str(exc), "at": utc_now_iso()}
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
        rconn = connect_research(resolved.research_db_path)
        run_conn = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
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
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _IDENTITY_RECONCILE_CRON
                    ),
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
                inputs={
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _IDENTITY_RECONCILE_CRON
                    )
                },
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


_PUBLICATION_RUNS: tuple[tuple[str, str], ...] = (
    ("srct-remat", publications.SRCT_REMAT_DATASET),
    ("identity-reconcile", publications.IDENTITY_DATASET),
    ("gold-rebuild", publications.GOLD_DATASET),
    ("jc-silver-rebuild", publications.JC_SILVER_DATASET),
)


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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    resolved_now = now or datetime.now(UTC)
    day = identity_ledger.previous_day(resolved_now)
    start, end = identity_ledger.day_bounds_utc(day)
    store = CorpusStore(resolved.corpus_root)
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    rconn = pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    root = CorpusStore(pkg_attr("get_settings", get_settings)().corpus_root).root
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
            run_conn = pkg_attr("connect", connect)(run_copy, writable_peers=True)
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
    writer = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    resolved_now = now or datetime.now(UTC)
    through_day = identity_ledger.previous_day(resolved_now)
    store = CorpusStore(resolved.corpus_root)
    try:
        snapshot = pkg_attr("_recompute_in_snapshot", _recompute_in_snapshot)(
            resolved, store
        )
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
    peek = pkg_attr("connect", connect)(research, readonly=True)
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
    conn: sqlite3.Connection,
    window: _Window,
    sink: _RecomputeSink,
    *,
    settings: Settings | None = None,
) -> None:
    """策略查询层的 auto-v2 部分：按锚时点重跑候选面与选票（只读运行库，不落注）。"""
    sink.face("strategy_query")  # 窗内面常在：没有锚也出这一层（空）
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path,
            expected_model=calibrated.MODEL,
        )
        if settings is not None and settings.calibration_artifact_path is not None
        else None
    )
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
            anchor_dt = au.anchor_datetime(
                anchor, datetime.fromisoformat(business_date).replace(tzinfo=au.BJ)
            )
            replay = (
                probes.replay_calibration_probe(
                    conn, anchor_at=anchor_dt, loaded_calibration=loaded_cal
                )
                if loaded_cal is not None
                else probes.replay_calibration_probe(conn, anchor_at=anchor_dt)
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
            lambda: pkg_attr("_cutover_backtest", _cutover_backtest)(
                conn, settings, store, duck_con, work_dir, window, sink
            ),
        ),
        ("training", lambda: _cutover_training(conn, settings, work_dir, window, sink)),
        ("funnel_valuation", lambda: _cutover_funnel(conn, window, duck_con, sink)),
        (
            "strategy_query",
            lambda: _cutover_auto(conn, window, sink, settings=settings),
        ),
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    # 时刻入口即归一到 UTC 规范形：带 +08:00 偏移的串按字典序比会读错时点资格
    moment = mapping.normalize_instant(at) if at else utc_now_iso()
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    # 研究库尚未建过（从未物化身份面）= 研究面读作空，不炸查询
    rconn = (
        pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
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
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    if not by_day:
        return _replay_audit_batch(
            resolved, business_date=business_date, anchor_label=anchor_label
        )
    tell: Callable[[str], None] = progress or (
        lambda message: logger.info("baseline-replay-audit {}", message)
    )
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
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
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    conn = pkg_attr("connect", connect)(resolved.db_path, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    research = pkg_attr("connect", connect)(resolved.research_db_path, readonly=True)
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
