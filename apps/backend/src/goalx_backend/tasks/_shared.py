"""Shared DB/DuckDB/child-process helpers and monkeypatch-aware lookup for tasks."""

from __future__ import annotations

import concurrent.futures
import json
import multiprocessing
import resource
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Generator, Sequence
from concurrent.futures.process import BrokenProcessPool
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import duckdb
from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    identity_ledger,
    jc_srct_identity,
    publications,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    srct_remat,
)
from goalx_backend.db import (
    connect,
    migrate,
)


def pkg_attr[T](name: str, default: T) -> T:
    """Resolve monkeypatchable attribute via ``goalx_backend.tasks`` when loaded."""
    pkg = sys.modules.get("goalx_backend.tasks")
    if pkg is None:
        return default
    return cast("T", getattr(pkg, name, default))


@contextmanager
def task_conn(settings: Settings | None = None) -> Generator[sqlite3.Connection]:
    """任务壳：connect → migrate → finally close（cli/flows/api 共享）。"""
    conn = (
        pkg_attr("connect", connect)(settings.db_path, writable_peers=True)
        if settings is not None
        else pkg_attr("connect", connect)(writable_peers=True)
    )
    try:
        migrate(conn)
        yield conn
    finally:
        conn.close()


_SRCT_ODDS_SILVER = "odds_change_event"


_SRCT_UNIVERSE_SILVER = "fixture_universe"


_SRCT_REMAT_CRON = "10 8 * * *"


_GOLD_REBUILD_CRON = "40 8 * * *"


_SRCT_DEEP_SILVER_CRON = "55 8 * * *"


_PLAYER_IMPACT_REMAT_CRON = "5 8 * * *"


_MORNING_MATERIALIZE_CRON = "5 8 * * *"


def _maybe_silver_lock(
    store: CorpusStore, *, lock_held: bool
) -> AbstractContextManager[None]:
    """Acquire ``silver_build_lock`` unless caller already holds it."""
    if lock_held:
        return nullcontext()
    return srct_remat.silver_build_lock(store)


def _in_child_process() -> bool:
    """True when executing inside a spawned worker process (never nest pools)."""
    return multiprocessing.current_process().name != "MainProcess"


def _run_segment_in_child[T](func: Callable[[Settings], T], settings: Settings) -> T:
    """
    段级进程隔离（gold-rebuild 内存收口票 04，票 03 裁决 P2）。

    重段各起独立 spawn 子进程：段退出 OS 全额回收，Python arena 高水位
    残留根治（gunicorn max_requests 同哲学；2026-11-06 晨间 30GB swap
    实录的挤压根因）。ProcessPoolExecutor 会复用 worker，必须**每段独立
    with 块**——段末 shutdown 退出进程才回收。子进程不持锁：父进程全程
    独占 silver_build_lock，窗口语义不变。
    """
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=ctx) as ex:
        return ex.submit(func, settings).result()


def _segment_in_child_or_defer[T](
    func: Callable[[Settings], T],
    settings: Settings,
    tag: str,
    payload: dict[str, object],
    *,
    spawn_segments: bool = True,
) -> tuple[T | None, dict[str, object] | None]:
    """
    段子进程执行；硬死（OOM 等）→（None, deferred 报告）让位明日自愈。

    当 ``spawn_segments=False`` 或已运行在 spawn 子进程内时直接同进程执行，
    严禁嵌套派生孙级 ``ProcessPoolExecutor``。

    只捕 BrokenProcessPool：spawn 基建本身失败（executor 信号量 OSError
    等）不转 deferred 而硬闯 Crashed——环境级故障需人眼，静默让位会把
    每日定拍变成永久跳过（correctness 2026-11-06 裁决=fail-loud）。
    """
    if not spawn_segments or pkg_attr("_in_child_process", _in_child_process)():
        return func(settings), None
    try:
        return pkg_attr("_run_segment_in_child", _run_segment_in_child)(
            func, settings
        ), None
    except BrokenProcessPool as exc:
        note = f"deferred_segment_child_lost_{tag}: {exc}"
        logger.warning("gold-rebuild {}", note)
        return None, {**payload, "deferred": note}


