"""Shared pytest fixtures for the backend test suite."""

from __future__ import annotations

import atexit
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import duckdb
import pytest
from fastapi.testclient import TestClient

# 测试不继承本地部署配置（票 37：本地 .env 冻结的采集范围会改变采集行为）
os.environ["GOALX_ODDS_API_SPORT_SCOPE"] = ""
os.environ["GOALX_STORAGE_MODE"] = "auto"

# 测试隔离默认约束（report-audit-20261104 票 10①）：Settings 的存储路径
# 默认值整体钉进会话临时目录——部分构造（只传 db_path）不再把研究库/
# corpus/observations/models 落到 CWD data/ 或 $HOME/goalx-data
# （goals4 测试污染真实库前科；env 优先于 .env，构造时即生效）
_ISOLATION_ROOT = Path(tempfile.mkdtemp(prefix="goalx-test-defaults-"))
for _key, _sub in (
    ("GOALX_STATE_ROOT", "state"),
    ("GOALX_DB_PATH", "goalx.db"),
    ("GOALX_RESEARCH_DB_PATH", "research.db"),
    ("GOALX_OBSERVATIONS_DIR", "observations"),
    ("GOALX_BACKUP_DIR", "backups"),
    ("GOALX_MODELS_DIR", "models"),
    ("GOALX_SHADOW_MODELS_DIR", "models-shadow"),
    ("GOALX_CORPUS_ROOT", "corpus"),
    ("GOALX_REPO_SERVE_LOCK_PATH", "runtime/serve.lock"),
):
    # 硬赋值（同票 37 先例）：shell 已导出的同名 env 也钉死在隔离目录，
    # 不静默穿透到真实库/语料树
    os.environ[_key] = str(_ISOLATION_ROOT / _sub)
os.environ.pop("GOALX_CALIBRATION_ARTIFACT_PATH", None)
atexit.register(shutil.rmtree, _ISOLATION_ROOT, ignore_errors=True)

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, gold
from goalx_backend.data.corpus_store import (
    GOLD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.silver import write_dataset_meta, write_partition
from goalx_backend.db import connect, migrate
from goalx_backend.export_openapi import EXPORT_SETTINGS
from goalx_backend.main import create_app


@pytest.fixture
def settings() -> Settings:
    """Deterministic settings shared with the contract exporter."""
    return EXPORT_SETTINGS


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """ASGI test client bound to a fresh application."""
    with TestClient(create_app(settings=settings)) as test_client:
        yield test_client


@pytest.fixture
def db() -> Iterator[sqlite3.Connection]:
    """Fresh migrated in-memory database per test."""
    conn = connect(":memory:")
    migrate(conn)
    yield conn
    conn.close()


# ---- 十年引擎（票 13）合成 gold 环境 ----
# 直写 gold parquet（gold._SCHEMA）+ 建桥 + 迁移后的运行面库：绕过采集链，
# 引擎消费面（match_features 视图）与生产同构。行构造器在各测试文件本地
# 定义（importlib 模式下跨文件不可裸 import conftest 符号）。


@pytest.fixture
def gold_env(tmp_path: Path):
    """工厂：种 gold 行集 → 建桥 → 上下文管理器 yielding (face, duck_con, store)。

    face 为迁移后的运行面 sqlite，**两链表齐备**（backtest 表就绪）：回测引擎
    的生产写口是研究库连接（票 07②），测试经同一张 face 既写回测表又用
    运行面表（hist_matches/fixtures 等）；研究库专有表（backtest_folds 等）
    的 DDL 也落在这张混合库上。duck_con 挂 match_features 视图与 face
    只读 ATTACH。_meta 钉的成熟度基准日 = 2026-10-08（era1/era2 样本全
    放行）。用法：``with gold_env(rows) as (face, duck_con, store): ...``
    """
    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
    )
    research_applied = False  # 同一测试多次 make() 共用同一库文件：只施加一次

    @contextmanager
    def make(
        rows: list[dict[str, Any]],
    ) -> Iterator[tuple[sqlite3.Connection, duckdb.DuckDBPyConnection, CorpusStore]]:
        nonlocal research_applied
        face = connect(settings.db_path)
        migrate(face)
        research_applied = True
        store = CorpusStore(settings.corpus_root)
        root = store.gold_path(GOLD_PROVIDER, GOLD_DATASET)
        if rows:  # 空行集=空语料（无 parquet → 建桥跳过 gold 视图，同真树初生态）
            write_partition(root / "all", rows, gold._SCHEMA)
        write_dataset_meta(
            root,
            {
                "gold_version": gold.GOLD_VERSION,
                "built_at": "2026-10-08T00:00:00",
                "rows": len(rows),
                "maturity_today": "2026-10-08",
                "input_digests": {"srct/fixture_universe": "deadbeef"},
            },
        )
        corpus_duckdb.build_corpus_duckdb(store)
        duck_con = corpus_duckdb.connect(settings)
        try:
            yield face, duck_con, store
        finally:
            duck_con.close()
            face.close()

    return make


