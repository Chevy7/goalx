"""Silver, Gold, Player-Impact materialization and morning 6-stage DAG tasks."""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any, cast

import duckdb
from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    duck_limits,
    endogenous_features,
    gold,
    gold_reader,
    mapping,
    player_impact,
    prematch_standings,
    publications,
    read_manifest,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    elo_silver,
    jc,
    jc_silver,
    srct_deep,
    srct_market,
    srct_remat,
)
from goalx_backend.db import (
    connect,
    migrate,
)
from goalx_backend.tasks._shared import (
    _GOLD_REBUILD_CRON,
    _JC_SILVER_CRON,
    _MORNING_MATERIALIZE_CRON,
    _PLAYER_IMPACT_REMAT_CRON,
    _SRCT_DEEP_SILVER_CRON,
    _SRCT_REMAT_CRON,
    _duck_backlog,
    _maybe_silver_lock,
    _next_run,
    _record_publication,
    _segment_in_child_or_defer,
    pkg_attr,
)
from goalx_backend.tasks.identity import (
    identity_observe_run,
    identity_reconcile_run,
)


def srct_remat_run(
    *,
    full: bool = False,
    allow_full: bool = True,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """
    源T silver 增量物化（票 11）：夜班后定拍，A 线参考链保鲜。

    fixture/xg 按水位门控全量；odds 水位增量（触及分区重写）；护栏命中
    自动全量兜底。full=True 强制全量（维护口径）。allow_full=False 用于
    拍后增量钩子（遇全量护栏直接让位，避免在 worker-1 内触发全量重建）。
    lock_held=True 时调用方已持有 ``silver_build_lock``（早间六段编排流）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        if lock_held:
            report = srct_remat.run_remat(
                store, full=full, allow_full=allow_full, lock_held=True
            )
        elif allow_full:
            report = srct_remat.run_remat(store, full=full)
        else:
            report = srct_remat.run_remat(store, full=full, allow_full=False)
    except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
        _record_publication(
            resolved,
            publications.SRCT_REMAT_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={"next_run_at": pkg_attr("_next_run", _next_run)(_SRCT_REMAT_CRON)},
        )
        raise
    finally:
        store.close()
    if (
        not allow_full
        and report.mode == "deferred"
        and any(
            d.startswith(srct_remat.FULL_DEFERRED_POST_BEAT_PREFIX)
            for d in report.degraded
        )
    ):
        return asdict(report)
    # 发布账（续修批 3）：每拍一行——日报据「当日有无此账」判定拍是否漏跑
    status = (
        publications.STATUS_FAILED
        if report.mode == "degraded"
        else (
            publications.STATUS_DEFERRED
            if report.mode == "deferred" or report.busy
            else publications.STATUS_BUILT
        )
    )
    reads, new = _remat_counts(report)
    _record_publication(
        resolved,
        publications.SRCT_REMAT_DATASET,
        status=status,
        note=report.busy or "; ".join(report.degraded)[:160],
        inputs={
            "mode": report.mode,
            "built_at": report.built_at,
            "repaired_raw": report.repaired_raw,
            "next_run_at": pkg_attr("_next_run", _next_run)(_SRCT_REMAT_CRON),
        },
        reads=reads,
        new=new,
    )
    return asdict(report)


_DEFAULT_SRCT_REMAT_RUN = srct_remat_run


def _gold_rebuild_market_worker(
    settings: Settings,
) -> srct_market.SilverMarketReport:
    """段体（market）：子进程内自建 store，退出即由 OS 全额回收。"""
    store = CorpusStore(settings.corpus_root)
    try:
        return srct_market.build_market_quotes(store)
    finally:
        store.close()


def _gold_rebuild_gold_worker(settings: Settings) -> gold.GoldBuildReport:
    """段体（gold）：face 迁移 + 无锁语料桥（attach_sqlite=False）+ 全量重算。"""
    store = CorpusStore(settings.corpus_root)
    try:
        face = pkg_attr("connect", connect)(settings.db_path, writable_peers=True)
        try:
            migrate(face)  # admin_match_exclusions 缺表即 fail-closed 的前提
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
            duck_limits.apply_build_limits(duck_con)
            try:
                return gold.build_match_features(store, face, duck_con)
            finally:
                duck_con.close()
        finally:
            face.close()
    finally:
        store.close()


def _gold_rebuild_derivations_worker(settings: Settings) -> dict[str, object]:
    """段体（派生）：自算 Elo 与赛前积分榜——各自输入（完赛语料/热身赛果）变了才重算。"""
    store = CorpusStore(settings.corpus_root)
    try:
        face = pkg_attr("connect", connect)(settings.db_path, writable_peers=True)
        try:
            migrate(face)
            duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
            duck_limits.apply_build_limits(duck_con)
            try:
                out: dict[str, object] = {}
                if elo_silver.elo_stale_reason(store, face) is not None:
                    out["elo"] = asdict(
                        elo_silver.build_elo_self(store, face, duck_con)
                    )
                if prematch_standings.standings_stale_reason(store, face) is not None:
                    out["standings"] = prematch_standings.rebuild_prematch_standings(
                        face, store, duck_con
                    )
                return out
            finally:
                duck_con.close()
        finally:
            face.close()
    finally:
        store.close()


def _rebuild_stale_derivations(
    store: CorpusStore,
    settings: Settings,
    payload: dict[str, object],
    *,
    spawn_segments: bool = True,
) -> tuple[dict[str, object], dict[str, object] | None, dict[str, object] | None]:
    """
    派生保鲜段：(落后原因, 重算报告, 让位报告)。

    两路输入都没变=不跑；有落后即在子进程重算，硬死 → 让位报告（明日自愈）；
    一般异常上抛=整轮失败，不拿旧派生面出新特征。
    """
    face = pkg_attr("connect", connect)(settings.db_path, readonly=True)
    try:
        stale: dict[str, object] = {
            "elo": elo_silver.elo_stale_reason(store, face),
            "standings": prematch_standings.standings_stale_reason(store, face),
        }
    finally:
        face.close()
    if not any(stale.values()):
        return {}, None, None
    logger.info("gold-rebuild derivations stale ({}), rebuilding", stale)
    built, deferred = (
        pkg_attr("_segment_in_child_or_defer", _segment_in_child_or_defer)(
            _gold_rebuild_derivations_worker,
            settings,
            "derivations",
            {**payload, "stale": stale},
        )
        if spawn_segments
        else pkg_attr("_segment_in_child_or_defer", _segment_in_child_or_defer)(
            _gold_rebuild_derivations_worker,
            settings,
            "derivations",
            {**payload, "stale": stale},
            spawn_segments=False,
        )
    )
    if deferred is not None:
        return {"stale": stale}, None, deferred
    return {"stale": stale}, cast("dict[str, object]", built), None


def gold_rebuild(
    *,
    settings: Settings | None = None,
    lock_held: bool = False,
    spawn_segments: bool = True,
) -> dict[str, object]:
    """
    Gold 日频重算（misprice 票 03①）+ 发布账（续修批 2d）。

    段体结果无论建成/让位/失败都落 ``build_publications``：让位记原因
    （锁忙/余量不足）与此刻 Gold 缺口（深度完场未进 match_features 的场），
    旧好产物仍在盘上可读；下一可运行时点=次日 08:40 定拍。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    try:
        # 构建前盘上 Gold 的行数：新增计数的基线（构建会改写它，须在读段体之前取）
        prior = _prior_gold_rows(resolved)
        result = pkg_attr("_gold_rebuild_segments", _gold_rebuild_segments)(
            settings=resolved,
            lock_held=lock_held,
            spawn_segments=spawn_segments,
        )
    except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
        _record_publication(
            resolved,
            publications.GOLD_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={
                "next_run_at": pkg_attr("_next_run", _next_run)(_GOLD_REBUILD_CRON)
            },
        )
        raise
    note = str(result.get("deferred") or "")
    gold = cast("dict[str, object] | None", result.get("gold"))
    duck_note = str(gold.get("duckdb") or "") if gold is not None else ""
    if not note and duck_note.startswith("view_refresh_"):
        note = duck_note
    # 产物已重建即发布成功；段后让位（只是视图刷新被跳过）进 note，不改记让位
    built = "gold" in result
    reads, new = _gold_counts(gold, prior)
    _record_publication(
        resolved,
        publications.GOLD_DATASET,
        status=publications.STATUS_BUILT
        if built
        else (publications.STATUS_DEFERRED if note else publications.STATUS_FAILED),
        note=note,
        inputs={
            **_gold_inputs(result.get("gold")),
            **_gold_elo_inputs(result),
            "next_run_at": pkg_attr("_next_run", _next_run)(_GOLD_REBUILD_CRON),
        },
        backlog=pkg_attr("_duck_backlog", _duck_backlog)(resolved),
        reads=reads,
        new=new,
    )
    return result


def _gold_elo_inputs(result: dict[str, object]) -> dict[str, object]:
    """发布账输入水位：自算 Elo 本轮是否重算及原因/版本（未重算=输入未变）。"""
    report = result.get("elo")
    stale = cast("dict[str, object]", result.get("stale") or {})
    if report is None:
        return {"elo_rebuilt": False, "elo_stale": stale.get("elo")}
    built = cast("dict[str, object]", report)
    return {
        "elo_rebuilt": True,
        "elo_stale": stale.get("elo"),
        "elo_built_at": built.get("built_at"),
        "elo_rows": built.get("written"),
    }


def _prior_gold_rows(resolved: Settings) -> tuple[bool, int | None]:
    """
    构建前盘上 Gold 的 ``(是否有 _meta 文件, 行数)``。

    文件在而行数读不出（坏体/降级态的 ``_meta`` 没有 rows）=行数 ``None``——
    与「盘上原本没有」分开，后者才谈得上「写出的行全是新增」。
    """
    store = CorpusStore(resolved.corpus_root)
    try:
        path = store.gold_path(gold_reader.GOLD_PROVIDER, publications.GOLD_DATASET)
        return path.joinpath("_meta.json").exists(), (
            publications.io_count(gold_reader.read_gold_meta(store).get("rows"))
        )
    finally:
        store.close()


def _gold_counts(
    gold: object, prior: tuple[bool, int | None]
) -> tuple[int | None, int | None]:
    """
    Gold 一拍的读/新增计数：``(读入的全集行数, 相对构建前盘上行数的新增)``。

    ``reads``取产出行数——构建器一场一行，``fixture_universe`` 读入多少行就写出
    多少行（``gold.build_match_features`` 现行实现）。``new``=行数相对构建前盘上
    那版的增量；盘上原本没有 ``_meta``（首次构建）即写出的行全是新增；盘上行数
    读不出、或行数不增反减（输入回缩）记未知。
    """
    rows = publications.io_count(_gold_inputs(gold).get("gold_rows"))
    if rows is None:
        return None, None
    existed, prior_rows = prior
    new = rows if not existed else (None if prior_rows is None else rows - prior_rows)
    return rows, new if new is not None and new >= 0 else None


def _gold_inputs(gold: object) -> dict[str, object]:
    """段体报告 → 发布账输入水位（非 dict 形态如实为空）。"""
    report = cast("dict[str, object]", gold) if isinstance(gold, dict) else {}
    return {
        "gold_built_at": report.get("built_at"),
        "gold_rows": report.get("rows"),
        # 实际读入清单摘要（五个 Silver 数据集逐文件 + 运行面三表行集）
        "gold_read_manifest": report.get("read_manifest"),
    }


def _remat_counts(report: srct_remat.RematReport) -> tuple[int | None, int | None]:
    """
    源T silver 增量物化一拍的读/新增计数：``(自水位起读到的新工件数, 新增行数)``。

    ``reads``=各数据集自上次水位起的新工件数之和——增量物化这一拍真正取用的
    输入（``skip``=零新工件，如实记 0；``busy``=没读，记未知；全量兜底同口径，
    不计全量重读）。``new``：``skip``=零写入即 0；其余模式（增量/全量）报告里
    只有重写行的总数、没有相对上一版的增量——如实记未知，不由总数反推。
    """
    if report.busy:
        return None, None
    reads = sum(report.new_raw.values()) + sum(report.repaired_raw.values())
    return reads, 0 if report.mode == "skip" else None


def _jc_silver_kickoff_degraded(reason: str) -> dict[str, object]:
    """
    五玩法 Silver 段体的让位载荷：开球覆写降级（票 11），``reason`` 具名。

    与段体硬死的让位载荷同形（``{"deferred": note}``，见
    ``_segment_in_child_or_defer``）——父进程据此记发布账 ``deferred``。note 是
    操作者读的那一句：前缀点名是开球覆写降级，后接 mapping 给出的原因（桥缺席 /
    全集读不出 / 全集读空可区分）。
    """
    return {"deferred": f"kickoff overrides degraded: {reason}"[:200]}


def _jc_silver_worker(
    settings: Settings,
) -> jc_silver.SilverJcSpReport | dict[str, object]:
    """
    段体（五玩法 Silver）：子进程内自建 store，退出即由 OS 全额回收。

    开球覆写**降级**时不构建，返回让位载荷（:func:`_jc_silver_kickoff_degraded`）：
    回落到台账开球等于拿降级的输入发布（历史回填场为 NULL）。判断留在子进程里
    ——护栏与覆写出自对全集的同一次读，父进程不另读一遍。
    """
    store = CorpusStore(settings.corpus_root)
    try:
        face = pkg_attr("connect", connect)(settings.db_path, writable_peers=True)
        try:
            migrate(face)
            try:
                duck_con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
            except (duckdb.Error, OSError) as exc:
                logger.warning("jc-silver-rebuild 语料桥缺席：{}", exc)
                return _jc_silver_kickoff_degraded(mapping.BRIDGE_UNAVAILABLE)
            try:
                kickoffs = mapping.srct_kickoff_overrides(face, duck_con)
            finally:
                duck_con.close()
            if kickoffs.degraded is not None:
                return _jc_silver_kickoff_degraded(kickoffs.degraded)
            return jc_silver.build_sp_change_events(
                store, kickoff_overrides=kickoffs.overrides
            )
        finally:
            face.close()
    finally:
        store.close()


def jc_silver_rebuild(*, settings: Settings | None = None) -> dict[str, object]:
    """
    五玩法 Silver 周定拍（续修批 2d）：新 Bronze 进 ``jc_sp_change_event``。

    与 remat/gold 共用 ``silver_build_lock`` 与内存护栏（锁内测余量）；全量
    重读 Bronze 在 spawn 子进程内跑。发布账带**逐玩法待同步场数**（最新
    Bronze 里该玩法有清单却零事件——区分缺数据与加工延迟；具体 ID 清单见
    身份日账）与实际输入的 Bronze 锚；让位/失败同样留账并记下一可运行时点
    （下周二 03:40）。

    让位（票 11）：开球覆写降级（语料桥缺席 / 全集读不出、读空而库里有依赖
    它的链）时这一拍不发布——与 HHAD Gold 在目录降级时同一处置：发布账记
    ``deferred``、note 具名，盘上的上一份好银层保持可读，输入恢复后的下一次
    重建照常。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)

    def deferred_row(note: str) -> dict[str, object]:
        logger.warning("jc-silver-rebuild {}", note)
        _record_publication(
            resolved,
            publications.JC_SILVER_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={"next_run_at": pkg_attr("_next_run", _next_run)(_JC_SILVER_CRON)},
        )
        return {"deferred": note}

    try:
        try:
            with srct_remat.silver_build_lock(store):
                headroom = srct_remat.headroom_bytes()
                if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                    return deferred_row(
                        f"deferred_low_headroom: {headroom / 1024**3:.1f}GiB"
                    )
                try:
                    # 构建前盘上银层的事件行数：新增计数的基线（锁内读——构建会改写它）
                    prior = _jc_silver_prior(store)
                    report, deferred = pkg_attr(
                        "_segment_in_child_or_defer", _segment_in_child_or_defer
                    )(_jc_silver_worker, resolved, "jc_silver", {})
                except read_manifest.InputDrift as exc:
                    # 构建期间上游更新（读前清单与读后复核对不上）：让位不发布
                    return deferred_row(str(exc)[:200])
                except Exception as exc:  # 构建器异常也留账：失败不得记成「没跑」
                    _record_publication(
                        resolved,
                        publications.JC_SILVER_DATASET,
                        status=publications.STATUS_FAILED,
                        note=f"{type(exc).__name__}: {exc}"[:200],
                        inputs={
                            "next_run_at": pkg_attr("_next_run", _next_run)(
                                _JC_SILVER_CRON
                            )
                        },
                    )
                    raise
                if deferred is None and isinstance(report, dict):
                    # 段体输入降级（开球覆写读不出）：段体自己给出的让位载荷，
                    # 与子进程硬死同一条通道——不发布
                    deferred = report
                if deferred is not None:
                    return deferred_row(str(deferred.get("deferred") or ""))
                silver_report = cast("jc_silver.SilverJcSpReport", report)
                view_refresh = ""
                for attempt in range(3):
                    try:
                        corpus_duckdb.build_corpus_duckdb(store)
                        view_refresh = "ok"
                        break
                    except duckdb.Error as exc:
                        view_refresh = f"{type(exc).__name__}: {exc}"[:160]
                        logger.warning(
                            "corpus.duckdb 视图刷新锁占（第 {} 次）：{}",
                            attempt + 1,
                            exc,
                        )
                        time.sleep(10)
                else:
                    view_refresh = f"view_refresh_failed: {view_refresh}"
        except srct_remat.RematLockBusy as exc:
            return deferred_row(f"deferred_silver_build_lock_busy: {exc}")
    finally:
        store.close()
    payload = asdict(silver_report)
    _record_publication(
        resolved,
        publications.JC_SILVER_DATASET,
        status=publications.STATUS_BUILT,
        # Silver 已建成=发布成功；视图刷新失败（读口仍用旧视图）如实进 note
        note="" if view_refresh == "ok" else view_refresh,
        inputs={
            "built_at": silver_report.built_at,
            "bronze_anchor": silver_report.bronze_anchor,
            # 实际读入清单摘要（读了哪个 Bronze 前缀、目录面哪一版）
            "read_manifest": silver_report.read_manifest,
            "next_run_at": pkg_attr("_next_run", _next_run)(_JC_SILVER_CRON),
        },
        backlog={"pending_match_counts": dict(silver_report.pending_match_counts)},
        reads=silver_report.matches,
        new=_jc_silver_new(silver_report, prior),
    )
    return payload


def _jc_silver_events(meta: Mapping[str, object]) -> int | None:
    """五玩法 Silver ``_meta`` 的总事件行数（各玩法事件数齐才加总；缺任一=None）。"""
    total = 0
    for play in jc.PLAYTYPES:
        count = publications.io_count(meta.get(f"events_{play}"))
        if count is None:
            return None
        total += count
    return total


def _jc_silver_prior(store: CorpusStore) -> tuple[bool, int | None]:
    """构建前盘上五玩法 Silver 的 ``(是否有 _meta 文件, 事件行数)``。"""
    root = store.silver_path(jc.JC_PROVIDER, publications.JC_SILVER_DATASET)
    return root.joinpath("_meta.json").exists(), _jc_silver_events(
        publications.dataset_meta(store, jc.JC_PROVIDER, publications.JC_SILVER_DATASET)
    )


def _jc_silver_new(
    report: jc_silver.SilverJcSpReport, prior: tuple[bool, int | None]
) -> int | None:
    """
    五玩法 Silver 一拍的新增：事件行数相对构建前盘上那版的增量。

    盘上原本没有 ``_meta``（首次构建）即写出的行全是新增；盘上行数读不出、或
    不增反减（latest 行被更短的收口行顶替）记未知——不取绝对值冒充新增。
    """
    total = sum(getattr(report, f"events_{play}") for play in jc.PLAYTYPES)
    existed, prior_events = prior
    new = (
        total
        if not existed
        else (None if prior_events is None else total - prior_events)
    )
    return new if new is not None and new >= 0 else None


def _gold_rebuild_segments(  # noqa: PLR0911, C901 deferred 状态机：锁忙/三探/派生保鲜/两段子进程硬死，线性分支即审计面
    *,
    settings: Settings | None = None,
    lock_held: bool = False,
    spawn_segments: bool = True,
) -> dict[str, object]:
    """
    Gold 日频重算（misprice 票 03①）：market_quote 保鲜 + gold 全量重建。

    remat 08:10 只物化 odds/fixture/xg——market_quote（gold 收盘族输入）
    曾停摆月余无任何红面（2026-10-07 后 ou_line_drift 对当月全缺，票 03④
    根因坐实）。本任务银段先重物化 market_quote（asian_odds+over_down
    bronze 幂等全量）再 gold 全量重算，08:40 定拍赶在 09:05 晨检 gold
    新鲜度面前。settings 注入口只服务测试接缝。

    内存护栏（票 03 运行实录 2026-11-02 首班；票 04 内存收口）：market/
    gold 两重段各起 spawn 子进程执行——段退出 OS 全额回收，arena 残留
    根治；子进程硬死（OOM 等）→ BrokenProcessPool → deferred 让位明日
    自愈，不硬闯 Crashed。

    构建互斥（boundary-hardening 票 02）：market_quote 面与手工
    srct-market/srct-odds 同走 silver_build_lock（同一把 srct_remat_lock）
    ——撞锁（如 08:10 全量 remat 未收班）即 deferred 让位，不并行重建。

    余量探测在预算内（票 07③）：先持 silver_build_lock（重任务并发
    预算=1），锁内测余量——"通过余量检查"即蕴含"独占预算"，启动瞬间
    两任务同时通过检查后各自分配内存的窗口被关死。口径/下限与 remat
    全量同源（srct_remat.headroom_bytes / FULL_REMAT_MIN_HEADROOM_BYTES）。
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    if not resolved.db_path.exists():
        raise FileNotFoundError(f"运行面库不存在: {resolved.db_path}")
    store = CorpusStore(resolved.corpus_root)
    derivations: dict[str, object] = {}
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = f"deferred_low_headroom: {headroom / 1024**3:.1f}GiB"
                logger.warning("gold-rebuild {}", note)
                return {"deferred": note}  # with 出口释放预算，明日定拍自愈
            market_report, deferred = (
                pkg_attr("_segment_in_child_or_defer", _segment_in_child_or_defer)(
                    _gold_rebuild_market_worker, resolved, "market", {}
                )
                if spawn_segments
                else pkg_attr("_segment_in_child_or_defer", _segment_in_child_or_defer)(
                    _gold_rebuild_market_worker,
                    resolved,
                    "market",
                    {},
                    spawn_segments=False,
                )
            )
            if deferred is not None:
                return deferred
            market_report = cast(
                "srct_market.SilverMarketReport", market_report
            )  # helper 契约：二者恰一非 None，cast 仅收窄
            # 段间余量复探（2026-11-05 OOM 收口）：子进程退出=OS 全额回收，
            # 复探见真值；不足即 deferred（明日自愈）不硬闯 Crashed
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = (
                    f"deferred_midrun_low_headroom_before_gold:"
                    f" {headroom / 1024**3:.1f}GiB"
                )
                logger.warning("gold-rebuild {}", note)
                return {"deferred": note, "market": asdict(market_report)}
            # 自算 Elo 保鲜（quant-data-repair 票 04 / 用户故事 18）：elo_self 不是
            # 任何定拍的产物，完赛语料扩了它不会自己跟——旧特征因此被用到新比赛
            # 切片（11-28 复审 2,782 场缺 Elo）。输入摘要变了才重算。
            derivations, rebuilt, deferred = _rebuild_stale_derivations(
                store,
                resolved,
                {"market": asdict(market_report)},
                spawn_segments=spawn_segments,
            )
            if deferred is not None:
                return deferred
            # 派生段已重算即进账：后续任一段让位时发布账也要记到（correctness I3）
            elo_block: dict[str, object] = {**derivations, **(rebuilt or {})}
            try:
                report, deferred = (
                    pkg_attr("_segment_in_child_or_defer", _segment_in_child_or_defer)(
                        _gold_rebuild_gold_worker,
                        resolved,
                        "gold",
                        {"market": asdict(market_report), **elo_block},
                    )
                    if spawn_segments
                    else pkg_attr(
                        "_segment_in_child_or_defer", _segment_in_child_or_defer
                    )(
                        _gold_rebuild_gold_worker,
                        resolved,
                        "gold",
                        {"market": asdict(market_report), **elo_block},
                        spawn_segments=False,
                    )
                )
            except read_manifest.InputDrift as exc:
                # 构建期间上游更新（读前清单与读后复核对不上）：让位不发布，
                # 盘上一份好 Gold 保持可读；已经重算的派生段照常进账
                note = str(exc)[:200]
                logger.warning("gold-rebuild {}", note)
                return {
                    "deferred": note,
                    "market": asdict(market_report),
                    **elo_block,
                }
            if deferred is not None:
                return deferred
            report = cast("gold.GoldBuildReport", report)  # 同上
            # correctness F3：API 只读连接短暂持锁会让视图刷新（写开库）
            # IOException——gold/meta 已落盘，视图路径绑定刷新本近幂等，
            # 短重试后仍占则记账跳过（明日自愈），不让日频面假红
            # 桥重建段前同探（本段只 CREATE OR REPLACE VIEW=元数据级，
            # 廉价；探的是后续首个消费方进场前的系统余量水位）
            headroom = srct_remat.headroom_bytes()
            if headroom < srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES:
                note = (
                    f"deferred_midrun_low_headroom_before_duckdb:"
                    f" {headroom / 1024**3:.1f}GiB"
                )
                logger.warning("gold-rebuild {}", note)
                return {
                    "deferred": note,
                    "market": asdict(market_report),
                    "gold": asdict(report),
                    **elo_block,
                }
            duckdb_note = "view_refresh_skipped:duck-lock"
            for attempt in range(3):
                try:
                    duckdb_note = str(corpus_duckdb.build_corpus_duckdb(store))
                    break
                except duckdb.Error as exc:
                    logger.warning(
                        "corpus.duckdb 视图刷新锁占（第 {} 次）：{}", attempt + 1, exc
                    )
                    time.sleep(10)
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        logger.warning("gold-rebuild {}", note)
        return {"deferred": note}
    finally:
        store.close()
    return {
        "market": asdict(market_report),
        "gold": {**asdict(report), "duckdb": duckdb_note},
        **elo_block,
    }


def jc_silver_next_run_at() -> str | None:
    """竞彩 Silver 周定拍的下一可运行时点（已采待同步清单的「下一次可跑时间」）。"""
    return pkg_attr("_next_run", _next_run)(_JC_SILVER_CRON)


def srct_deep_silver_run(
    *,
    force: bool = False,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """Zero-network rebuild of the 8 Source T deep Silver Parquet tables."""
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            if not force and not srct_deep.srct_deep_needs_rebuild(store):
                _record_publication(
                    resolved,
                    publications.SRCT_DEEP_SILVER_DATASET,
                    status=publications.STATUS_BUILT,
                    note="up_to_date",
                    inputs={
                        "mode": "skip",
                        "next_run_at": pkg_attr("_next_run", _next_run)(
                            _SRCT_DEEP_SILVER_CRON
                        ),
                    },
                    reads=0,
                    new=0,
                )
                return {"mode": "skip", "reason": "up_to_date"}
            report = srct_deep.build_srct_deep_silver(store)
            duck_path = corpus_duckdb.build_corpus_duckdb(store)
            total_rows = (
                report.half_stats_rows
                + report.events_rows
                + report.lineups_rows
                + report.injuries_rows
                + report.ratings_rows
                + report.day_halftime_rows
                + report.odds_entities_rows
                + report.analysis_deep_rows
            )
            _record_publication(
                resolved,
                publications.SRCT_DEEP_SILVER_DATASET,
                status=publications.STATUS_BUILT,
                note="",
                inputs={
                    "mode": "built",
                    "built_at": report.built_at,
                    "duckdb": str(duck_path),
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _SRCT_DEEP_SILVER_CRON
                    ),
                },
                reads=report.sids_scanned,
                new=total_rows,
            )
            return {
                "mode": "built",
                "duckdb": str(duck_path),
                **asdict(report),
            }
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        _record_publication(
            resolved,
            publications.SRCT_DEEP_SILVER_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={
                "next_run_at": pkg_attr("_next_run", _next_run)(_SRCT_DEEP_SILVER_CRON)
            },
        )
        return {"mode": "deferred", "busy": str(exc)}
    except Exception as exc:
        _record_publication(
            resolved,
            publications.SRCT_DEEP_SILVER_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={
                "next_run_at": pkg_attr("_next_run", _next_run)(_SRCT_DEEP_SILVER_CRON)
            },
        )
        raise
    finally:
        store.close()


def player_impact_remat_run(
    *,
    lookback_days: int = 90,
    lock_held: bool = False,
    settings: Settings | None = None,
) -> dict[str, object]:
    """
    Materialize opponent-adjusted ``catalog.srct_player_impact`` outside write locks.

    All DuckDB reads (via lock-free Parquet views) and forward-only residual
    calculations complete before opening a brief ``atomic(catalog_conn)`` upsert.
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    try:
        with _maybe_silver_lock(store, lock_held=lock_held):
            try:
                duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
            except FileNotFoundError:
                _record_publication(
                    resolved,
                    publications.PLAYER_IMPACT_DATASET,
                    status=publications.STATUS_BUILT,
                    note="no_parquet_views",
                    inputs={
                        "mode": "skip",
                        "lookback_days": lookback_days,
                        "next_run_at": pkg_attr("_next_run", _next_run)(
                            _PLAYER_IMPACT_REMAT_CRON
                        ),
                    },
                    reads=0,
                    new=0,
                )
                return {
                    "mode": "skip",
                    "reason": "no_parquet_views",
                    "matches_processed": 0,
                    "rows_written": 0,
                }
            endogenous_rebuilt = False
            catalog_conn: sqlite3.Connection | None = None
            try:
                if endogenous_features.endogenous_stale_reason(store) is not None:
                    endogenous_features.materialize_endogenous_features(store, duck_con)
                    endogenous_rebuilt = True
                catalog_conn = pkg_attr("connect", connect)(
                    resolved.db_path, writable_peers=True
                )
                migrate(catalog_conn)
                res = player_impact.materialize_player_impact(
                    duck_con,
                    catalog_conn,
                    lookback_days=lookback_days,
                )
            finally:
                duck_con.close()
                if catalog_conn is not None:
                    catalog_conn.close()
            if endogenous_rebuilt:
                try:
                    corpus_duckdb.build_corpus_duckdb(store)
                except duckdb.Error as exc:
                    logger.warning(
                        "endogenous_match_features duckdb 视图刷新跳过：{}", exc
                    )
            _record_publication(
                resolved,
                publications.PLAYER_IMPACT_DATASET,
                status=publications.STATUS_BUILT,
                note="",
                inputs={
                    "mode": "built",
                    "lookback_days": lookback_days,
                    "materialized_at": res.materialized_at,
                    "source_version": player_impact.SOURCE_VERSION,
                    "next_run_at": pkg_attr("_next_run", _next_run)(
                        _PLAYER_IMPACT_REMAT_CRON
                    ),
                },
                reads=res.matches_processed,
                new=res.rows_written,
            )
            return {"mode": "built", **asdict(res)}
    except srct_remat.RematLockBusy as exc:
        note = f"deferred_silver_build_lock_busy: {exc}"
        _record_publication(
            resolved,
            publications.PLAYER_IMPACT_DATASET,
            status=publications.STATUS_DEFERRED,
            note=note,
            inputs={
                "next_run_at": pkg_attr("_next_run", _next_run)(
                    _PLAYER_IMPACT_REMAT_CRON
                )
            },
        )
        return {"mode": "deferred", "busy": str(exc)}
    except Exception as exc:
        _record_publication(
            resolved,
            publications.PLAYER_IMPACT_DATASET,
            status=publications.STATUS_FAILED,
            note=f"{type(exc).__name__}: {exc}"[:200],
            inputs={
                "next_run_at": pkg_attr("_next_run", _next_run)(
                    _PLAYER_IMPACT_REMAT_CRON
                )
            },
        )
        raise
    finally:
        store.close()


_MORNING_STAGE_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("srct-remat", publications.SRCT_REMAT_DATASET, ()),
    ("srct-deep-silver", publications.SRCT_DEEP_SILVER_DATASET, ("srct-remat",)),
    ("player-impact-remat", publications.PLAYER_IMPACT_DATASET, ("srct-deep-silver",)),
    (
        "identity-reconcile",
        publications.IDENTITY_DATASET,
        ("srct-remat", "srct-deep-silver"),
    ),
    (
        "gold-rebuild",
        publications.GOLD_DATASET,
        (
            "srct-remat",
            "srct-deep-silver",
            "player-impact-remat",
            "identity-reconcile",
        ),
    ),
)


def _stage_deferred_upstream(res: Mapping[str, object]) -> bool:
    """True when a morning build stage deferred, was busy, or degraded."""
    if res.get("busy") or res.get("deferred"):
        return True
    mode = str(res.get("mode") or "")
    return mode in ("deferred", "degraded", "failed")


def _record_morning_deferred(
    resolved: Settings,
    dataset_key: str,
    *,
    note: str,
    next_run: str | None,
    upstream: str | None = None,
) -> None:
    """Record a deferred BuildPublication row for a morning DAG build stage."""
    inputs: dict[str, object] = {"mode": "deferred", "next_run_at": next_run}
    if upstream is not None:
        inputs["upstream"] = upstream
    _record_publication(
        resolved,
        dataset_key,
        status=publications.STATUS_DEFERRED,
        note=note,
        inputs=inputs,
    )


def _morning_stage_runners(
    resolved: Settings,
    *,
    spawn_segments: bool,
    force_deep: bool,
    full_remat: bool,
) -> dict[str, Callable[[], dict[str, object]]]:
    """Build stage callables sharing the caller's held ``silver_build_lock``."""
    return {
        "srct-remat": lambda: pkg_attr("srct_remat_run", srct_remat_run)(
            full=full_remat, allow_full=True, lock_held=True, settings=resolved
        ),
        "srct-deep-silver": lambda: pkg_attr(
            "srct_deep_silver_run", srct_deep_silver_run
        )(force=force_deep, lock_held=True, settings=resolved),
        "player-impact-remat": lambda: pkg_attr(
            "player_impact_remat_run", player_impact_remat_run
        )(lock_held=True, settings=resolved),
        "identity-reconcile": lambda: pkg_attr(
            "identity_reconcile_run", identity_reconcile_run
        )(lock_held=True, settings=resolved),
        "gold-rebuild": lambda: pkg_attr("gold_rebuild", gold_rebuild)(
            settings=resolved, lock_held=True, spawn_segments=spawn_segments
        ),
    }


def _defer_morning_lock_busy(
    resolved: Settings,
    stages: dict[str, dict[str, object]],
    blocked: set[str],
    *,
    lock_busy: str,
    next_run: str | None,
) -> None:
    """Record lock-busy deferral for all five build stages of the morning DAG."""
    note = f"deferred_silver_build_lock_busy: {lock_busy}"
    logger.warning("morning-materialize {}", note)
    for stage_name, dataset_key, _deps in _MORNING_STAGE_SPECS:
        _record_morning_deferred(resolved, dataset_key, note=note, next_run=next_run)
        stages[stage_name] = {"mode": "deferred", "busy": lock_busy}
        blocked.add(stage_name)


def _morning_materialize_mode(
    stages: Mapping[str, Mapping[str, object]],
    *,
    lock_busy: str | None,
    deferred_upstream: Mapping[str, str],
    failed_stages: Sequence[str],
) -> str:
    """Resolve honest terminal mode for ``morning_materialize_run``."""
    if failed_stages or any(
        str(res.get("mode") or "") == "failed" for res in stages.values()
    ):
        return "failed"
    if (
        lock_busy
        or deferred_upstream
        or any(_stage_deferred_upstream(res) for res in stages.values())
    ):
        return "deferred"
    return "completed"


def _morning_stage_spawn_worker(
    stage_name: str,
    settings_json: str,
    spawn_segments: bool,
    force_deep: bool,
    full_remat: bool,
    result_queue: Any,  # noqa: ANN401 - multiprocessing Queue
) -> None:
    """Execute a single morning DAG stage in an isolated spawn worker process."""
    try:
        resolved = Settings.model_validate_json(settings_json)
        runners = _morning_stage_runners(
            resolved,
            spawn_segments=spawn_segments,
            force_deep=force_deep,
            full_remat=full_remat,
        )
        res = dict(runners[stage_name]())
        res["worker_pid"] = os.getpid()
        result_queue.put(("ok", res))
    except Exception as exc:
        result_queue.put(
            (
                "error",
                {
                    "type": type(exc).__name__,
                    "message": str(exc)[:200],
                    "worker_pid": os.getpid(),
                },
            )
        )


def _terminate_spawn_process(proc: Any) -> None:  # noqa: ANN401 - mp Process
    proc.terminate()
    proc.join(timeout=5.0)
    if proc.is_alive():
        proc.kill()
        proc.join(timeout=5.0)


def _drain_spawn_queue(
    result_queue: Any,  # noqa: ANN401 - mp Queue
    proc: Any,  # noqa: ANN401 - mp Process
    *,
    stage_name: str,
    timeout_seconds: float,
) -> tuple[str, dict[str, object]]:
    import queue as queue_mod  # noqa: PLC0415

    deadline = time.monotonic() + timeout_seconds
    result_item: tuple[str, dict[str, object]] | None = None
    while result_item is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _terminate_spawn_process(proc)
            raise TimeoutError(f"morning stage {stage_name} timed out")
        try:
            result_item = result_queue.get(timeout=min(remaining, 0.2))
        except queue_mod.Empty:
            if not proc.is_alive():
                try:
                    result_item = result_queue.get_nowait()
                except queue_mod.Empty:
                    break
    proc.join(timeout=5.0)
    if proc.is_alive():
        _terminate_spawn_process(proc)
    if result_item is None:
        raise RuntimeError(
            f"morning stage {stage_name} exited with code {proc.exitcode}"
        )
    return result_item


def _run_stage_in_spawn_process(
    stage_name: str,
    resolved: Settings,
    *,
    spawn_segments: bool,
    force_deep: bool,
    full_remat: bool,
    timeout_seconds: float = 1800.0,
) -> dict[str, object]:
    """Run one morning stage in a fresh single-task ``spawn`` child process."""
    import multiprocessing  # noqa: PLC0415

    ctx = multiprocessing.get_context("spawn")
    result_queue = ctx.Queue(maxsize=1)
    proc = ctx.Process(
        target=_morning_stage_spawn_worker,
        args=(
            stage_name,
            resolved.model_dump_json(),
            spawn_segments,
            force_deep,
            full_remat,
            result_queue,
        ),
    )
    proc.start()
    try:
        status, payload = _drain_spawn_queue(
            result_queue, proc, stage_name=stage_name, timeout_seconds=timeout_seconds
        )
        if status != "ok":
            raise RuntimeError(f"{payload['type']}: {payload['message']}")
        return dict(payload)
    finally:
        result_queue.close()
        result_queue.join_thread()


def morning_materialize_run(  # noqa: PLR0915 - sequential 6-stage DAG orchestrator
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    spawn_segments: bool = False,
    spawn_stages: bool = False,
    force_deep: bool = False,
    full_remat: bool = False,
) -> dict[str, object]:
    """
    Morning 08:05 6-stage sequential materialization DAG under one build lock.

    Order:
    1. ``srct-remat``
    2. ``srct-deep-silver``
    3. ``player-impact-remat``
    4. ``identity-reconcile``
    5. ``gold-rebuild`` (reads fresh deep silver & player impact; no nested pools)
    6. ``identity-observe`` (always runs outside build lock, honestly records state)

    If any upstream stage defers or fails, dependent downstream build stages do
    NOT overwrite on-disk good artifacts; they record ``BuildPublication`` with
    ``status="deferred"`` and ``note="deferred_upstream:<upstream_stage>"``.
    """
    resolved = (
        settings if settings is not None else pkg_attr("get_settings", get_settings)()
    )
    store = CorpusStore(resolved.corpus_root)
    stages: dict[str, dict[str, object]] = {}
    blocked: set[str] = set()
    deferred_upstream: dict[str, str] = {}
    failed_stages: list[str] = []
    lock_busy: str | None = None
    next_run = pkg_attr("_next_run", _next_run)(_MORNING_MATERIALIZE_CRON)
    stage_runners = _morning_stage_runners(
        resolved,
        spawn_segments=spawn_segments,
        force_deep=force_deep,
        full_remat=full_remat,
    )

    try:
        try:
            with srct_remat.silver_build_lock(store):
                for stage_name, dataset_key, deps in _MORNING_STAGE_SPECS:
                    blocking = next((d for d in deps if d in blocked), None)
                    if blocking is not None:
                        note = f"deferred_upstream:{blocking}"
                        logger.warning("morning-materialize {} {}", stage_name, note)
                        _record_morning_deferred(
                            resolved,
                            dataset_key,
                            note=note,
                            next_run=next_run,
                            upstream=blocking,
                        )
                        stages[stage_name] = {
                            "mode": "deferred",
                            "deferred": note,
                            "upstream": blocking,
                        }
                        deferred_upstream[stage_name] = blocking
                        blocked.add(stage_name)
                        continue
                    try:
                        if spawn_stages:
                            res = _run_stage_in_spawn_process(
                                stage_name,
                                resolved,
                                spawn_segments=spawn_segments,
                                force_deep=force_deep,
                                full_remat=full_remat,
                            )
                        else:
                            res = dict(stage_runners[stage_name]())
                            res.setdefault("worker_pid", os.getpid())
                    except Exception as exc:
                        err = f"{type(exc).__name__}: {exc}"[:200]
                        logger.warning(
                            "morning-materialize {} failed: {}", stage_name, err
                        )
                        stages[stage_name] = {"mode": "failed", "error": err}
                        failed_stages.append(stage_name)
                        blocked.add(stage_name)
                        continue
                    stages[stage_name] = res
                    if _stage_deferred_upstream(res):
                        blocked.add(stage_name)
        except srct_remat.RematLockBusy as exc:
            lock_busy = str(exc)
            _defer_morning_lock_busy(
                resolved, stages, blocked, lock_busy=lock_busy, next_run=next_run
            )
    finally:
        store.close()

    observe: dict[str, object]
    try:
        observe = dict(
            pkg_attr("identity_observe_run", identity_observe_run)(
                settings=resolved, now=now
            )
        )
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"[:200]
        logger.warning("morning-materialize identity-observe failed: {}", err)
        failed_stages.append("identity-observe")
        observe = {"mode": "failed", "error": err}
    stages["identity-observe"] = observe

    mode = _morning_materialize_mode(
        stages,
        lock_busy=lock_busy,
        deferred_upstream=deferred_upstream,
        failed_stages=failed_stages,
    )
    return {
        "mode": mode,
        "lock_busy": lock_busy,
        "deferred_upstream": deferred_upstream,
        "failed_stages": failed_stages,
        "stages": stages,
        "observe": observe,
    }
