"""
CorpusStore 接入面（ADR-0011 决策 6）：duckdb/corpus.duckdb 只读桥。

建库 = 银层 Parquet 的视图面（read_parquet + hive 分区列，随数据集逐张
扩）；消费 = `connect()` 以 READ_ONLY 打开 corpus.duckdb 并 ATTACH 运行面
goalx.db（TYPE sqlite, READ_ONLY）——跨面对账（fdhist×源T 等，切片 17）
单引擎单 SQL 可达。运行面永不写：READ_ONLY ATTACH 由 DuckDB 拒绝写路径，
corpus.duckdb 本体只读打开同样拒绝（消费侧任何写路径被拒）。

路径解析：视图引用语料树内 Parquet 的**绝对路径**（read_parquet 按 CWD
解析，不能依赖调用方 CWD）；语料树整体迁移后重建一次即恢复。ATTACH 的
运行面路径在 connect() 时按 Settings 解析（不烙进 duckdb 文件——迁移
零残留）。
"""

from __future__ import annotations

import hashlib
import os
import queue
import sqlite3
import threading
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import duckdb
from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import endogenous_features, news
from goalx_backend.data.corpus_store import GOLD_DATASET, GOLD_PROVIDER, CorpusStore
from goalx_backend.data.duck_limits import apply_resource_limits
from goalx_backend.data.ingest import (
    archive538,
    elo_silver,
    fotmob,
    jc,
    jc_silver,
    polymarket,
    srct,
    srct_deep,
    srct_market,
    srct_odds,
    srct_silver,
    weather,
)
from goalx_backend.storage_layout import infer_domain_layout

