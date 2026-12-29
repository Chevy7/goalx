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

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import duckdb
from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import news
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
)
# gold 层视图清单（B 相特征面；路径经 gold_path，视图随首建落地）
_GOLD_VIEWS: tuple[tuple[str, str, str], ...] = (
    ("match_features", GOLD_PROVIDER, GOLD_DATASET),
)
_ALL_VIEWS = _SILVER_VIEWS + _GOLD_VIEWS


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


def _available_view_globs_for_root(root: Path) -> list[tuple[str, str]]:
    """Return `(view_name, parquet_glob)` without opening `checkpoint.db`."""
    available: list[tuple[str, str]] = []
    for view, provider, dataset in _ALL_VIEWS:
        dataset_dir = (
            CorpusStore.gold_dir(root, provider, dataset)
            if provider == GOLD_PROVIDER
            else CorpusStore.silver_dir(root, provider, dataset)
        )
        if (
            not dataset_dir.is_dir()
            or next(dataset_dir.rglob("*.parquet"), None) is None
        ):
            continue
        glob = _escape_glob(dataset_dir.as_posix()) + "/**/*.parquet"
        available.append((view, glob))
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
        con.execute(
            # 视图名/路径来自模块常量与语料树根，非用户输入
            f"""
            CREATE OR REPLACE VIEW {view} AS
            SELECT * FROM read_parquet('{sql_glob}', hive_partitioning = true)
            """  # noqa: S608
        )
        created += 1
    return created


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


@contextmanager
def reader(
    settings: Settings | None = None, *, attach_sqlite: bool = False
) -> Generator[duckdb.DuckDBPyConnection | None]:
    """
    请求域无锁只读连接：`:memory:` 直读已发布 Parquet 视图，缺席降级 None。

    不打开持久化 `corpus.duckdb`，因此不会与 `build_corpus_duckdb` / 08:10
    remat 互相阻塞；按请求开合，不缓存进程级连接。默认不 ATTACH SQLite
    （仅显式 ``attach_sqlite=True`` 的独立 CLI 跨面对账才挂只读 SQLite 面）。
    """
    con: duckdb.DuckDBPyConnection | None
    try:
        resolved = settings or get_settings()
        con = (
            connect_lockfree(resolved, attach_sqlite=True)
            if attach_sqlite
            else connect_lockfree(resolved)
        )
    except (duckdb.Error, OSError) as exc:
        logger.warning("corpus reader degraded: {}", exc)
        con = None
    try:
        yield con
    finally:
        if con is not None:
            con.close()


def hist_matches_count(con: duckdb.DuckDBPyConnection) -> int | None:
    """运行面 hist_matches 行数（跨面冒烟；表缺席/库缺席返回 None）。"""
    try:
        row = con.execute("SELECT count(*) FROM goalx.hist_matches").fetchone()
    except duckdb.Error:
        return None
    return int(row[0]) if row is not None else None
