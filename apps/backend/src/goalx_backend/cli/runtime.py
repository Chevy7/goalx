"""GoalX CLI domain handlers: runtime."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import duckdb

from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
)
from goalx_backend.data.corpus_store import (
    CorpusStore,
)
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    srct,
    srct_remat,
)
from goalx_backend.db import (
    connect,
    connect_research,
    table_exists,
)


def resolve_settings() -> Settings:
    """Resolve Settings via package root so tests can patch cli.get_settings."""
    from goalx_backend import cli as cli_pkg  # noqa: PLC0415

    return cli_pkg.get_settings()


def resolve_task_conn() -> AbstractContextManager[sqlite3.Connection]:
    """Resolve task_conn via package root so tests can patch cli.task_conn."""
    from goalx_backend import cli as cli_pkg  # noqa: PLC0415

    return cli_pkg.task_conn()


def resolve_corpus_anchor() -> AbstractContextManager[duckdb.DuckDBPyConnection | None]:
    """Resolve corpus_anchor via package root so tests can patch cli.corpus_anchor."""
    from goalx_backend import cli as cli_pkg  # noqa: PLC0415

    return cli_pkg.corpus_anchor()


@contextmanager
def _corpus_handles() -> Generator[tuple[duckdb.DuckDBPyConnection, CorpusStore]]:
    """
    回测消费面共享脚手架：corpus.duckdb 只读连接 + 语料树句柄。

    未建桥（corpus.duckdb 不存在）= 运维前置缺失，干净退出而非裸栈
    （correctness F5；引擎级 honest-missing 只覆盖"桥在、视图缺"形态）。
    """
    settings = resolve_settings()
    store = CorpusStore(settings.corpus_root)
    try:
        duck_con = corpus_duckdb.connect(settings)
    except (duckdb.Error, OSError) as exc:
        store.close()
        sys.stderr.write(f"corpus.duckdb 不可用（先跑 gold-build 建桥）: {exc}\n")
        raise SystemExit(2) from exc
    try:
        yield duck_con, store
    finally:
        duck_con.close()
        store.close()


@contextmanager
def _research_conn() -> Generator[sqlite3.Connection]:
    """研究库连接壳（票 07②）：backtest 表读写面，独立于运行面库。"""
    conn = connect_research()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def _open_day_catalog(
    args: argparse.Namespace,
) -> Generator[duckdb.DuckDBPyConnection]:
    """
    只读的源T 日页目录连接（有 ``day_catalog`` 关系）。

    ``--day-catalog-parquet`` 给了用内存视图读该 parquet（不碰语料桥，适合对
    快照库做重放；溢写落系统临时目录，不在语料树里建目录，内存帽收到 1GB）；
    否则开语料桥只读（写方持锁等，限额同其它命令）。
    """
    settings = resolve_settings()
    if args.day_catalog_parquet:
        parquet = Path(args.day_catalog_parquet)
        if not parquet.exists():
            raise SystemExit(f"day_catalog parquet 不存在: {parquet}")
        with tempfile.TemporaryDirectory(prefix="goalx-srct-") as spill_dir:
            duck_con = duckdb.connect(":memory:")
            try:
                duck_con.read_parquet(str(parquet)).create_view("day_catalog")
                apply_resource_limits(duck_con, Path(spill_dir))
                duck_con.execute("SET memory_limit='1GB'")
                duck_con.execute("SET threads=2")
                yield duck_con
            finally:
                duck_con.close()
        return
    bridge = corpus_duckdb.corpus_duckdb_path(settings.corpus_root)
    if not bridge.exists():
        raise SystemExit(f"corpus.duckdb 不存在（先跑 srct-day-catalog）: {bridge}")
    try:
        duck_con = duckdb.connect(str(bridge), read_only=True)
    except duckdb.Error as exc:
        raise SystemExit(f"corpus.duckdb 打不开（写方持锁等）: {exc}") from exc
    try:
        apply_resource_limits(duck_con, settings.corpus_root / "tmp")
        yield duck_con
    finally:
        duck_con.close()


def _parse_success_rate(stats: srct.SrctCollectStats) -> float | None:
    """解析成功率（无解析样本返回 None——空日不折算成 1.0）。"""
    denom = stats.parsed_ok + len(stats.parse_failed)
    return round(stats.parsed_ok / denom, 4) if denom else None


def _silver_lock_busy_exit(cmd: str, exc: srct_remat.RematLockBusy) -> SystemExit:
    """手工 silver 构建撞锁（票 02 人裁决）：立即退出并报持锁信息。"""
    return SystemExit(f"{cmd}: silver 构建锁被占（{exc}），另一构建进行中，退出")


def _silver_lock_unavailable_exit(
    cmd: str, exc: sqlite3.OperationalError
) -> SystemExit:
    """
    获锁短事务撞锁表写锁忙（BEGIN IMMEDIATE 超时）。

    持锁方不可读，同样立即退出不构建（correctness F2，票 02）——裸栈
    不给人读信息。
    """
    return SystemExit(f"{cmd}: remat 锁表繁忙/不可读（{exc}），退出不构建")


def _recollect_sids(args: argparse.Namespace) -> tuple[list[str], dict[str, object]]:
    """核取清单来源二选一：``--sids-file`` 逐行 / ``--from-census`` 按分类名筛。"""
    if bool(args.sids_file) == bool(args.from_census):
        raise SystemExit(
            "srct-odds-recollect：--sids-file 与 --from-census 必须且只能给一个"
        )
    if args.sids_file:
        sids = [
            line.strip()
            for line in Path(args.sids_file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        return sids, {}
    classes = {name.strip() for name in (args.classes or "").split(",") if name.strip()}
    if not classes:
        raise SystemExit("srct-odds-recollect：--from-census 须配 --classes 分类名")
    return srct.recollect_sids_from_census(Path(args.from_census), classes), {
        "census": args.from_census,
        "classes": sorted(classes),
    }


def _write_json(payload: object, out: str | None) -> None:
    """报告落盘（给了 --out 才写并回显路径；否则回显正文）。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    if not out:
        sys.stdout.write(text)
        return
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    sys.stdout.write(json.dumps({"written": out}, ensure_ascii=False) + "\n")