CORPUS_DUCKDB_NAME = "corpus.duckdb"
# 源T 1x2d 百家行主锚（bookmaker 字典 space=1x2；消费方 evaluation/clv）
# 运行面 ATTACH 别名（infra 常量，非表名）
RUNNING_FACE_ALIAS = "goalx"
CATALOG_FACE_ALIAS = "goalx_catalog"
WORKSTATION_FACE_ALIAS = "goalx_workstation"
# 银层视图清单（视图名, 语料树 silver 相对路径；随数据集逐张扩：
# 538 静态表+odds/字典=切片 15/16，四件套齐）
_SILVER_VIEWS: tuple[tuple[str, str, str], ...] = (
    (srct_silver.FIXTURE_DATASET, srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET),
    (
        srct_silver.APAC_FIXTURE_DATASET,
        srct.SRCT_PROVIDER,
        srct_silver.APAC_FIXTURE_DATASET,
    ),
    (srct_silver.XG_DATASET, srct.SRCT_PROVIDER, srct_silver.XG_DATASET),
    # 批 1：全赛事轻量目录（raw 日页无 CorpusScope 过滤；身份重建 universe）
    (srct_silver.CATALOG_DATASET, srct.SRCT_PROVIDER, srct_silver.CATALOG_DATASET),
    ("archive_538", archive538.PROVIDER, archive538.DATASET),
    (srct_odds.ODDS_DATASET, srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET),
    (
        srct_odds.BOOKMAKER_DATASET,
        srct.SRCT_PROVIDER,
        srct_odds.BOOKMAKER_DATASET,
    ),
    (srct_market.MARKET_DATASET, srct.SRCT_PROVIDER, srct_market.MARKET_DATASET),
    (srct_market.DETAIL_DATASET, srct.SRCT_PROVIDER, srct_market.DETAIL_DATASET),
    (
        srct_market.ANALYSIS_DATASET,
        srct.SRCT_PROVIDER,
        srct_market.ANALYSIS_DATASET,
    ),
    (
        srct_deep.HALF_STATS_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.HALF_STATS_DATASET,
    ),
    (srct_deep.EVENTS_DATASET, srct.SRCT_PROVIDER, srct_deep.EVENTS_DATASET),
    (
        srct_deep.LINEUPS_DEEP_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.LINEUPS_DEEP_DATASET,
    ),
    (
        srct_deep.INJURIES_DEEP_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.INJURIES_DEEP_DATASET,
    ),
    (
        srct_deep.PLAYER_RATINGS_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.PLAYER_RATINGS_DATASET,
    ),
    (
        srct_deep.DAY_HALFTIME_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.DAY_HALFTIME_DATASET,
    ),
    (
        srct_deep.ODDS_ENTITIES_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.ODDS_ENTITIES_DATASET,
    ),
    (
        srct_deep.ANALYSIS_DEEP_DATASET,
        srct.SRCT_PROVIDER,
        srct_deep.ANALYSIS_DEEP_DATASET,
    ),
    (
        fotmob.EXPECTED_LINEUPS_DATASET,
        fotmob.FOTMOB_PROVIDER,
        fotmob.EXPECTED_LINEUPS_DATASET,
    ),
    (news.DATASET, news.PROVIDER, news.DATASET),
    (fotmob.INJURIES_DATASET, fotmob.FOTMOB_PROVIDER, fotmob.INJURIES_DATASET),
    (fotmob.XG_DATASET, fotmob.FOTMOB_PROVIDER, fotmob.XG_DATASET),
    (
        weather.FORECAST_DATASET,
        weather.WEATHER_PROVIDER,
        weather.FORECAST_DATASET,
    ),
    (
        polymarket.MARKETS_DATASET,
        polymarket.POLYMARKET_PROVIDER,
        polymarket.MARKETS_DATASET,
    ),
    (
        polymarket.ORDERBOOK_DATASET,
        polymarket.POLYMARKET_PROVIDER,
        polymarket.ORDERBOOK_DATASET,
    ),
    (
        polymarket.TRADES_DATASET,
        polymarket.POLYMARKET_PROVIDER,
        polymarket.TRADES_DATASET,
    ),
    (jc_silver.SP_EVENT_DATASET, jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET),
    # 票 78：自算 Elo 逐场赛前值（消费即 join fixture_universe，零跨源映射）
    (elo_silver.DATASET, elo_silver.PROVIDER, elo_silver.DATASET),
    # 票 05：独立内生主裁判与客旅休整特征视图（零改动 gold_features_v5 指纹）
    (
        endogenous_features.DATASET,
        endogenous_features.PROVIDER,
        endogenous_features.DATASET,
    ),
    # v4 Ticket 05: reference.hist_matches -> lake/silver/fdhist/hist_matches/
    ("hist_matches", "fdhist", "hist_matches"),
)
# gold 层视图清单（B 相特征面；路径经 gold_path，视图随首建落地）
_GOLD_VIEWS: tuple[tuple[str, str, str], ...] = (
    ("match_features", GOLD_PROVIDER, GOLD_DATASET),
)
_ALL_VIEWS = _SILVER_VIEWS + _GOLD_VIEWS
# Views whose shards evolve additively across silver versions (e.g. polymarket
# v1 -> v2 dual-book columns) require union_by_name = true.
_UNION_BY_NAME_VIEWS: frozenset[str] = frozenset(
    {
        polymarket.MARKETS_DATASET,
        polymarket.ORDERBOOK_DATASET,
        polymarket.TRADES_DATASET,
    }
)
# Hive-partitioned views whose schema gained first_materialized_at must keep
# hive_partitioning = true AND enable union_by_name = true so legacy shards
# without first_materialized_at read cleanly as NULL alongside new shards.
_HIVE_UNION_BY_NAME_VIEWS: frozenset[str] = frozenset(
    {
        srct_silver.APAC_FIXTURE_DATASET,
        srct_odds.ODDS_DATASET,
        srct_deep.HALF_STATS_DATASET,
        srct_deep.EVENTS_DATASET,
        srct_deep.LINEUPS_DEEP_DATASET,
        srct_deep.INJURIES_DEEP_DATASET,
        srct_deep.PLAYER_RATINGS_DATASET,
        srct_deep.DAY_HALFTIME_DATASET,
        srct_deep.ODDS_ENTITIES_DATASET,
        srct_deep.ANALYSIS_DEEP_DATASET,
    }
)
_PERSISTENT_VIEW_LOCK_STALE_SECONDS = 6 * 3600


# DuckDB 资源帽（memory_limit + spill + threads 帽）自 data.duck_limits 共享：
# 建库（写）/消费（读）/silver 选轨（market 段）连接同口径（2026-11-06 票 04
# 起；threads 帽＝gold-rebuild 内存收口 P3，详见 duck_limits 模块注释）。


