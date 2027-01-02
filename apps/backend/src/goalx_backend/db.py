"""SQLite 连接管理与迁移执行器（ADR 0003：单机 WAL + 外键）。"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    StorageDomain,
    StorageLayout,
    UnsupportedHistoricalSchemaVersionError,
    infer_domain_layout,
    open_domain_sqlite,
    quote_ident,
    readonly_sqlite_uri,
    synchronous_mode,
)
from goalx_backend.storage_schemas import (
    DOMAIN_SCHEMA_VERSIONS,
    init_storage_v2,
    migrate_catalog,
    migrate_combined_v2_test_db,
    migrate_reference,
    migrate_workstation,
    read_user_version,
)

__all__ = [
    "SQLITE_BUSY_TIMEOUT_MS",
    "UnsupportedHistoricalSchemaVersionError",
    "atomic",
    "connect",
    "connect_catalog",
    "connect_domain",
    "connect_reference",
    "connect_research",
    "connect_workstation",
    "current_version",
    "enrich_inferred_layout",
    "is_v2_domain_db_path",
    "migrate",
    "migrate_research",
    "open_checkpoint_sqlite",
    "read_revision",
    "readonly_sqlite_uri",
    "reference_db_path",
    "resolve_checkpoint_db_path",
    "table_exists",
    "table_sql",
    "trigger_sqls",
    "utc_now_iso",
    "verify_storage_ready",
]

SQLITE_BUSY_TIMEOUT_MS = 15_000
_VERIFIED_V2_LOCK = threading.Lock()
_VERIFIED_V2_DOMAINS: set[tuple[StorageDomain, Path, int, int, int, int]] = set()
_MAX_VERIFIED_V2_ENTRIES = 64


def utc_now_iso() -> str:
    """Current UTC time as a second-precision ISO-8601 string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _attached_schemas(conn: sqlite3.Connection) -> list[str]:
    return [
        str(row[1])
        for row in conn.execute("PRAGMA database_list").fetchall()
        if str(row[1]) != "temp"
    ]


def _v2_connection_domain(conn: sqlite3.Connection) -> StorageDomain | None:
    """Resolve the v2 domain of ``main`` from ``PRAGMA database_list``."""
    db_rows = conn.execute("PRAGMA database_list").fetchall()
    main_file = ""
    schemas: set[str] = set()
    for row in db_rows:
        name = str(row[1])
        if name == "temp":
            continue
        schemas.add(name)
        if name == "main":
            main_file = str(row[2] or "")
    if main_file:
        inferred = infer_domain_layout(main_file)
        if inferred is not None:
            return inferred[0]
    if "catalog" in schemas:
        return "workstation"
    if "reference" in schemas:
        return "catalog"
    return None


