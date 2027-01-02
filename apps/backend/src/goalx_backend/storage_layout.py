"""
Five-domain physical storage layout and shared SQLite helpers (D-6).

Aligned with Ditto ADR 0024 — separates databases and directories by RPO:
- ``workstation/workstation.sqlite`` (RPO=0, ``synchronous=FULL``)
- ``reference/reference.sqlite`` (RPO=0, ``synchronous=FULL``)
- ``catalog/catalog.sqlite`` (rebuildable, ``synchronous=NORMAL``)
- ``lake/`` (CorpusStore immutable Bronze shards + Zstd Parquet + raw archives)
- ``runtime/`` (transient locks and alert cooldown state; never backed up)
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from urllib.parse import quote

from loguru import logger

from goalx_backend.errors import GoalxError

if TYPE_CHECKING:
    from goalx_backend.config import Settings

StorageDomain = Literal["workstation", "reference", "catalog"]
SynchronousMode = Literal["FULL", "NORMAL"]

ALL_STORAGE_DOMAINS: Final[tuple[StorageDomain, ...]] = (
    "workstation",
    "reference",
    "catalog",
)
CORE_BACKUP_DOMAINS: Final[tuple[StorageDomain, ...]] = (
    "workstation",
    "reference",
)

_DB_FILENAMES: Final[dict[StorageDomain, str]] = {
    "workstation": "workstation.sqlite",
    "reference": "reference.sqlite",
    "catalog": "catalog.sqlite",
}
_DEFAULT_STATE_ROOT: Final[Path] = Path("data")
_SQLITE_LOCK_TIMEOUT_SECONDS: Final[float] = 0.05
_SQLITE_BUSY_TIMEOUT_MS: Final[int] = 15_000


class UnsupportedHistoricalSchemaVersionError(GoalxError, RuntimeError):
    """Raised when an existing SQLite DB is at a retired pre-baseline version."""

    default_http_status = 500

    def __init__(self, *, current_version: int, required_version: int) -> None:
        self.current_version = current_version
        self.required_version = required_version
        super().__init__(
            f"Unsupported historical SQLite schema version ({current_version}); "
            f"required baseline version is v{required_version} "
            "(only fresh v0 or baseline+ versions may open; run migrate-storage-v2)"
        )


def synchronous_mode(domain: StorageDomain) -> SynchronousMode:
    """Return required SQLite ``PRAGMA synchronous`` durability mode for a domain."""
    if domain in CORE_BACKUP_DOMAINS:
        return "FULL"
    return "NORMAL"


def quote_ident(name: str) -> str:
    """Double-quote a SQLite identifier safely."""
    return '"' + name.replace('"', '""') + '"'


def remove_sqlite_artifacts(path: Path) -> None:
    """Remove a SQLite file and any accompanying WAL/SHM/journal sidecars."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        path.with_name(f"{path.name}{suffix}").unlink(missing_ok=True)


def readonly_sqlite_uri(path: str | Path) -> str:
    """Encode a filesystem path as a strict read-only SQLite ``file:`` URI."""
    resolved = Path(path).resolve()
    quoted = quote(resolved.as_posix(), safe="/:")
    return f"file:{quoted}?mode=ro"