def corpus_duckdb_path(root: Path) -> Path:
    """corpus.duckdb 约定路径（树内 duckdb/）。"""
    return Path(root) / "duckdb" / CORPUS_DUCKDB_NAME


def _sql_literal(value: str) -> str:
    """Escape single quotes for DuckDB SQL string literals."""
    return value.replace("'", "''")


def _escape_glob(path_str: str) -> str:
    """Escape DuckDB glob metacharacters in a literal directory prefix."""
    return path_str.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]")


_READER_POOL_MAXSIZE = 4


@dataclass
class _PooledReader:
    con: duckdb.DuckDBPyConnection
    fingerprint: tuple[object, ...]
    root: Path


_pool_lock = threading.Lock()
_reader_pools: dict[Path, queue.LifoQueue[_PooledReader]] = {}


def _safe_entry_stat(entry: os.DirEntry[str]) -> os.stat_result | None:
    try:
        return entry.stat(follow_symlinks=False)
    except OSError:
        return None


def _scan_top_level_entries(
    dataset_dir: Path,
) -> (
    tuple[
        bool, tuple[int, int] | None, tuple[int, int, int], list[tuple[str, int, str]]
    ]
    | None
):
    has_parquet = False
    meta_sig: tuple[int, int] | None = None
    direct_pq_count = 0
    direct_pq_mtime = 0
    direct_pq_size = 0
    subdirs: list[tuple[str, int, str]] = []
    try:
        with os.scandir(dataset_dir) as it:
            for entry in it:
                name = entry.name
                st = _safe_entry_stat(entry)
                if st is None:
                    continue
                if name == "_meta.json":
                    meta_sig = (st.st_mtime_ns, st.st_size)
                elif name.endswith(".parquet") and entry.is_file(follow_symlinks=False):
                    has_parquet = True
                    direct_pq_count += 1
                    direct_pq_mtime = max(direct_pq_mtime, st.st_mtime_ns)
                    direct_pq_size += st.st_size
                elif not name.startswith(".") and entry.is_dir(follow_symlinks=False):
                    subdirs.append((name, st.st_mtime_ns, entry.path))
    except OSError:
        return None
    return (
        has_parquet,
        meta_sig,
        (direct_pq_count, direct_pq_mtime, direct_pq_size),
        subdirs,
    )


def _scan_dir_parquet_sig(
    dir_path: str,
) -> tuple[bool, bool, tuple[int, int, int], list[tuple[str, int, str]]]:
    """Scan one partition directory for direct parquet stats and child dirs."""
    has_parquet = False
    pq_count = 0
    pq_mtime = 0
    pq_size = 0
    child_dirs: list[tuple[str, int, str]] = []
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                name = entry.name
                st = _safe_entry_stat(entry)
                if st is None:
                    continue
                if name.endswith(".parquet") and entry.is_file(follow_symlinks=False):
                    has_parquet = True
                    pq_count += 1
                    pq_mtime = max(pq_mtime, st.st_mtime_ns)
                    pq_size += st.st_size
                elif not name.startswith(".") and entry.is_dir(follow_symlinks=False):
                    child_dirs.append((name, st.st_mtime_ns, entry.path))
    except OSError:
        return False, False, (0, 0, 0), []
    return has_parquet, bool(child_dirs), (pq_count, pq_mtime, pq_size), child_dirs