def _domain_cache_key(
    domain: StorageDomain, resolved: Path
) -> tuple[StorageDomain, Path, int, int, int, int]:
    st = resolved.stat()
    return (domain, resolved, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _peer_domains(primary: StorageDomain) -> tuple[StorageDomain, ...]:
    if primary == "workstation":
        return ("reference", "catalog")
    if primary == "catalog":
        return ("reference",)
    return ()


def enrich_inferred_layout(
    layout: StorageLayout, settings: Settings | None = None
) -> StorageLayout:
    """Attach configured corpus/backup paths when ``layout`` matches settings."""
    active = settings if settings is not None else get_settings()
    target_root = layout.state_root.expanduser().resolve(strict=False)
    configured_roots: set[Path] = set()
    if (inf_db := infer_domain_layout(active.db_path)) is not None:
        configured_roots.add(inf_db[1].state_root.expanduser().resolve(strict=False))
    if (inf_res := infer_domain_layout(active.research_db_path)) is not None:
        configured_roots.add(inf_res[1].state_root.expanduser().resolve(strict=False))
    # Only fall back to active.state_root when neither db_path nor research_db_path
    # already resolves to a canonical v2 root (ops_deploy omits GOALX_STATE_ROOT).
    if not configured_roots and active.storage_mode == "v2":
        configured_roots.add(active.state_root.expanduser().resolve(strict=False))
    if target_root in configured_roots:
        return StorageLayout(
            state_root=layout.state_root,
            lake_root=active.corpus_root,
            backup_dir=active.backup_dir,
            observations_dir=active.observations_dir,
            calibration_artifact_path=active.calibration_artifact_path,
        )
    return layout


def _connection_v2_layout(conn: sqlite3.Connection) -> StorageLayout | None:
    """Resolve enriched ``StorageLayout`` for the ``main`` DB of a v2 connection."""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "main":
            main_file = str(row[2] or "")
            if main_file:
                inferred = infer_domain_layout(main_file)
                if inferred is not None:
                    return enrich_inferred_layout(inferred[1])
            break
    return None


def _ensure_v2_domain_migrated(
    domain: StorageDomain,
    db_path: Path,
    *,
    layout: StorageLayout | None = None,
    skip_backup: bool = False,
) -> None:
    resolved = db_path.resolve(strict=False)
    with _VERIFIED_V2_LOCK:
        if resolved.is_file() and _domain_cache_key(domain, resolved) in (
            _VERIFIED_V2_DOMAINS
        ):
            return
        resolved_layout = layout
        if resolved_layout is None:
            inferred = infer_domain_layout(resolved)
            if inferred is not None:
                resolved_layout = enrich_inferred_layout(inferred[1])
        c = open_domain_sqlite(domain, resolved, readonly=False)
        try:
            if domain == "workstation":
                migrate_workstation(c, layout=resolved_layout, skip_backup=skip_backup)
            elif domain == "reference":
                migrate_reference(c, layout=resolved_layout, skip_backup=skip_backup)
            else:
                migrate_catalog(c, layout=resolved_layout, skip_backup=skip_backup)
        finally:
            c.close()
        if len(_VERIFIED_V2_DOMAINS) >= _MAX_VERIFIED_V2_ENTRIES:
            _VERIFIED_V2_DOMAINS.clear()
        _VERIFIED_V2_DOMAINS.add(_domain_cache_key(domain, resolved))


def _peer_is_at_target_version(domain: StorageDomain, db_path: Path) -> bool:
    if not db_path.is_file():
        return False
    conn = open_domain_sqlite(domain, db_path, readonly=True)
    try:
        return read_user_version(conn) == DOMAIN_SCHEMA_VERSIONS[domain]
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _ensure_v2_layout_ready(  # noqa: C901
    primary: StorageDomain,
    peers: tuple[StorageDomain, ...],
    layout: StorageLayout,
    *,
    writable_peers: bool = True,
) -> None:
    if primary == "workstation" and any(
        not layout.db_path(dom).is_file() for dom in ALL_STORAGE_DOMAINS
    ):
        with _VERIFIED_V2_LOCK:
            init_storage_v2(layout)
            if len(_VERIFIED_V2_DOMAINS) >= _MAX_VERIFIED_V2_ENTRIES:
                _VERIFIED_V2_DOMAINS.clear()
            for dom in ALL_STORAGE_DOMAINS:
                p = layout.db_path(dom).resolve(strict=False)
                _VERIFIED_V2_DOMAINS.add(_domain_cache_key(dom, p))
        return
    # Check if any domain needs 1 -> 2 upgrade so catalog migrates before workstation.
    need_v2_upgrade = False
    for dom in ALL_STORAGE_DOMAINS:
        p = layout.db_path(dom)
        if p.is_file() and not _peer_is_at_target_version(dom, p):
            need_v2_upgrade = True
            break
    if need_v2_upgrade:
        with _VERIFIED_V2_LOCK:
            init_storage_v2(layout)
            if len(_VERIFIED_V2_DOMAINS) >= _MAX_VERIFIED_V2_ENTRIES:
                _VERIFIED_V2_DOMAINS.clear()
            for dom in ALL_STORAGE_DOMAINS:
                p = layout.db_path(dom).resolve(strict=False)
                _VERIFIED_V2_DOMAINS.add(_domain_cache_key(dom, p))
        return
    _ensure_v2_domain_migrated(primary, layout.db_path(primary), layout=layout)
    for peer in peers:
        peer_path = layout.db_path(peer)
        if not writable_peers and _peer_is_at_target_version(peer, peer_path):
            continue
        _ensure_v2_domain_migrated(peer, peer_path, layout=layout)


def _connect_v2_attached(
    primary: StorageDomain,
    layout: StorageLayout,
    *,
    readonly: bool,
    writable_peers: bool = False,
) -> sqlite3.Connection:
    peers = _peer_domains(primary)
    primary_path = layout.db_path(primary)
    attach_peers_ro = readonly or (primary == "workstation" and not writable_peers)
    if not readonly:
        _ensure_v2_layout_ready(
            primary, peers, layout, writable_peers=not attach_peers_ro
        )
    conn = open_domain_sqlite(primary, primary_path, readonly=readonly)
    try:
        for peer in peers:
            peer_path = layout.db_path(peer)
            if attach_peers_ro:
                if not peer_path.is_file():
                    raise sqlite3.OperationalError(
                        f"missing v2 attached database: {peer_path}"
                    )
                attach_target = readonly_sqlite_uri(peer_path)
            else:
                attach_target = str(peer_path.resolve())
            conn.execute(f"ATTACH DATABASE ? AS {quote_ident(peer)}", (attach_target,))
            if not attach_peers_ro:
                conn.execute(
                    f"PRAGMA {quote_ident(peer)}.synchronous={synchronous_mode(peer)}"
                )
    except BaseException:
        conn.close()
        raise
    return conn


def connect(
    db_path: str | Path = "",
    *,
    readonly: bool = False,
    writable_peers: bool = False,
) -> sqlite3.Connection:
    """
    Open a goalx database connection with WAL and foreign keys on.

    v2 五域布局路径（``<state_root>/workstation/workstation.sqlite`` 等）自动按
    域 ``ATTACH`` 关联库；旧单库路径保持原行为。readonly 以 URI 模式打开。
    当 ``primary == 'workstation'`` 且非 readonly 时，默认以 ``?mode=ro`` 只读
    URI 挂载 ``reference`` 与 ``catalog``（仅显式跨域写入口传
    ``writable_peers=True``）。
    """
    if db_path:
        resolved = Path(db_path)
        inferred = infer_domain_layout(resolved)
    else:
        settings = get_settings()
        resolved = settings.db_path
        inferred = infer_domain_layout(resolved)
        if settings.storage_mode == "v2" and inferred is None:
            raise RuntimeError(
                f"GOALX_STORAGE_MODE=v2 requires a canonical v2 db_path, got {resolved}"
            )
    if inferred is not None:
        primary_domain, layout = inferred
        return _connect_v2_attached(
            primary_domain,
            enrich_inferred_layout(layout),
            readonly=readonly,
            writable_peers=writable_peers,
        )
    # check_same_thread=False：连接按请求/任务独占，ASGI 测试线程与
    # Prefect worker 都可能跨线程使用自己的连接（WAL 支持单写多读）。
    if readonly:
        uri = readonly_sqlite_uri(resolved)
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        try:
            conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA query_only=ON")
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            conn.close()
            raise
    else:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(resolved, check_same_thread=False)
        try:
            conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            conn.close()
            raise
    return conn


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    """表存在探测（覆盖 main 与已 ATTACH 域库，排除 temp）。"""
    hit = conn.execute(
        "SELECT 1 FROM pragma_table_list "
        "WHERE schema != 'temp' AND type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return hit is not None


def _apply_chain(
    conn: sqlite3.Connection,
    chain: tuple[tuple[int, Callable[[sqlite3.Connection], object]], ...],
) -> int:
    """Apply ``(version, fn)`` steps serially under ``BEGIN IMMEDIATE``."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    version = current_version(conn)
    for target, fn in chain:
        for attempt in range(5):
            try:
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" not in msg and "busy" not in msg) or attempt == 4:  # noqa: PLR2004
                    raise
                time.sleep(0.02 * (attempt + 1))
        try:
            row = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?", (target,)
            ).fetchone()
            if row is None:
                fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (target, utc_now_iso()),
                )
            conn.commit()
            version = max(version, target)
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    return version


def current_version(conn: sqlite3.Connection) -> int:
    """Latest applied schema version (0 on a fresh database)."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    applied = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
    )
    return int(applied.fetchone()["v"])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pure STRICT Schema v2 baseline/upgrade; return the resulting version."""
    v2_domain = _v2_connection_domain(conn)
    if v2_domain == "workstation":
        return migrate_workstation(conn, layout=_connection_v2_layout(conn))
    if v2_domain == "reference":
        return migrate_reference(conn, layout=_connection_v2_layout(conn))
    if v2_domain == "catalog":
        raise RuntimeError(
            "db.migrate() cannot run on v2 catalog.sqlite; use migrate_research()"
        )
    return migrate_combined_v2_test_db(conn)


def migrate_research(conn: sqlite3.Connection) -> int:
    """Initialize pure STRICT v2 catalog/combined schema on a connection."""
    v2_domain = _v2_connection_domain(conn)
    if v2_domain == "catalog":
        return migrate_catalog(conn, layout=_connection_v2_layout(conn))
    if v2_domain is not None:
        raise RuntimeError(f"db.migrate_research() cannot run on v2 {v2_domain}.sqlite")
    return migrate_combined_v2_test_db(conn)


def connect_research(
    db_path: str | Path = "", *, readonly: bool = False
) -> sqlite3.Connection:
    """
    打开研究库连接（WAL + 自动迁移，票 07②；支持 readonly=True）。

    v2 五域路径（``<state_root>/catalog/catalog.sqlite``）自动按 ``catalog`` 为主、
    ``reference`` 为只读/关联域 ``ATTACH``，使目录与人工裁决同连接可达。
    """
    if db_path:
        resolved = Path(db_path)
        inferred = infer_domain_layout(resolved)
    else:
        settings = get_settings()
        resolved = settings.research_db_path
        inferred = infer_domain_layout(resolved)
        if settings.storage_mode == "v2" and inferred is None:
            raise RuntimeError(
                "GOALX_STORAGE_MODE=v2 requires a canonical v2 research_db_path, "
                f"got {resolved}"
            )
    if inferred is not None:
        primary_domain, layout = inferred
        return _connect_v2_attached(
            primary_domain, enrich_inferred_layout(layout), readonly=readonly
        )
    if readonly:
        conn = sqlite3.connect(
            readonly_sqlite_uri(resolved), uri=True, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    _wal_attempts = 3
    for attempt in range(_wal_attempts):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError:
            if attempt == _wal_attempts - 1:
                logger.warning("研究库 WAL 设置让位（并发首开）：{}", resolved)
            time.sleep(0.1)
    conn.execute("PRAGMA foreign_keys=ON")
    migrate_research(conn)
    return conn


def connect_domain(
    domain: StorageDomain,
    db_path: str | Path,
    *,
    readonly: bool = False,
) -> sqlite3.Connection:
    """Open a five-domain SQLite connection with domain-appropriate durability."""
    return open_domain_sqlite(domain, db_path, readonly=readonly)


def connect_workstation(
    db_path: str | Path, *, readonly: bool = False
) -> sqlite3.Connection:
    """Open ``workstation.sqlite`` (RPO=0, ``synchronous=FULL``)."""
    return connect_domain("workstation", db_path, readonly=readonly)


def connect_reference(
    db_path: str | Path, *, readonly: bool = False
) -> sqlite3.Connection:
    """Open ``reference.sqlite`` (RPO=0, ``synchronous=FULL``)."""
    return connect_domain("reference", db_path, readonly=readonly)


def connect_catalog(
    db_path: str | Path, *, readonly: bool = False
) -> sqlite3.Connection:
    """Open ``catalog.sqlite`` (rebuildable, ``synchronous=NORMAL``)."""
    return connect_domain("catalog", db_path, readonly=readonly)


@contextmanager
def atomic(conn: sqlite3.Connection) -> Generator[None]:
    """Serialize read/write decisions and roll back the entire operation on failure."""
    nested = conn.in_transaction
    conn.execute("SAVEPOINT lifecycle" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if nested:
            conn.execute("ROLLBACK TO lifecycle")
            conn.execute("RELEASE lifecycle")
        else:
            conn.rollback()
        raise
    else:
        if nested:
            conn.execute("RELEASE lifecycle")
        else:
            conn.commit()


def table_sql(conn: sqlite3.Connection, name: str) -> str | None:
    """系统目录里的建表原文（覆盖 main 与已 ATTACH 域库，不存在=None）。"""
    for schema in _attached_schemas(conn):
        row = conn.execute(
            f"SELECT sql FROM {quote_ident(schema)}.sqlite_master "  # noqa: S608
            "WHERE type='table' AND name = ?",
            (name,),
        ).fetchone()
        if row is not None:
            return str(row[0])
    return None


def trigger_sqls(conn: sqlite3.Connection, names: tuple[str, ...]) -> dict[str, str]:
    """按名取触发器建文原文（覆盖 main 与已 ATTACH 域库）。"""
    originals: dict[str, str] = {}
    schemas = _attached_schemas(conn)
    for name in names:
        for schema in schemas:
            row = conn.execute(
                f"SELECT sql FROM {quote_ident(schema)}.sqlite_master "  # noqa: S608
                "WHERE type='trigger' AND name = ?",
                (name,),
            ).fetchone()
            if row is not None:
                originals[name] = str(row[0])
                break
    return originals


def read_revision(conn: sqlite3.Connection) -> int:
    """Detect external commits on the same connection across read and write phases."""
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def reference_db_path(
    conn: sqlite3.Connection,
    fallback_db_path: str | Path | None = None,
) -> Path | None:
    """Resolve attached v2 ``reference.sqlite`` path for watermark signatures."""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "reference" and row[2]:
            return Path(str(row[2]))
    if fallback_db_path is not None:
        inferred = infer_domain_layout(fallback_db_path)
        if inferred is not None:
            return inferred[1].reference_db_path
    return None


def verify_storage_ready(db_path: str | Path) -> int:
    """Verify single test DB or all three v2 domain DBs are readable and at v2."""
    inferred = infer_domain_layout(db_path)
    if get_settings().storage_mode == "v2" and inferred is None:
        raise RuntimeError(
            f"GOALX_STORAGE_MODE=v2 requires canonical v2 db_path, got {db_path}"
        )
    if inferred is not None:
        _dom, layout = inferred
        for dom in ALL_STORAGE_DOMAINS:
            target = layout.db_path(dom)
            expected = DOMAIN_SCHEMA_VERSIONS[dom]
            c = connect_domain(dom, target, readonly=True)
            try:
                uv = read_user_version(c)
                sv = current_version(c)
            finally:
                c.close()
            if uv != expected or sv != expected:
                raise RuntimeError(
                    f"{dom}.sqlite schema mismatch: "
                    f"user_version={uv} migrations={sv} expected={expected}"
                )
        return DOMAIN_SCHEMA_VERSIONS["workstation"]
    expected = DOMAIN_SCHEMA_VERSIONS["workstation"]
    conn = connect(db_path, readonly=True)
    try:
        uv = read_user_version(conn)
        sv = current_version(conn)
    finally:
        conn.close()
    if expected not in {uv, sv}:
        raise RuntimeError(
            f"schema 版本不一致: db={sv} user_version={uv} "
            f"deployed={expected}——先跑迁移"
        )
    return expected


def is_v2_domain_db_path(path: str | Path) -> bool:
    """Return True when ``path`` resolves to a canonical v2 domain SQLite file."""
    return infer_domain_layout(path) is not None


def resolve_checkpoint_db_path(
    corpus_root: Path, *, settings: Settings | None = None
) -> Path:
    """Resolve CorpusStore checkpoint SQLite path (v2 ``catalog.sqlite`` or legacy)."""
    active = settings if settings is not None else get_settings()
    if active.storage_mode == "legacy":
        return Path(corpus_root) / "checkpoint.db"
    if Path(corpus_root).expanduser().resolve(
        strict=False
    ) == active.corpus_root.expanduser().resolve(strict=False):
        inferred = infer_domain_layout(active.db_path)
        if inferred is not None:
            return inferred[1].catalog_db_path
    return Path(corpus_root) / "checkpoint.db"


def open_checkpoint_sqlite(checkpoint_path: Path) -> tuple[sqlite3.Connection, bool]:
    """Open checkpoint DB; returns ``(conn, is_v2_catalog)``."""
    inferred = infer_domain_layout(checkpoint_path)
    if inferred is not None and inferred[0] == "catalog":
        conn = connect_catalog(checkpoint_path, readonly=False)
        try:
            migrate_catalog(conn, layout=enrich_inferred_layout(inferred[1]))
        except BaseException:
            conn.close()
            raise
        return conn, True
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(checkpoint_path, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        for attempt in range(3):
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" not in msg and "busy" not in msg) or attempt == 2:  # noqa: PLR2004
                    raise
                time.sleep(0.1)
    except BaseException:
        conn.close()
        raise
    return conn, False