def _duck_backlog(resolved: Settings) -> dict[str, object]:
    """Gold 缺口（只读 duck）；桥缺席降级如实标注。"""
    try:
        duck_con = corpus_duckdb.connect_lockfree(resolved, attach_sqlite=False)
    except (duckdb.Error, OSError):
        return {"degraded": True}
    try:
        return publications.gold_backlog(duck_con)
    finally:
        duck_con.close()


def _record_publication(  # noqa: PLR0913 读/新增计数是一对具名关键字，不并成元组
    resolved: Settings,
    dataset: str,
    *,
    status: str,
    note: str = "",
    inputs: dict[str, object] | None = None,
    backlog: dict[str, object] | None = None,
    reads: int | None = None,
    new: int | None = None,
) -> None:
    """
    发布账落行（运行面库；独立短连接，不复用段体连接）。

    ``reads``/``new``=这一拍读了多少输入、产生了多少新增（非负整数；没读、
    读不到或不适用一律不传——账上落 ``null``，日账据此标 ``reads_unknown``，
    不拿 0 冒充「读到了零个」）。坏值降级成未知、不抛：计数出不了错把一次
    已建成的发布变成任务失败。
    """
    conn = pkg_attr("connect", connect)(resolved.db_path, writable_peers=True)
    try:
        migrate(conn)
        publications.record_publication(
            conn,
            dataset,
            status=status,
            note=note,
            inputs={**publications.io_counts(reads, new), **(inputs or {})},
            backlog=backlog,
        )
    finally:
        conn.close()


def _write_jsonl(path: Path, rows: Sequence[dict[str, object]]) -> None:
    """逐键清单落盘（一行一 JSON；确定序由调用方保证）。"""
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _diff_temp_dir(after: Path) -> Path:
    """差分 spill 目录：数据集所属语料树的 tmp（找不到树形则退回系统临时目录）。"""
    for parent in Path(after).resolve().parents:
        if parent.name in {"silver", "gold"}:
            return parent.parent / "tmp"
    return Path(tempfile.gettempdir())


@contextmanager
def corpus_anchor(
    settings: Settings | None = None,
) -> Generator[duckdb.DuckDBPyConnection | None]:
    """Srct 收盘锚连接统一开关（票 75）：无锁 Parquet 内存视图，缺席降级 None。"""
    try:
        con = corpus_duckdb.connect_lockfree(
            settings or pkg_attr("get_settings", get_settings)()
        )
    except (duckdb.Error, OSError) as exc:
        logger.warning("clv srct anchor unavailable, degraded: {}", exc)
        con = None
    try:
        yield con
    finally:
        if con is not None:
            con.close()


_SENTINEL_BUSY_TIMEOUT_MS = 90_000


_IDENTITY_RECONCILE_CRON = "15 8,13 * * *"


def _next_run(cron: str) -> str | None:
    """该定拍的下一个可运行时点（让位/失败时随发布账留痕）。"""
    return identity_ledger.next_cron_after(cron, datetime.now(UTC))


_JC_SILVER_CRON = "40 3 * * 2"


def _peak_rss_mb() -> float:
    """本进程峰值常驻内存（MB）。``ru_maxrss`` 在 macOS 是字节、Linux 是 KB。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (
        round(peak / (1024 * 1024), 1)
        if sys.platform == "darwin"
        else round(peak / 1024, 1)
    )


def _catalog_identity(
    rconn: sqlite3.Connection | None, jc_match_id: str | None, as_of: str | None = None
) -> str | None:
    """研究面已确认 sid（库缺席/无官方 ID=None——空≠无，由调用方如实呈现）。"""
    if rconn is None or jc_match_id is None:
        return None
    return jc_srct_identity.catalog_identity(rconn, jc_match_id, as_of=as_of)