def _scan_dataset_generation(
    dataset_dir: Path,
) -> tuple[bool, tuple[object, ...]]:
    """Fast 2-level os.scandir fingerprint for one dataset directory."""
    try:
        root_stat = dataset_dir.stat()
    except OSError:
        return False, ()
    if not dataset_dir.is_dir():
        return False, ()
    top = _scan_top_level_entries(dataset_dir)
    if top is None:
        return False, ()
    has_parquet, meta_sig, direct_sig, subdirs = top
    subdirs.sort(key=lambda item: item[0])
    nested_unknown = False
    sub1_sigs: list[
        tuple[
            str,
            int,
            tuple[int, int, int],
            tuple[tuple[str, int, tuple[int, int, int]], ...],
        ]
    ] = []
    for sub1_name, sub1_mtime, sub1_path in subdirs:
        s1_has_pq, _s1_has_children, s1_pq_sig, sub2_dirs = _scan_dir_parquet_sig(
            sub1_path
        )
        if s1_has_pq:
            has_parquet = True
        sub2_dirs.sort(key=lambda item: item[0])
        sub2_sigs: list[tuple[str, int, tuple[int, int, int]]] = []
        for sub2_name, sub2_mtime, sub2_path in sub2_dirs:
            s2_has_pq, s2_has_children, s2_pq_sig, _sub3_dirs = _scan_dir_parquet_sig(
                sub2_path
            )
            if s2_has_pq:
                has_parquet = True
            elif s2_has_children:
                nested_unknown = True
            sub2_sigs.append((sub2_name, sub2_mtime, s2_pq_sig))
        sub1_sigs.append((sub1_name, sub1_mtime, s1_pq_sig, tuple(sub2_sigs)))
    if not has_parquet and nested_unknown:
        has_parquet = next(dataset_dir.rglob("*.parquet"), None) is not None
    sig: tuple[object, ...] = (
        root_stat.st_mtime_ns,
        meta_sig,
        direct_sig,
        tuple(sub1_sigs),
    )
    return has_parquet, sig


_view_gen_lock = threading.Lock()
_manual_view_generation = 0


def bump_view_generation() -> int:
    """Increment monotonic view generation after atomic Silver compaction swaps."""
    global _manual_view_generation  # noqa: PLW0603
    with _view_gen_lock:
        _manual_view_generation += 1
        return _manual_view_generation


def _inspect_corpus_views(
    root: Path,
) -> tuple[tuple[object, ...], list[tuple[str, str]]]:
    """Compute generation fingerprint and available `(view_name, glob)` pairs."""
    with _view_gen_lock:
        manual_gen = _manual_view_generation
    fp_parts: list[object] = [("manual_gen", manual_gen)]
    available: list[tuple[str, str]] = []
    for view, provider, dataset in _ALL_VIEWS:
        dataset_dir = (
            CorpusStore.gold_dir(root, provider, dataset)
            if provider == GOLD_PROVIDER
            else CorpusStore.silver_dir(root, provider, dataset)
        )
        has_pq, sig = _scan_dataset_generation(dataset_dir)
        if not has_pq and view == "hist_matches":
            sibling = root.parent / "silver" / provider / dataset
            if sibling != dataset_dir:
                sib_has_pq, sib_sig = _scan_dataset_generation(sibling)
                if sib_has_pq:
                    dataset_dir = sibling
                    has_pq, sig = sib_has_pq, sib_sig
        fp_parts.append((view, has_pq, sig))
        if has_pq:
            glob = _escape_glob(dataset_dir.as_posix()) + "/**/*.parquet"
            available.append((view, glob))
    return tuple(fp_parts), available


def corpus_fs_generation(root: Path) -> str:
    """Return a compact sub-ms SHA-256 generation digest for published Parquet views."""
    resolved = Path(root).expanduser().resolve(strict=False)
    fp, _available = _inspect_corpus_views(resolved)
    return hashlib.sha256(repr(fp).encode()).hexdigest()[:16]


def _get_reader_pool(root: Path) -> queue.LifoQueue[_PooledReader]:
    with _pool_lock:
        pool = _reader_pools.get(root)
        if pool is None:
            pool = queue.LifoQueue(maxsize=_READER_POOL_MAXSIZE)
            _reader_pools[root] = pool
        return pool


def _cleanup_temp_objects(con: duckdb.DuckDBPyConnection) -> bool:
    """Drop lingering `temp.main.*` tables/views before returning a connection."""
    try:
        rows = con.execute(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_catalog = 'temp' AND table_schema = 'main'"
        ).fetchall()
        for name, ttype in rows:
            quoted = '"' + str(name).replace('"', '""') + '"'
            if str(ttype).upper() == "VIEW":
                con.execute(f"DROP VIEW IF EXISTS temp.main.{quoted}")
            else:
                con.execute(f"DROP TABLE IF EXISTS temp.main.{quoted}")
    except duckdb.Error as exc:
        logger.warning("corpus pool temp cleanup failed, discarding conn: {}", exc)
        return False
    return True