# ---- checkpoint 探针与旧库（srct-identity-followup 票 06）----
# 「只读报表不在语料树里建库建表」的断言面：探表本身只开不建，否则探查会把
# 被测的「没建库」掩盖掉；旧库=升级前遗留、缺当期班表的 checkpoint.db。
# importlib 模式下测试文件之间不能互相 import，跨文件共用的测试助手只能以
# 夹具形式落在这里（惰性实例化：不请求它的测试不背任何东西）。


@pytest.fixture
def checkpoint_tables() -> Callable[[Path], list[str] | None]:
    """工厂：``checkpoint_tables(库路径)`` → 库里的表名（排序）；库文件不在返回
    ``None``。"""

    def tables(checkpoint: Path) -> list[str] | None:
        if not checkpoint.is_file():
            return None
        conn = sqlite3.connect(f"{checkpoint.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return [
                name
                for (name,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
            ]
        finally:
            conn.close()

    return tables


@pytest.fixture
def old_checkpoint() -> Callable[[Path, ...], Path]:
    """工厂：``old_checkpoint(库路径, *别的表)`` → 在已存在的目录下造一个旧库
    ``checkpoint.db``：文件在、只带点名的表（不点名=零张表），没有
    ``srct_shift_matches``。"""

    def make(checkpoint: Path, *tables: str) -> Path:
        conn = sqlite3.connect(checkpoint)
        try:
            for table in tables:  # 表名=测试点名的字面量，非输入
                conn.execute(f"CREATE TABLE {table} (x)")
            conn.commit()
        finally:
            conn.close()
        return checkpoint

    return make


# ---- 研究身份面护栏的断言助手（srct-identity-followup 票 09/10/11）----
# test_jc_srct_identity 与 test_jc_srct_catalog 两个文件逐字节共用的两件；同上，
# 只能以夹具形式落在这里（不请求它的测试不背任何东西）。


@pytest.fixture
def research_dump() -> Callable[[sqlite3.Connection], str]:
    """``research_dump(连接)`` → 整库 SQL 转储——零动作的逐字节凭据（任何表的任何
    一行动了都会变）。"""
    return lambda conn: "\n".join(conn.iterdump())


@pytest.fixture
def zero_jc_bronze() -> Callable[[CorpusStore], None]:
    """``zero_jc_bronze(语料树)``：把 JC sp_history 的 Bronze 截成 0 字节（崩溃留下
    的空文件：锚是 "0:mtime" 这样的非空串，Bronze 锚护栏不触发）。"""

    def zero(store: CorpusStore) -> None:
        path = store.bronze_path("jc", "sp_history")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")

    return zero


@pytest.fixture
def face_has_rows_spy(monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[str]]:
    """``face_has_rows_spy()`` → 记录列表：此后每次「旧面是否为空」的查询都往里追加
    所查的面表名（探针只旁路计数，判断仍走原函数）。"""

    def install() -> list[str]:
        from goalx_backend.data import jc_srct_identity

        calls: list[str] = []
        real = jc_srct_identity._face_has_rows

        def spy(conn: sqlite3.Connection, face_table: str) -> bool:
            calls.append(face_table)
            return real(conn, face_table)

        monkeypatch.setattr(jc_srct_identity, "_face_has_rows", spy)
        return calls

    return install


@pytest.fixture
def interleaved_materialize(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., dict[str, Any]]:
    """``interleaved_materialize(物化入口, 连接 A, 连接 B, *args_b, **kwargs_b)``
    → B 的报告（B 抛出的异常原样上抛）。

    复现「首跑豁免 × 并发物化」的交错（文件库两个连接，锁与快照都是真的）：
    调用前 A 已在**未提交**的写事务里建好非空面（持写锁）；B 在线程里跑物化，
    事务外判「旧面是否为空」读到的是已提交快照（空面），走到写事务门口
    （``BEGIN IMMEDIATE`` 之前）时通知主线程；主线程此刻才提交 A，B 的写锁等待
    到此结束、继续往后走。只在 ``jc_srct_identity.atomic`` 外包一层探针控制次序，
    事务本身仍是生产的那一份。"""

    def run(
        materialize: Callable[..., dict[str, Any]],
        conn_a: sqlite3.Connection,
        conn_b: sqlite3.Connection,
        args_b: tuple[Any, ...],
        kwargs_b: dict[str, Any],
    ) -> dict[str, Any]:
        from contextlib import contextmanager
        from threading import Event, Thread

        from goalx_backend.data import jc_srct_identity

        entered = Event()
        real_atomic = jc_srct_identity.atomic

        @contextmanager
        def atomic_spy(conn: sqlite3.Connection) -> Iterator[None]:
            if conn is conn_b:
                entered.set()  # B 已过事务外的判空，正要拿写锁
            with real_atomic(conn):
                yield

        with monkeypatch.context() as patch:
            patch.setattr(jc_srct_identity, "atomic", atomic_spy)
            outcome: dict[str, Any] = {}

            def run_b() -> None:
                try:
                    outcome["report"] = materialize(conn_b, *args_b, **kwargs_b)
                except BaseException as exc:
                    outcome["error"] = exc

            worker = Thread(target=run_b)
            worker.start()
            assert entered.wait(timeout=10), "B 没走到写事务门口"
            conn_a.commit()  # A 的真面此刻才提交
            worker.join(timeout=30)
        assert "error" not in outcome, outcome.get("error")
        return cast("dict[str, Any]", outcome["report"])

    return run


@pytest.fixture
def official_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete on-sale page for pre-v7 lifecycle tests. Real ticket gates run."""
    from apps.backend.tests.fixtures.decision_pages import face, receipt

    from goalx_backend.betting import approval

    monkeypatch.setattr(approval, "menu_receipt", receipt)
    monkeypatch.setattr(approval, "official_face", face)


@pytest.fixture
def archived_probe_inputs(monkeypatch: pytest.MonkeyPatch, official_page: None) -> None:
    """Test pre-certification snapshots with their historical candidate set."""
    from goalx_backend.betting import approval
    from goalx_backend.betting import auto_strategy as au

    monkeypatch.setattr(au, "anchor_candidates", au.archived_candidates)
    monkeypatch.setattr(
        au,
        "_auto_approval",
        lambda _db, legs, _stake, **_kw: approval.Approval(legs, None),
    )


_RETIRED_TABLE_DDLS_CACHE: dict[str, str] | None = None


def retired_archive_table_ddls() -> dict[str, str]:
    """Load legacy DDLs from ``migrations.py`` solely for offline archive unit tests."""
    global _RETIRED_TABLE_DDLS_CACHE  # noqa: PLW0603
    if _RETIRED_TABLE_DDLS_CACHE is not None:
        return _RETIRED_TABLE_DDLS_CACHE
    from goalx_backend import migrations, storage_schemas

    retired = set(storage_schemas.RETIRED_ZOMBIE_TABLES)
    found: dict[str, str] = {}
    for chain in (migrations.MIGRATIONS, migrations.RESEARCH_MIGRATIONS):
        tmp = sqlite3.connect(":memory:")
        for _ver, step in chain:
            if callable(step):
                step(tmp)
            else:
                for stmt in step:
                    tmp.execute(stmt)
        for name, sql in tmp.execute(
            "SELECT name, sql FROM sqlite_master"
            " WHERE type = 'table' AND sql IS NOT NULL"
        ):
            if name in retired:
                found[name] = sql
        tmp.close()
    _RETIRED_TABLE_DDLS_CACHE = found
    return found


def seed_retired_archive_tables(
    conn: sqlite3.Connection, tables: tuple[str, ...] | None = None
) -> None:
    """Create retired archive tables in test-only connections (never in prod v2)."""
    ddls = retired_archive_table_ddls()
    targets = tables if tables is not None else tuple(sorted(ddls))
    for name in targets:
        ddl = ddls[name]
        # Make creation idempotent for repeated fixture calls.
        safe = ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
        conn.execute(safe)
    if "srcb_change_runs" in targets:
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS srcb_change_runs_no_delete "
            "BEFORE DELETE ON srcb_change_runs BEGIN "
            "SELECT RAISE(ABORT, 'srcb_change_runs is append-only'); END"
        )
    if "tm_player_bridge_runs" in targets:
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS tm_player_bridge_runs_no_delete "
            "BEFORE DELETE ON tm_player_bridge_runs BEGIN "
            "SELECT RAISE(ABORT, 'tm_player_bridge_runs is append-only'); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS tm_player_bridge_runs_no_update "
            "BEFORE UPDATE ON tm_player_bridge_runs BEGIN "
            "SELECT RAISE(ABORT, 'tm_player_bridge_runs is append-only'); END"
        )
    conn.commit()


def ensure_temp_hist_matches(conn: sqlite3.Connection) -> None:
    """Create ``temp.hist_matches`` for offline tests without touching prod v2 DDL."""
    from goalx_backend.data import results as rs_store

    col_defs = (
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "competition TEXT NOT NULL, season TEXT NOT NULL, "
        "match_date TEXT NOT NULL, home_team TEXT NOT NULL, away_team TEXT NOT NULL, "
        "fthg INTEGER, ftag INTEGER, ftr TEXT, "
        "psc_home REAL, psc_draw REAL, psc_away REAL, "
        "avgc_home REAL, avgc_draw REAL, avgc_away REAL, "
        "psh_home REAL, psh_draw REAL, psh_away REAL, "
        + ", ".join(
            f"{n} {t}"
            for n, t in (
                rs_store.HIST_EXTENDED_COLUMNS + rs_store.HIST_PERBOOK_AH_COLUMNS
            )
        )
    )
    conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS hist_matches ({col_defs})")
    conn.commit()


def apply_legacy_v80_for_cutover_test(conn: sqlite3.Connection) -> int:
    """Apply frozen legacy v80 ops schema solely for ``storage_cutover`` tests."""
    from goalx_backend import migrations

    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    last = 0
    for version, step in migrations.MIGRATIONS:
        if callable(step):
            step(conn)
        else:
            for stmt in step:
                conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) "
            "VALUES (?, '2026-12-20T00:00:00+00:00')",
            (version,),
        )
        last = version
    conn.commit()
    return last


def apply_legacy_research_for_cutover_test(conn: sqlite3.Connection) -> int:
    """Apply frozen legacy research schema solely for ``storage_cutover`` tests."""
    from goalx_backend import migrations

    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    last = 0
    for version, step in migrations.RESEARCH_MIGRATIONS:
        if callable(step):
            step(conn)
        else:
            for stmt in step:
                conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at) "
            "VALUES (?, '2026-12-20T00:00:00+00:00')",
            (version,),
        )
        last = version
    conn.commit()
    return last