def open_readonly_sqlite(
    path: Path, *, timeout_seconds: float = 30.0
) -> sqlite3.Connection:
    """Open an existing SQLite database strictly read-only via URI mode."""
    conn = sqlite3.connect(
        readonly_sqlite_uri(path),
        uri=True,
        check_same_thread=False,
        timeout=timeout_seconds,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA query_only=ON")
    except BaseException:
        conn.close()
        raise
    return conn


def _writable_sqlite_uri(path: Path) -> str:
    """Encode a filesystem path as a SQLite ``file:`` URI for ATTACH compatibility."""
    resolved = path.resolve(strict=False)
    quoted = quote(resolved.as_posix(), safe="/:")
    return f"file:{quoted}"


def open_domain_sqlite(
    domain: StorageDomain,
    db_path: str | Path,
    *,
    readonly: bool = False,
) -> sqlite3.Connection:
    """Open a five-domain SQLite connection with domain-appropriate durability."""
    resolved = Path(db_path)
    if readonly:
        conn = sqlite3.connect(
            readonly_sqlite_uri(resolved), uri=True, check_same_thread=False
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            conn.close()
            raise
        return conn
    resolved.parent.mkdir(parents=True, exist_ok=True)
    # Open writable v2 connections as file: URIs so peer ATTACH calls can use
    # strict ``?mode=ro`` URIs when needed without SQLite ignoring URI parameters.
    conn = sqlite3.connect(
        _writable_sqlite_uri(resolved), uri=True, check_same_thread=False
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
        _wal_attempts = 3
        for attempt in range(_wal_attempts):
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if "locked" not in msg and "busy" not in msg:
                    raise
                if attempt == _wal_attempts - 1:
                    logger.warning(
                        "域库 {} WAL 设置让位（并发首开）：{}", domain, resolved
                    )
                time.sleep(0.1)
        conn.execute(f"PRAGMA synchronous={synchronous_mode(domain)}")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        conn.close()
        raise
    return conn


def infer_domain_layout(
    db_path: str | Path,
) -> tuple[StorageDomain, StorageLayout] | None:
    """Infer ``(domain, StorageLayout)`` only for canonical v2 DB file paths."""
    resolved = Path(db_path).expanduser().resolve(strict=False)
    for domain, filename in _DB_FILENAMES.items():
        if resolved.name == filename and resolved.parent.name == domain:
            return domain, StorageLayout(state_root=resolved.parent.parent)
    return None


def _probe_flock_held(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
    finally:
        os.close(fd)


def _probe_sqlite_writer_lock(path: Path) -> bool:
    if not path.is_file():
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(path, timeout=_SQLITE_LOCK_TIMEOUT_SECONDS)
        conn.execute("PRAGMA busy_timeout=50")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        return "locked" in msg or "busy" in msg
    finally:
        if conn is not None:
            conn.close()


def probe_active_locks(
    layout: StorageLayout,
    sqlite_targets: Sequence[tuple[str, Path]],
    *,
    repo_root: Path | None = None,
) -> list[str]:
    """Probe runtime/scratch flock files and SQLite write locks without mutating."""
    held: list[str] = []
    lock_candidates: list[Path] = [
        layout.runtime_dir / "serve.lock",
        layout.runtime_dir / "watchdog.lock",
    ]
    if repo_root is not None:
        lock_candidates.extend(
            [
                repo_root / ".scratch" / "serve.lock",
                repo_root / ".scratch" / "watchdog.lock",
            ]
        )
    for lock_path in lock_candidates:
        if _probe_flock_held(lock_path):
            held.append(f"flock:{lock_path}")
    for label, db_path in sqlite_targets:
        if _probe_sqlite_writer_lock(db_path):
            held.append(f"sqlite_writer:{label}:{db_path}")
    return held


@dataclass(frozen=True, slots=True)
class StorageLayout:
    """Explicit physical paths for GoalX's five-domain storage layout."""

    state_root: Path
    lake_root: Path | None = None
    backup_dir: Path | None = None
    observations_dir: Path | None = None
    calibration_artifact_path: Path | None = None

    @property
    def workstation_dir(self) -> Path:
        """Directory holding RPO=0 user ledger and governance state."""
        return self.state_root / "workstation"

    @property
    def workstation_db_path(self) -> Path:
        """Path to ``workstation.sqlite`` (RPO=0, ``synchronous=FULL``)."""
        return self.workstation_dir / _DB_FILENAMES["workstation"]

    @property
    def reference_dir(self) -> Path:
        """Directory holding RPO=0 canonical identity, fixtures, and results."""
        return self.state_root / "reference"

    @property
    def reference_db_path(self) -> Path:
        """Path to ``reference.sqlite`` (RPO=0, ``synchronous=FULL``)."""
        return self.reference_dir / _DB_FILENAMES["reference"]

    @property
    def catalog_dir(self) -> Path:
        """Directory holding rebuildable catalog, watermarks, and research indices."""
        return self.state_root / "catalog"

    @property
    def catalog_db_path(self) -> Path:
        """Path to ``catalog.sqlite`` (rebuildable, ``synchronous=NORMAL``)."""
        return self.catalog_dir / _DB_FILENAMES["catalog"]

    @property
    def lake_dir(self) -> Path:
        """Directory holding the Parquet/Bronze corpus lake."""
        return (
            self.lake_root if self.lake_root is not None else self.state_root / "lake"
        )

    @property
    def runtime_dir(self) -> Path:
        """Directory holding transient runtime locks and cooldown state."""
        return self.state_root / "runtime"

    @property
    def resolved_backup_dir(self) -> Path:
        """Directory holding tiered GFS hot backup archives and receipts."""
        if self.backup_dir is not None:
            return self.backup_dir
        return self.state_root / "backups" / "workstation"

    def db_path(self, domain: StorageDomain) -> Path:
        """Return the SQLite file path for the named domain."""
        return self.state_root / domain / _DB_FILENAMES[domain]

    def db_relative_path(self, domain: StorageDomain) -> Path:
        """Return the state-root-relative SQLite path for the named domain."""
        return Path(domain) / _DB_FILENAMES[domain]

    def synchronous_mode(self, domain: StorageDomain) -> SynchronousMode:
        """Return the required durability mode for the named domain."""
        return synchronous_mode(domain)

    def ensure_dirs(self) -> None:
        """Create all five domain directories idempotently."""
        for directory in (
            self.workstation_dir,
            self.reference_dir,
            self.catalog_dir,
            self.lake_dir,
            self.runtime_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_settings(cls, settings: Settings) -> StorageLayout:
        """
        Build a ``StorageLayout`` from application settings.

        When ``state_root`` remains at its default value (``Path("data")``) and
        ``db_path`` or ``research_db_path`` already points at a canonical v2
        five-domain DB file, adopt the inferred five-domain root.
        """
        state_root = settings.state_root
        if state_root == _DEFAULT_STATE_ROOT:
            inferred = infer_domain_layout(settings.db_path) or infer_domain_layout(
                settings.research_db_path
            )
            if inferred is not None:
                state_root = inferred[1].state_root
        return cls(
            state_root=state_root,
            lake_root=settings.corpus_root,
            backup_dir=settings.backup_dir,
            observations_dir=settings.observations_dir,
            calibration_artifact_path=settings.calibration_artifact_path,
        )