def _create_pooled_reader(
    root: Path,
    fingerprint: tuple[object, ...],
    available: list[tuple[str, str]],
) -> _PooledReader:
    con = duckdb.connect(":memory:")
    try:
        apply_resource_limits(con, root / "tmp")
        created = _register_parquet_views(
            con, drop_missing=True, available_globs=available
        )
        if created == 0:
            raise FileNotFoundError(f"no published silver/gold parquet under {root}")
    except BaseException:
        con.close()
        raise
    return _PooledReader(con=con, fingerprint=fingerprint, root=root)


def reset_reader_pool() -> None:
    """Drain and close all pooled DuckDB reader connections."""
    with _pool_lock:
        pools = list(_reader_pools.values())
        _reader_pools.clear()
    for pool in pools:
        while True:
            try:
                entry = pool.get_nowait()
            except queue.Empty:
                break
            try:
                entry.con.close()
            except duckdb.Error:
                pass


def _available_view_globs_for_root(root: Path) -> list[tuple[str, str]]:
    """Return `(view_name, parquet_glob)` without opening `checkpoint.db`."""
    _fp, available = _inspect_corpus_views(root)
    return available


def _available_view_globs(store: CorpusStore) -> list[tuple[str, str]]:
    """Return `(view_name, parquet_glob)` for datasets with at least one parquet."""
    return _available_view_globs_for_root(store.root)


def _register_parquet_views(
    con: duckdb.DuckDBPyConnection,
    store: CorpusStore | None = None,
    *,
    drop_missing: bool = False,
    available_globs: list[tuple[str, str]] | None = None,
) -> int:
    """Register published Silver/Gold Parquet datasets as DuckDB views."""
    if available_globs is not None:
        available = dict(available_globs)
    elif store is not None:
        available = dict(_available_view_globs(store))
    else:
        available = {}
    created = 0
    for view, _provider, _dataset in _ALL_VIEWS:
        glob = available.get(view)
        if glob is None:
            if drop_missing:
                # 无 parquet：跳建并弃残视图——残留 CREATE OR REPLACE 的旧
                # 视图指向空 glob，查询即 IOException（correctness-review
                # 2026-10-08 F2/F3 根因）
                logger.warning("corpus.duckdb：{} 无 parquet，跳过建视图", view)
                con.execute(f"DROP VIEW IF EXISTS {view}")  # 视图名=模块常量
            continue
        sql_glob = _sql_literal(glob)
        # Union-by-name views may mix legacy root data.parquet and obs_date= shards,
        # which raises a hive partition mismatch unless hive_partitioning = false.
        if view in _UNION_BY_NAME_VIEWS:
            read_opts = "hive_partitioning = false, union_by_name = true"
        elif view in _HIVE_UNION_BY_NAME_VIEWS:
            read_opts = "hive_partitioning = true, union_by_name = true"
        else:
            read_opts = "hive_partitioning = true"
        con.execute(
            # 视图名/路径来自模块常量与语料树根，非用户输入
            f"""
            CREATE OR REPLACE VIEW {view} AS
            SELECT * FROM read_parquet('{sql_glob}', {read_opts})
            """  # noqa: S608
        )
        created += 1
    return created


def has_dataset_parquet(store: CorpusStore, provider: str, dataset: str) -> bool:
    """Return True if a silver/gold dataset directory already has a Parquet shard."""
    dataset_dir = (
        CorpusStore.gold_dir(store.root, provider, dataset)
        if provider == GOLD_PROVIDER
        else CorpusStore.silver_dir(store.root, provider, dataset)
    )
    has_pq, _sig = _scan_dataset_generation(dataset_dir)
    return has_pq