def _replay_progress(message: str) -> None:
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


def require_v1_table_or_exit(
    conn: sqlite3.Connection,
    table: str,
    *,
    command: str,
    table_desc: str,
    replacement: str,
    close_on_exit: bool = False,
) -> None:
    """Abort with a uniform Schema v2 retirement message when ``table`` is absent."""
    if table_exists(conn, table):
        return
    if close_on_exit:
        conn.close()
    raise SystemExit(
        f"{command} 已随五域 Schema v2 退役（{table_desc} 已归档移除；{replacement}）"
    )


_RETIRED_DATASET_CLI_GUARDS: dict[str, tuple[str, str, str]] = {
    "understat-sync": (
        "understat_matches",
        "旧表 understat_matches / understat_sync_runs",
        "现役 xG 特征请改用 fotmob-sync / srct-deep-silver",
    ),
    "clubelo-sync": (
        "elo_ratings",
        "旧表 elo_ratings",
        "现役 Elo 评级请改用 elo-build 自算银层 elo_self",
    ),
}


def guard_retired_dataset_cli(command: str) -> None:
    """Fail-fast before network I/O when a dataset CLI targets retired v1 tables."""
    spec = _RETIRED_DATASET_CLI_GUARDS.get(command)
    if spec is None:
        return
    table, table_desc, replacement = spec
    settings = resolve_settings()
    conn = connect(settings.db_path, readonly=settings.db_path.is_file())
    try:
        require_v1_table_or_exit(
            conn,
            table,
            command=command,
            table_desc=table_desc,
            replacement=replacement,
        )
    finally:
        conn.close()