def maybe_init_persistent_views(
    store: CorpusStore,
    *,
    transitioned_datasets: Sequence[tuple[str, str]],
    stale_after_seconds: float = _PERSISTENT_VIEW_LOCK_STALE_SECONDS,
) -> Path | None:
    """
    Refresh persistent ``corpus.duckdb`` only on 0->1 shard transition under lock.

    High-frequency sync workers (polymarket/fotmob/weather) must never contend
    on persistent ``corpus.duckdb`` write locks during routine shard appends;
    in-memory ``connect_lockfree`` / ``reader()`` views discover new shards
    immediately. If the logical remat lock is busy (or DuckDB/checkpoint is
    momentarily locked), skip gracefully and return ``None``.
    """
    if not transitioned_datasets:
        return None
    run_token = uuid.uuid4().hex
    try:
        holder = store.try_acquire_remat_lock(
            stale_after_seconds=stale_after_seconds, run_token=run_token
        )
    except sqlite3.Error as exc:
        logger.warning("corpus.duckdb init lock unavailable, skipping: {}", exc)
        return None
    if holder is not None:
        logger.debug(
            "corpus.duckdb init skipped (remat lock busy by pid={}) for {}",
            holder.get("holder_pid"),
            transitioned_datasets,
        )
        return None
    try:
        return build_corpus_duckdb(store)
    except duckdb.Error as exc:
        logger.warning("corpus.duckdb init skipped due to duckdb lock: {}", exc)
        return None
    finally:
        try:
            store.release_remat_lock(run_token)
        except sqlite3.Error as exc:
            logger.warning("corpus.duckdb init lock release failed: {}", exc)


def build_corpus_duckdb(store: CorpusStore) -> Path:
    """
    建/重建 corpus.duckdb：全部 silver 视图（幂等，CREATE OR REPLACE）。

    空语料（该数据集尚无 parquet）跳过建视图并告警——首夜数据落地前
    `srct-silver` 可跑不炸，视图下次重建自愈。
    """
    store.ensure_tree()  # duckdb/ 目录随首建落地
    path = corpus_duckdb_path(store.root)
    con = duckdb.connect(str(path))
    try:
        apply_resource_limits(con, store.root / "tmp")
        _register_parquet_views(con, store, drop_missing=True)
    finally:
        con.close()
    return path


def _attach_running_face(con: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    """Attach read-only SQLite faces (`goalx`, `goalx_catalog`, `goalx_workstation`)."""
    inferred = infer_domain_layout(settings.db_path)
    if inferred is None:
        face = _sql_literal(settings.db_path.resolve().as_posix())
        for alias in (RUNNING_FACE_ALIAS, CATALOG_FACE_ALIAS, WORKSTATION_FACE_ALIAS):
            con.execute(
                f"""ATTACH IF NOT EXISTS '{face}'
                AS {alias} (TYPE sqlite, READ_ONLY)"""
            )
        return
    _dom, layout = inferred
    for alias, path in (
        (RUNNING_FACE_ALIAS, layout.reference_db_path),
        (CATALOG_FACE_ALIAS, layout.catalog_db_path),
        (WORKSTATION_FACE_ALIAS, layout.workstation_db_path),
    ):
        sql_path = _sql_literal(path.resolve().as_posix())
        con.execute(
            f"""ATTACH IF NOT EXISTS '{sql_path}'
            AS {alias} (TYPE sqlite, READ_ONLY)"""
        )


def connect(settings: Settings) -> duckdb.DuckDBPyConnection:
    """
    消费侧连接：corpus.duckdb 只读 + 运行面 goalx 只读 ATTACH。

    只进不出——连接上任何写（视图 INSERT、goalx.* 写、建库建表）都会被
    DuckDB 拒绝。调用方负责 close()。
    """
    con = duckdb.connect(str(corpus_duckdb_path(settings.corpus_root)), read_only=True)
    try:
        apply_resource_limits(con, settings.corpus_root / "tmp")
        _attach_running_face(con, settings)
    except BaseException:
        con.close()
        raise
    return con


def connect_lockfree(
    settings: Settings, *, attach_sqlite: bool = False
) -> duckdb.DuckDBPyConnection:
    """
    无锁只读连接：`:memory:` 直挂已发布 Silver/Gold Parquet 视图（按需挂 SQLite）。

    永不打开磁盘上的持久化 `corpus.duckdb` 或 `checkpoint.db` 文件，避免与
    `build_corpus_duckdb` / 08:10 remat / 夜班写入争抢锁。默认 ``attach_sqlite=False``：
    不经 DuckDB ``sqlite_scanner`` 打开 SQLite，杜绝双 ``libsqlite3`` 在 ``close()``
    时互相清除 POSIX ``fcntl`` WAL 锁导致 ``disk I/O error``；
    仅独立 CLI 跨面对账显式传 ``attach_sqlite=True``。若语料树内无任何已发布
    Parquet，抛 `FileNotFoundError` 供 `reader()` 降级为 `None`（且不在空语料根下建
    tmp/）。调用方负责 close()。
    """
    available = _available_view_globs_for_root(settings.corpus_root)
    if not available:
        raise FileNotFoundError(
            f"no published silver/gold parquet under {settings.corpus_root}"
        )
    con = duckdb.connect(":memory:")
    try:
        apply_resource_limits(con, settings.corpus_root / "tmp")
        created = _register_parquet_views(
            con, drop_missing=False, available_globs=available
        )
        if created == 0:
            raise FileNotFoundError(
                f"no published silver/gold parquet under {settings.corpus_root}"
            )
        if attach_sqlite:
            _attach_running_face(con, settings)
    except BaseException:
        con.close()
        raise
    return con


def _safe_close(con: duckdb.DuckDBPyConnection) -> None:
    try:
        con.close()
    except duckdb.Error:
        pass


def _checkout_pooled_reader(
    root: Path,
    fp: tuple[object, ...],
    available: list[tuple[str, str]],
) -> tuple[_PooledReader, queue.LifoQueue[_PooledReader]]:
    pool = _get_reader_pool(root)
    try:
        candidate = pool.get_nowait()
    except queue.Empty:
        candidate = None
    if candidate is not None:
        if candidate.fingerprint == fp:
            return candidate, pool
        try:
            created = _register_parquet_views(
                candidate.con,
                drop_missing=True,
                available_globs=available,
            )
            if created > 0:
                candidate.fingerprint = fp
                return candidate, pool
        except duckdb.Error as exc:
            logger.warning("corpus pool refresh failed, rebuilding: {}", exc)
        _safe_close(candidate.con)
    return _create_pooled_reader(root, fp, available), pool


def _checkin_pooled_reader(
    entry: _PooledReader, pool: queue.LifoQueue[_PooledReader] | None
) -> None:
    if _cleanup_temp_objects(entry.con) and pool is not None:
        try:
            pool.put_nowait(entry)
        except queue.Full:
            _safe_close(entry.con)
    else:
        _safe_close(entry.con)


@contextmanager
def reader(
    settings: Settings | None = None, *, attach_sqlite: bool = False
) -> Generator[duckdb.DuckDBPyConnection | None]:
    """
    请求域无锁只读连接：池化 `:memory:` 直读已发布 Parquet 视图，缺席降级 None。

    不打开持久化 `corpus.duckdb`，因此不会与 `build_corpus_duckdb` / 08:10
    remat 互相阻塞。默认走有界进程内连接池（按数据集 1 级扫描指纹按需刷新
    视图，归还时清理 `temp.main.*`）；显式 ``attach_sqlite=True`` 始终走非
    池化独享连接，避免双 `libsqlite3` 干扰。
    """
    if attach_sqlite:
        con: duckdb.DuckDBPyConnection | None
        try:
            con = connect_lockfree(settings or get_settings(), attach_sqlite=True)
        except (duckdb.Error, OSError) as exc:
            logger.warning("corpus reader degraded: {}", exc)
            con = None
        try:
            yield con
        finally:
            if con is not None:
                _safe_close(con)
        return

    entry: _PooledReader | None = None
    pool: queue.LifoQueue[_PooledReader] | None = None
    try:
        resolved = settings or get_settings()
        root = resolved.corpus_root.expanduser().resolve(strict=False)
        fp, available = _inspect_corpus_views(root)
        if available:
            entry, pool = _checkout_pooled_reader(root, fp, available)
    except (duckdb.Error, OSError) as exc:
        logger.warning("corpus reader degraded: {}", exc)
        if entry is not None:
            _safe_close(entry.con)
        entry = None
    try:
        yield entry.con if entry is not None else None
    finally:
        if entry is not None:
            _checkin_pooled_reader(entry, pool)


def hist_matches_count(con: duckdb.DuckDBPyConnection) -> int | None:
    """运行面/Parquet 银层 hist_matches 行数（跨面冒烟；缺席返回 None）。"""
    for sql in (
        "SELECT count(*) FROM hist_matches",
        "SELECT count(*) FROM goalx.hist_matches",
    ):
        try:
            row = con.execute(sql).fetchone()
            if row is not None:
                return int(row[0])
        except duckdb.Error:
            continue
    return None
