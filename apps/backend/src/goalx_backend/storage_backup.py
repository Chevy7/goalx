"""
Tiered SQLite Online Backup API, SHA-256 manifest, GFS rotation & restore (D-6).

Aligned with Ditto ADR 0024:
- Daily ``core`` backup snapshots ``workstation.sqlite`` + ``reference.sqlite``
  (RPO=0) using SQLite Online Backup API (safe under concurrent WAL writers).
- Excludes rebuildable ``catalog.sqlite`` by default so restoring ``core`` never
  rolls back lake watermarks against live Parquet shards.
- Enforces skip-if-unchanged content dedup, pre-flight free-space circuit breaker,
  GFS retention (7 daily + 4 weekly), and hard directory cap (<=500 MiB).
- Restore verifies ``.sha256``, tar path safety, DB integrity, logical hashes,
  and active runtime/SQLite write locks fail-closed before modifying any target.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from loguru import logger

from goalx_backend.errors import GoalxError
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    CORE_BACKUP_DOMAINS,
    StorageDomain,
    StorageLayout,
    open_readonly_sqlite,
    probe_active_locks,
    quote_ident,
    remove_sqlite_artifacts,
)

BackupProfile = Literal["core", "full"]
AlertCallback = Callable[[str, str], object]
DiskUsageFn = Callable[[Path], Any]

LegacyBackupDb = Literal["legacy_ops", "legacy_research"]
ArchiveDbName = StorageDomain | LegacyBackupDb
ALL_BACKUP_DBS: Final[tuple[StorageDomain, ...]] = ALL_STORAGE_DOMAINS
DEFAULT_CORE_DBS: Final[tuple[StorageDomain, ...]] = CORE_BACKUP_DOMAINS
LEGACY_BACKUP_DBS: Final[tuple[LegacyBackupDb, ...]] = (
    "legacy_ops",
    "legacy_research",
)
DEFAULT_GFS_DAILY_KEEP: Final[int] = 7
DEFAULT_GFS_WEEKLY_KEEP: Final[int] = 4
DEFAULT_MAX_DIR_BYTES: Final[int] = 500 * 1024 * 1024  # 500 MiB
DEFAULT_MIN_FREE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_MIN_KEEP_ARCHIVES: Final[int] = 2

_MANIFEST_SCHEMA_VERSION: Final[int] = 1
_MICROSECOND_STAMP_LEN: Final[int] = 22
_RECEIPT_FILENAME: Final[str] = "latest-receipt.json"
_ARCHIVE_PREFIX: Final[str] = "goalx"
_ARCHIVE_RE: Final[re.Pattern[str]] = re.compile(
    rf"^{_ARCHIVE_PREFIX}-(?P<profile>core|full)"
    r"-(?P<stamp>\d{8}T\d{6}(?:\d{6})?Z)\.tar\.gz$"
)
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


class BackupError(GoalxError, RuntimeError):
    """Base fail-closed error for GoalX SQLite backup/restore operations."""

    default_http_status = 500


class BackupConfigError(BackupError):
    """Raised when backup DB selection or configuration is invalid."""


class BackupSpaceError(BackupError):
    """Raised when destination volume free space breaches the pre-flight breaker."""


class RestoreLockError(BackupError):
    """Raised when an active lock prevents safe workstation restore."""


class RestoreIntegrityError(BackupError):
    """Raised when archive checksum, path safety, or SQLite integrity fails."""


@dataclass(frozen=True, slots=True)
class SQLiteReport:
    """Integrity, file checksum, row counts, and logical hash for one SQLite file."""

    database_name: str
    integrity_check: str
    file_sha256: str
    size_bytes: int
    table_row_counts: dict[str, int]
    logical_sha256: str

    def to_dict(self) -> dict[str, object]:
        """Serialize report into a JSON-compatible dictionary."""
        return {
            "database_name": self.database_name,
            "integrity_check": self.integrity_check,
            "file_sha256": self.file_sha256,
            "size_bytes": self.size_bytes,
            "table_row_counts": dict(self.table_row_counts),
            "logical_sha256": self.logical_sha256,
        }


@dataclass(frozen=True, slots=True)
class BackupPolicy:
    """Retention and storage-budget guardrails for backups."""

    max_dir_bytes: int = DEFAULT_MAX_DIR_BYTES
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES
    gfs_daily_keep: int = DEFAULT_GFS_DAILY_KEEP
    gfs_weekly_keep: int = DEFAULT_GFS_WEEKLY_KEEP
    min_keep_archives: int = DEFAULT_MIN_KEEP_ARCHIVES


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _integrity_and_row_counts(conn: sqlite3.Connection) -> tuple[str, dict[str, int]]:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    integrity = "\n".join(str(r[0]) for r in rows)
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM pragma_table_list "
            "WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    for table in tables:
        quoted = quote_ident(table)
        row = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()  # noqa: S608
        counts[table] = int(row[0]) if row is not None else 0
    return integrity, counts


def _logical_sha256(conn: sqlite3.Connection) -> str:
    """Compute a deterministic hash of user schema, user_version, and ordered rows."""
    digest = hashlib.sha256()
    user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
    digest.update(f"user_version={user_ver}\n".encode())
    schema = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    digest.update(repr([tuple(r) for r in schema]).encode())
    user_tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM pragma_table_list "
            "WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    for kind, name, _tbl, _sql in schema:
        if kind != "table" or str(name) not in user_tables:
            continue
        quoted = quote_ident(str(name))
        cursor = conn.execute(f"SELECT * FROM {quoted} LIMIT 0")  # noqa: S608
        ordering = ", ".join(str(i + 1) for i in range(len(cursor.description)))
        col_names = [d[0] for d in cursor.description]
        digest.update(repr((name, col_names)).encode())
        for row in conn.execute(
            f"SELECT * FROM {quoted} ORDER BY {ordering}"  # noqa: S608
        ):
            digest.update(repr(tuple(row)).encode() + b"\n")
    return f"sha256:{digest.hexdigest()}"


def inspect_sqlite(database: Path) -> SQLiteReport:
    """Inspect a SQLite file read-only and verify ``PRAGMA integrity_check``."""
    resolved = database.expanduser().resolve(strict=False)
    if not resolved.is_file():
        raise BackupError(f"SQLite database does not exist: {resolved}")
    try:
        with closing(open_readonly_sqlite(resolved)) as conn:
            integrity, counts = _integrity_and_row_counts(conn)
            logical = _logical_sha256(conn)
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"SQLite inspection failed for {resolved}: {exc}") from exc
    if integrity != "ok":
        raise BackupError(f"SQLite integrity check failed for {resolved}: {integrity}")
    return SQLiteReport(
        database_name=resolved.name,
        integrity_check=integrity,
        file_sha256=_sha256_file(resolved),
        size_bytes=resolved.stat().st_size,
        table_row_counts=counts,
        logical_sha256=logical,
    )


def online_backup_sqlite(source: Path, destination: Path) -> SQLiteReport:
    """Create a transactionally consistent snapshot via SQLite Online Backup API."""
    src_path = source.expanduser().resolve(strict=False)
    dst_path = destination.expanduser().resolve(strict=False)
    if not src_path.is_file():
        raise BackupError(f"Source database does not exist: {src_path}")
    if src_path == dst_path:
        raise BackupError("Backup source and destination must differ")
    if dst_path.exists():
        raise BackupError(f"Backup destination already exists: {dst_path}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst_path.name}.", suffix=".partial", dir=dst_path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with (
            closing(open_readonly_sqlite(src_path)) as src_conn,
            closing(sqlite3.connect(tmp_path)) as dst_conn,
        ):
            src_integrity, _ = _integrity_and_row_counts(src_conn)
            if src_integrity != "ok":
                raise BackupError(
                    f"Source integrity check failed for {src_path}: {src_integrity}"
                )
            src_conn.backup(dst_conn)
            dst_conn.commit()
            dst_integrity, dst_counts = _integrity_and_row_counts(dst_conn)
            if dst_integrity != "ok":
                raise BackupError(
                    f"Snapshot integrity check failed for {dst_path}: {dst_integrity}"
                )
            logical = _logical_sha256(dst_conn)
        dst_path.hardlink_to(tmp_path)
        remove_sqlite_artifacts(tmp_path)
    except BackupError:
        remove_sqlite_artifacts(tmp_path)
        raise
    except (OSError, sqlite3.Error) as exc:
        remove_sqlite_artifacts(tmp_path)
        raise BackupError(f"Online backup failed for {src_path}: {exc}") from exc

    return SQLiteReport(
        database_name=dst_path.name,
        integrity_check=dst_integrity,
        file_sha256=_sha256_file(dst_path),
        size_bytes=dst_path.stat().st_size,
        table_row_counts=dst_counts,
        logical_sha256=logical,
    )


def resolve_enabled_dbs(
    profile: BackupProfile,
    *,
    dbs: Sequence[str] | None = None,
    env_enabled_dbs: str | None = None,
) -> tuple[StorageDomain, ...]:
    """Resolve and validate the ordered SQLite domain set for ``profile``."""
    raw_items: list[str]
    if dbs is not None:
        raw_items = [
            tok.strip().lower()
            for entry in dbs
            for tok in entry.split(",")
            if tok.strip()
        ]
    elif profile == "full":
        return ALL_BACKUP_DBS
    else:
        raw_env = (
            env_enabled_dbs
            if env_enabled_dbs is not None
            else os.getenv("GOALX_BACKUP_ENABLED_DBS", "")
        )
        raw_items = [tok.strip().lower() for tok in raw_env.split(",") if tok.strip()]
        if not raw_items:
            return DEFAULT_CORE_DBS

    if not raw_items:
        raise BackupConfigError("At least one database must be enabled for backup")
    allowed = set(ALL_BACKUP_DBS)
    unknown = [name for name in raw_items if name not in allowed]
    if unknown:
        raise BackupConfigError(
            f"Unknown backup database(s): {', '.join(unknown)} "
            f"(allowed: {', '.join(ALL_BACKUP_DBS)})"
        )
    selected = set(raw_items)
    return tuple(dom for dom in ALL_STORAGE_DOMAINS if dom in selected)


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _read_receipt(backup_dir: Path) -> dict[str, Any] | None:
    receipt_path = backup_dir / _RECEIPT_FILENAME
    if not receipt_path.is_file():
        return None
    try:
        loaded: object = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _notify_failure(
    on_failure_alert: AlertCallback | None, title: str, message: str
) -> None:
    if on_failure_alert is None:
        return
    try:
        on_failure_alert(title, message)
    except Exception as exc:
        logger.warning("Backup failure alert callback raised: {}", exc)


@contextmanager
def _backup_flock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupError(
                f"Another backup is already holding lock: {lock_path}"
            ) from exc
        yield
    finally:
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _parse_archive_stamp(stamp: str) -> datetime:
    fmt = (
        "%Y%m%dT%H%M%S%fZ" if len(stamp) == _MICROSECOND_STAMP_LEN else "%Y%m%dT%H%M%SZ"
    )
    return datetime.strptime(stamp, fmt).replace(tzinfo=UTC)


def _list_archives(
    backup_dir: Path, profile: BackupProfile | None = None
) -> list[tuple[datetime, Path]]:
    found: list[tuple[datetime, Path]] = []
    if not backup_dir.is_dir():
        return found
    for entry in backup_dir.iterdir():
        if not entry.is_file():
            continue
        match = _ARCHIVE_RE.match(entry.name)
        if match and (profile is None or match.group("profile") == profile):
            found.append((_parse_archive_stamp(match.group("stamp")), entry))
    found.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    return found


def _delete_archive_pair(archive_path: Path) -> None:
    archive_path.unlink(missing_ok=True)
    archive_path.with_name(f"{archive_path.name}.sha256").unlink(missing_ok=True)


def _pair_size(archive_path: Path) -> int:
    checksum = archive_path.with_name(f"{archive_path.name}.sha256")
    size = archive_path.stat().st_size if archive_path.is_file() else 0
    if checksum.is_file():
        size += checksum.stat().st_size
    return size


def _select_gfs_keep_names(
    archives: Sequence[tuple[datetime, Path]], policy: BackupPolicy
) -> set[str]:
    keep_names: set[str] = set()
    kept_days: set[str] = set()
    kept_weeks: set[str] = set()
    floor = max(1, policy.min_keep_archives)
    for idx, (stamp_dt, path) in enumerate(archives):
        day_key = stamp_dt.strftime("%Y%m%d")
        iso = stamp_dt.isocalendar()
        week_key = f"{iso.year}-W{iso.week:02d}"
        if idx == 0:
            keep_names.add(path.name)
            kept_days.add(day_key)
            kept_weeks.add(week_key)
            continue
        keep = False
        if len(kept_days) < policy.gfs_daily_keep and day_key not in kept_days:
            kept_days.add(day_key)
            keep = True
        if len(kept_weeks) < policy.gfs_weekly_keep and week_key not in kept_weeks:
            kept_weeks.add(week_key)
            keep = True
        if keep:
            keep_names.add(path.name)
    if len(keep_names) < floor:
        for _stamp_dt, path in archives:
            keep_names.add(path.name)
            if len(keep_names) >= floor:
                break
    return keep_names


def prune_backups(
    backup_dir: Path,
    profile: BackupProfile,
    policy: BackupPolicy,
) -> tuple[tuple[str, ...], int, int]:
    """Apply GFS retention (7 daily + 4 weekly) and hard directory byte cap."""
    archives = _list_archives(backup_dir, profile)
    keep_names = _select_gfs_keep_names(archives, policy)
    pruned: list[str] = []
    retained: list[Path] = []
    for _dt, path in archives:
        if path.name in keep_names:
            retained.append(path)
        else:
            _delete_archive_pair(path)
            pruned.append(path.name)

    # Measure total across ALL profiles in backup_dir for the hard directory cap.
    all_bytes = sum(_pair_size(p) for _dt, p in _list_archives(backup_dir, None))
    floor = max(1, policy.min_keep_archives)
    while all_bytes > policy.max_dir_bytes and len(retained) > floor:
        oldest = retained.pop()
        all_bytes -= _pair_size(oldest)
        _delete_archive_pair(oldest)
        pruned.append(oldest.name)

    return tuple(pruned), len(retained), all_bytes


def _existing_anchor_dir(path: Path) -> Path:
    probe = path.expanduser().resolve(strict=False)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def check_backup_volume_isolation(
    state_root: Path, backup_dir: Path
) -> dict[str, object]:
    """Check whether backup destination resides on a distinct filesystem volume."""
    src_anchor = _existing_anchor_dir(state_root)
    dst_anchor = _existing_anchor_dir(backup_dir)
    src_dev = src_anchor.stat().st_dev
    dst_dev = dst_anchor.stat().st_dev
    isolated = src_dev != dst_dev
    return {
        "status": "ok" if isolated else "warn",
        "reason": None if isolated else "same_volume_backup_risk",
        "state_root": str(state_root),
        "backup_dir": str(backup_dir),
        "state_root_dev": src_dev,
        "backup_dir_dev": dst_dev,
    }


type _CachedObservationMap = dict[tuple[str, int], tuple[str, str]]
type _PrevObservationByRel = dict[str, tuple[int, str, str]]


def _atomic_copy_artifact(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _manifest_artifacts_valid(manifest_obj: dict[str, Any]) -> bool:
    artifacts = manifest_obj.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        return True
    if not all(isinstance(item, dict) for item in artifacts):
        return False
    digest = hashlib.sha256()
    ordered = sorted(
        artifacts,
        key=lambda e: (str(e.get("kind", "")), str(e.get("relative_path", ""))),
    )
    for item in ordered:
        digest.update(
            f"{item.get('kind')}:{item.get('relative_path')}:{item.get('file_sha256')}\n".encode()
        )
    return f"sha256:{digest.hexdigest()}" == str(
        manifest_obj.get("artifacts_sha256", "")
    )


def _read_verified_archive_manifest(archive_path: Path) -> dict[str, Any] | None:
    """Read ``manifest.json`` from a sidecar-verified archive without DB extraction."""
    try:
        _verify_sidecar_checksum(archive_path)
        with tarfile.open(archive_path, "r:gz") as tf:
            member = tf.getmember("manifest.json")
            is_regular = member.isfile() and not (
                member.issym() or member.islnk() or member.isdev() or member.isfifo()
            )
            extracted = tf.extractfile(member) if is_regular else None
            manifest_obj: object = (
                json.loads(extracted.read().decode("utf-8"))
                if extracted is not None
                else None
            )
    except (
        RestoreIntegrityError,
        KeyError,
        tarfile.TarError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return None
    if (
        not isinstance(manifest_obj, dict)
        or manifest_obj.get("schema_version") != _MANIFEST_SCHEMA_VERSION
        or not _manifest_artifacts_valid(manifest_obj)
    ):
        return None
    return manifest_obj


def _candidate_manifest_archives(resolved_dir: Path) -> list[Path]:
    candidates: list[Path] = []
    seen_paths: set[Path] = set()
    prev = _read_receipt(resolved_dir)
    raw_archive = prev.get("archive_path") if prev is not None else None
    if isinstance(raw_archive, str) and (rec_path := Path(raw_archive)).is_file():
        seen_paths.add(rec_path.resolve(strict=False))
        candidates.append(rec_path)
    for _dt, path in _list_archives(resolved_dir):
        resolved_cand = path.resolve(strict=False)
        if resolved_cand not in seen_paths:
            seen_paths.add(resolved_cand)
            candidates.append(path)
    return candidates


def _is_valid_sha256_tag(value: str) -> bool:
    return value.startswith("sha256:") and bool(
        _SHA256_RE.match(value.removeprefix("sha256:"))
    )


def _parse_cached_obs_entry(
    item: object, resolved_dir: Path, resolved_root: Path
) -> tuple[str, int, str, str] | None:
    if not isinstance(item, dict) or item.get("kind") != "observations":
        return None
    rel = item.get("relative_path")
    bpath = item.get("backup_path")
    size = item.get("size_bytes")
    sha = item.get("file_sha256")
    if not (
        isinstance(rel, str)
        and isinstance(bpath, str)
        and isinstance(size, int)
        and not isinstance(size, bool)
        and isinstance(sha, str)
    ):
        return None
    if not (rel and bpath and size >= 0 and _is_valid_sha256_tag(sha)):
        return None
    if not (resolved_dir / bpath).resolve(strict=False).is_relative_to(resolved_root):
        return None
    return rel, size, sha, bpath


def _load_cached_observation_manifest(
    resolved_dir: Path,
) -> tuple[_CachedObservationMap, _PrevObservationByRel]:
    """Build verified ``(relative_path, size_bytes) -> (sha256, backup_path)`` index."""
    resolved_root = resolved_dir.resolve(strict=False)
    for archive_path in _candidate_manifest_archives(resolved_dir):
        manifest = _read_verified_archive_manifest(archive_path)
        if manifest is None:
            continue
        raw_artifacts = manifest.get("artifacts")
        if not isinstance(raw_artifacts, list):
            return {}, {}
        cached: _CachedObservationMap = {}
        prev_by_rel: _PrevObservationByRel = {}
        for item in raw_artifacts:
            parsed = _parse_cached_obs_entry(item, resolved_dir, resolved_root)
            if parsed is not None:
                rel, size, sha, bpath = parsed
                cached[(rel, size)] = (sha, bpath)
                prev_by_rel[rel] = (size, sha, bpath)
        return cached, prev_by_rel
    return {}, {}


def _sync_observation_artifact(
    src: Path,
    resolved_dir: Path,
    *,
    rel_path: str,
    cached: _CachedObservationMap,
    prev_by_rel: _PrevObservationByRel,
) -> tuple[dict[str, object], bool]:
    """Incrementally mirror one observation file, skipping re-hash when unchanged."""
    src_stat = src.stat()
    hit = cached.get((rel_path, src_stat.st_size))
    if hit is not None:
        cached_sha, cached_rel_backup = hit
        cached_dst = resolved_dir / cached_rel_backup
        if cached_dst.is_file() and cached_dst.stat().st_size == src_stat.st_size:
            return (
                {
                    "kind": "observations",
                    "relative_path": rel_path,
                    "backup_path": cached_rel_backup,
                    "size_bytes": src_stat.st_size,
                    "file_sha256": cached_sha,
                },
                False,
            )

    src_sha = _sha256_file(src)
    rel_backup = (Path("artifacts") / "observations" / rel_path).as_posix()
    dst = resolved_dir / rel_backup
    if dst.is_file():
        dst_sha = _sha256_file(dst)
        if dst_sha == src_sha:
            return (
                {
                    "kind": "observations",
                    "relative_path": rel_path,
                    "backup_path": rel_backup,
                    "size_bytes": src_stat.st_size,
                    "file_sha256": src_sha,
                },
                False,
            )
        prev_entry = prev_by_rel.get(rel_path)
        corrupt_base_mirror = (
            prev_entry is not None
            and prev_entry[1] == src_sha
            and prev_entry[2] == rel_backup
        )
        if not corrupt_base_mirror:
            sha_prefix = src_sha.removeprefix("sha256:")[:16]
            rel_backup = (
                Path("artifacts") / "observations_versions" / sha_prefix / rel_path
            ).as_posix()
            dst = resolved_dir / rel_backup
            if dst.is_file() and _sha256_file(dst) == src_sha:
                return (
                    {
                        "kind": "observations",
                        "relative_path": rel_path,
                        "backup_path": rel_backup,
                        "size_bytes": src_stat.st_size,
                        "file_sha256": src_sha,
                    },
                    False,
                )

    _atomic_copy_artifact(src, dst)
    return (
        {
            "kind": "observations",
            "relative_path": rel_path,
            "backup_path": rel_backup,
            "size_bytes": src_stat.st_size,
            "file_sha256": src_sha,
        },
        True,
    )


def _sync_one_artifact(
    src: Path, dst: Path, *, kind: str, rel_path: str
) -> tuple[dict[str, object], bool]:
    """Copy immutable artifact into backup dir only when absent or changed."""
    src_stat = src.stat()
    src_sha = _sha256_file(src)
    backup_rel = (Path("artifacts") / kind / rel_path).as_posix()
    if (
        dst.is_file()
        and dst.stat().st_size == src_stat.st_size
        and _sha256_file(dst) == src_sha
    ):
        return (
            {
                "kind": kind,
                "relative_path": rel_path,
                "backup_path": backup_rel,
                "size_bytes": src_stat.st_size,
                "file_sha256": src_sha,
            },
            False,
        )
    _atomic_copy_artifact(src, dst)
    return (
        {
            "kind": kind,
            "relative_path": rel_path,
            "backup_path": backup_rel,
            "size_bytes": src_stat.st_size,
            "file_sha256": src_sha,
        },
        True,
    )


def _sync_immutable_artifacts(
    layout: StorageLayout, resolved_dir: Path
) -> tuple[list[dict[str, object]], int, int, str]:
    """Incrementally mirror observation originals and signed calibration artifact."""
    entries: list[dict[str, object]] = []
    copied_n = 0
    skipped_n = 0
    obs_dir = layout.observations_dir
    if obs_dir is not None and obs_dir.is_dir():
        cached_obs, prev_obs_by_rel = _load_cached_observation_manifest(resolved_dir)
        obs_root = obs_dir.resolve()
        for src in sorted(p for p in obs_root.rglob("*") if p.is_file()):
            rel = src.relative_to(obs_root).as_posix()
            entry, was_copied = _sync_observation_artifact(
                src,
                resolved_dir,
                rel_path=rel,
                cached=cached_obs,
                prev_by_rel=prev_obs_by_rel,
            )
            entries.append(entry)
            if was_copied:
                copied_n += 1
            else:
                skipped_n += 1
    cal_path = layout.calibration_artifact_path
    if cal_path is not None and cal_path.is_file():
        cal_src = cal_path.resolve()
        cal_sha = _sha256_file(cal_src)
        rel = f"{cal_sha.removeprefix('sha256:')[:16]}-{cal_src.name}"
        dst = resolved_dir / "artifacts" / "calibration" / rel
        entry, was_copied = _sync_one_artifact(
            cal_src, dst, kind="calibration", rel_path=rel
        )
        entries.append(entry)
        if was_copied:
            copied_n += 1
        else:
            skipped_n += 1
    digest = hashlib.sha256()
    for item in sorted(
        entries, key=lambda e: (str(e["kind"]), str(e["relative_path"]))
    ):
        digest.update(
            f"{item['kind']}:{item['relative_path']}:{item['file_sha256']}\n".encode()
        )
    artifacts_sha = f"sha256:{digest.hexdigest()}" if entries else ""
    return entries, copied_n, skipped_n, artifacts_sha


def _combined_logical_hash(entries: Sequence[tuple[str, str]]) -> str:
    digest = hashlib.sha256()
    for name, logical_sha256 in sorted(entries):
        digest.update(f"{name}:{logical_sha256}\n".encode())
    return f"sha256:{digest.hexdigest()}"


def _write_sha256_sidecar(archive_path: Path) -> str:
    digest = _sha256_file(archive_path)
    hex_val = digest.removeprefix("sha256:")
    checksum_path = archive_path.with_name(f"{archive_path.name}.sha256")
    tmp = checksum_path.with_name(f".{checksum_path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(f"{hex_val}  {archive_path.name}\n", encoding="utf-8")
        tmp.replace(checksum_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return digest


def _failed_receipt(
    *,
    profile: BackupProfile,
    included_dbs: tuple[str, ...],
    error: str,
    started: float,
    now_iso: str,
    free_bytes: int = 0,
) -> dict[str, object]:
    return {
        "status": "failed",
        "profile": profile,
        "included_dbs": list(included_dbs),
        "archive_path": None,
        "checksum_path": None,
        "compression": "gzip",
        "raw_bytes": 0,
        "compressed_bytes": 0,
        "combined_logical_sha256": "",
        "archive_sha256": None,
        "skipped_unchanged": False,
        "pruned_archives": [],
        "retained_archives": 0,
        "dir_total_bytes": 0,
        "free_bytes_before": free_bytes,
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
        "created_at": now_iso,
        "checked_at": now_iso,
        "error": error,
    }


def _check_free_space(
    resolved_dir: Path,
    estimated_bytes: int,
    policy: BackupPolicy,
    disk_usage_fn: DiskUsageFn,
) -> int:
    free_bytes = int(disk_usage_fn(resolved_dir).free)
    required_free = max(policy.min_free_bytes, estimated_bytes * 2)
    if free_bytes < required_free:
        raise BackupSpaceError(
            f"WORKSTATION_BACKUP_LOW_DISK_SPACE: free={free_bytes} "
            f"required={required_free}"
        )
    return free_bytes


def _try_skip_unchanged(
    resolved_dir: Path,
    receipt_path: Path,
    *,
    profile: BackupProfile,
    enabled_dbs: tuple[str, ...],
    combined_hash: str,
    now_iso: str,
    started: float,
) -> dict[str, object] | None:
    prev = _read_receipt(resolved_dir)
    if prev is None:
        return None
    if (
        prev.get("status") not in {"completed", "skipped_unchanged"}
        or prev.get("profile") != profile
        or prev.get("included_dbs") != list(enabled_dbs)
        or prev.get("combined_logical_sha256") != combined_hash
    ):
        return None
    prev_archive_str = prev.get("archive_path")
    prev_checksum_str = prev.get("checksum_path")
    if not (
        isinstance(prev_archive_str, str)
        and isinstance(prev_checksum_str, str)
        and Path(prev_archive_str).is_file()
        and Path(prev_checksum_str).is_file()
    ):
        return None
    updated = dict(prev)
    updated["status"] = "skipped_unchanged"
    updated["skipped_unchanged"] = True
    updated["checked_at"] = now_iso
    updated["duration_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    _atomic_write_json(receipt_path, updated)
    return updated


@dataclass(frozen=True, slots=True)
class _BackupContext:
    layout: StorageLayout
    resolved_dir: Path
    receipt_path: Path
    profile: BackupProfile
    enabled_dbs: tuple[StorageDomain, ...]
    policy: BackupPolicy
    force: bool
    disk_usage_fn: DiskUsageFn
    now: datetime
    now_iso: str
    started: float


def _run_staged_backup(ctx: _BackupContext) -> dict[str, object]:
    estimated_raw = sum(
        ctx.layout.db_path(dom).stat().st_size for dom in ctx.enabled_dbs
    )
    free_bytes = _check_free_space(
        ctx.resolved_dir, estimated_raw, ctx.policy, ctx.disk_usage_fn
    )
    with tempfile.TemporaryDirectory(
        prefix=".goalx-backup-stage-", dir=ctx.resolved_dir
    ) as stage_str:
        stage_dir = Path(stage_str)
        db_entries: list[dict[str, object]] = []
        logical_pairs: list[tuple[str, str]] = []
        staged_files: list[tuple[str, Path]] = []
        raw_bytes = 0
        for dom in ctx.enabled_dbs:
            member_name = f"dbs/{dom}.sqlite"
            staged_file = stage_dir / f"{dom}.sqlite"
            report = online_backup_sqlite(ctx.layout.db_path(dom), staged_file)
            raw_bytes += report.size_bytes
            logical_pairs.append((dom, report.logical_sha256))
            staged_files.append((member_name, staged_file))
            db_entries.append(
                {
                    "name": dom,
                    "relative_path": ctx.layout.db_relative_path(dom).as_posix(),
                    "archive_member": member_name,
                    "raw_bytes": report.size_bytes,
                    "file_sha256": report.file_sha256,
                    "logical_sha256": report.logical_sha256,
                    "integrity_check": report.integrity_check,
                    "table_row_counts": report.table_row_counts,
                }
            )
        artifact_entries, artifacts_copied, artifacts_skipped, artifacts_sha = (
            _sync_immutable_artifacts(ctx.layout, ctx.resolved_dir)
        )
        if artifacts_sha:
            logical_pairs.append(("artifacts", artifacts_sha))
        combined_hash = _combined_logical_hash(logical_pairs)
        if not ctx.force:
            skipped = _try_skip_unchanged(
                ctx.resolved_dir,
                ctx.receipt_path,
                profile=ctx.profile,
                enabled_dbs=ctx.enabled_dbs,
                combined_hash=combined_hash,
                now_iso=ctx.now_iso,
                started=ctx.started,
            )
            if skipped is not None:
                skipped["artifacts_copied"] = artifacts_copied
                skipped["artifacts_skipped"] = artifacts_skipped
                skipped["artifacts_count"] = len(artifact_entries)
                return skipped

        free_bytes = _check_free_space(
            ctx.resolved_dir, raw_bytes, ctx.policy, ctx.disk_usage_fn
        )
        stamp = ctx.now.strftime("%Y%m%dT%H%M%S%fZ")
        archive_path = (
            ctx.resolved_dir / f"{_ARCHIVE_PREFIX}-{ctx.profile}-{stamp}.tar.gz"
        )
        tmp_archive = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.tmp")
        manifest_path = stage_dir / "manifest.json"
        manifest_payload: dict[str, object] = {
            "schema_version": _MANIFEST_SCHEMA_VERSION,
            "profile": ctx.profile,
            "created_at": ctx.now_iso,
            "included_dbs": list(ctx.enabled_dbs),
            "combined_logical_sha256": combined_hash,
            "databases": db_entries,
        }
        if artifact_entries:
            manifest_payload["artifacts"] = artifact_entries
            manifest_payload["artifacts_sha256"] = artifacts_sha
        manifest_path.write_text(
            json.dumps(
                manifest_payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        try:
            with tarfile.open(tmp_archive, "w:gz") as tf:
                tf.add(manifest_path, arcname="manifest.json")
                for member_name, file_path in staged_files:
                    tf.add(file_path, arcname=member_name)
            tmp_archive.replace(archive_path)
        except BaseException:
            tmp_archive.unlink(missing_ok=True)
            raise

        archive_sha256 = _write_sha256_sidecar(archive_path)
        pruned, retained_count, dir_total_bytes = prune_backups(
            ctx.resolved_dir, ctx.profile, ctx.policy
        )
        receipt: dict[str, object] = {
            "status": "completed",
            "profile": ctx.profile,
            "included_dbs": list(ctx.enabled_dbs),
            "archive_path": str(archive_path),
            "checksum_path": str(archive_path.with_name(f"{archive_path.name}.sha256")),
            "compression": "gzip",
            "raw_bytes": raw_bytes,
            "compressed_bytes": archive_path.stat().st_size,
            "combined_logical_sha256": combined_hash,
            "archive_sha256": archive_sha256,
            "skipped_unchanged": False,
            "pruned_archives": list(pruned),
            "retained_archives": retained_count,
            "dir_total_bytes": dir_total_bytes,
            "free_bytes_before": free_bytes,
            "artifacts_count": len(artifact_entries),
            "artifacts_copied": artifacts_copied,
            "artifacts_skipped": artifacts_skipped,
            "artifacts_sha256": artifacts_sha or None,
            "duration_ms": round((time.perf_counter() - ctx.started) * 1000.0, 2),
            "created_at": ctx.now_iso,
            "checked_at": ctx.now_iso,
            "error": None,
        }
        _atomic_write_json(ctx.receipt_path, receipt)
        return receipt


def backup_workstation(  # noqa: PLR0913 - explicit testable seams
    layout: StorageLayout,
    *,
    profile: BackupProfile = "core",
    dbs: Sequence[str] | None = None,
    env_enabled_dbs: str | None = None,
    backup_dir: Path | None = None,
    policy: BackupPolicy | None = None,
    force: bool = False,
    disk_usage_fn: DiskUsageFn | None = None,
    on_failure_alert: AlertCallback | None = None,
) -> dict[str, object]:
    """Run an online hot backup with SHA-256 manifest, dedup, and GFS retention."""
    started = time.perf_counter()
    now = _utc_now()
    now_iso = now.isoformat(timespec="seconds")
    resolved_disk_usage = (
        disk_usage_fn if disk_usage_fn is not None else shutil.disk_usage
    )
    resolved_dir = (
        backup_dir.expanduser().resolve(strict=False)
        if backup_dir is not None
        else layout.resolved_backup_dir.expanduser().resolve(strict=False)
    )
    resolved_policy = policy if policy is not None else BackupPolicy()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = resolved_dir / _RECEIPT_FILENAME

    with _backup_flock(layout.runtime_dir / ".backup.lock"):
        enabled_dbs: tuple[StorageDomain, ...] = ()
        try:
            enabled_dbs = resolve_enabled_dbs(
                profile, dbs=dbs, env_enabled_dbs=env_enabled_dbs
            )
            missing = [dom for dom in enabled_dbs if not layout.db_path(dom).is_file()]
            if missing:
                raise BackupError(
                    f"Required backup database(s) missing: {', '.join(missing)}"
                )
            ctx = _BackupContext(
                layout=layout,
                resolved_dir=resolved_dir,
                receipt_path=receipt_path,
                profile=profile,
                enabled_dbs=enabled_dbs,
                policy=resolved_policy,
                force=force,
                disk_usage_fn=resolved_disk_usage,
                now=now,
                now_iso=now_iso,
                started=started,
            )
            return _run_staged_backup(ctx)
        except BackupError as exc:
            alert_key = (
                "backup_config_error"
                if isinstance(exc, BackupConfigError)
                else "backup_failed"
            )
            receipt = _failed_receipt(
                profile=profile,
                included_dbs=enabled_dbs,
                error=str(exc),
                started=started,
                now_iso=now_iso,
            )
            # Do not overwrite a healthy latest receipt on a CLI config typo.
            if not isinstance(exc, BackupConfigError):
                _atomic_write_json(receipt_path, receipt)
            _notify_failure(on_failure_alert, alert_key, str(exc))
            raise


def _stage_and_archive_sources(  # noqa: PLR0913 - mirrors _BackupContext fields
    targets: Sequence[tuple[str, Path]],
    *,
    resolved_dir: Path,
    receipt_path: Path,
    profile: BackupProfile,
    policy: BackupPolicy,
    force: bool,
    disk_usage_fn: DiskUsageFn,
    now: datetime,
    now_iso: str,
    started: float,
) -> dict[str, object]:
    enabled_names = tuple(name for name, _ in targets)
    estimated_raw = sum(path.stat().st_size for _, path in targets)
    free_bytes = _check_free_space(resolved_dir, estimated_raw, policy, disk_usage_fn)
    with tempfile.TemporaryDirectory(
        prefix=".goalx-backup-stage-", dir=resolved_dir
    ) as stage_str:
        stage_dir = Path(stage_str)
        db_entries: list[dict[str, object]] = []
        logical_pairs: list[tuple[str, str]] = []
        staged_files: list[tuple[str, Path]] = []
        raw_bytes = 0
        for name, src_path in targets:
            member_name = f"dbs/{name}.sqlite"
            staged_file = stage_dir / f"{name}.sqlite"
            report = online_backup_sqlite(src_path, staged_file)
            raw_bytes += report.size_bytes
            logical_pairs.append((name, report.logical_sha256))
            staged_files.append((member_name, staged_file))
            db_entries.append(
                {
                    "name": name,
                    "relative_path": src_path.name,
                    "archive_member": member_name,
                    "raw_bytes": report.size_bytes,
                    "file_sha256": report.file_sha256,
                    "logical_sha256": report.logical_sha256,
                    "integrity_check": report.integrity_check,
                    "table_row_counts": report.table_row_counts,
                }
            )
        combined_hash = _combined_logical_hash(logical_pairs)
        if not force:
            skipped = _try_skip_unchanged(
                resolved_dir,
                receipt_path,
                profile=profile,
                enabled_dbs=enabled_names,
                combined_hash=combined_hash,
                now_iso=now_iso,
                started=started,
            )
            if skipped is not None:
                return skipped

        free_bytes = _check_free_space(resolved_dir, raw_bytes, policy, disk_usage_fn)
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        archive_path = resolved_dir / f"{_ARCHIVE_PREFIX}-{profile}-{stamp}.tar.gz"
        tmp_archive = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.tmp")
        manifest_path = stage_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": _MANIFEST_SCHEMA_VERSION,
                    "profile": profile,
                    "created_at": now_iso,
                    "included_dbs": list(enabled_names),
                    "combined_logical_sha256": combined_hash,
                    "databases": db_entries,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        try:
            with tarfile.open(tmp_archive, "w:gz") as tf:
                tf.add(manifest_path, arcname="manifest.json")
                for member_name, file_path in staged_files:
                    tf.add(file_path, arcname=member_name)
            tmp_archive.replace(archive_path)
        except BaseException:
            tmp_archive.unlink(missing_ok=True)
            raise

        archive_sha256 = _write_sha256_sidecar(archive_path)
        pruned, retained_count, dir_total_bytes = prune_backups(
            resolved_dir, profile, policy
        )
        receipt: dict[str, object] = {
            "status": "completed",
            "profile": profile,
            "included_dbs": list(enabled_names),
            "archive_path": str(archive_path),
            "checksum_path": str(archive_path.with_name(f"{archive_path.name}.sha256")),
            "compression": "gzip",
            "raw_bytes": raw_bytes,
            "compressed_bytes": archive_path.stat().st_size,
            "combined_logical_sha256": combined_hash,
            "archive_sha256": archive_sha256,
            "skipped_unchanged": False,
            "pruned_archives": list(pruned),
            "retained_archives": retained_count,
            "dir_total_bytes": dir_total_bytes,
            "free_bytes_before": free_bytes,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "created_at": now_iso,
            "checked_at": now_iso,
            "error": None,
        }
        _atomic_write_json(receipt_path, receipt)
        return receipt


def backup_legacy_active_dbs(  # noqa: PLR0913 - explicit testable seams
    ops_db_path: Path,
    research_db_path: Path | None,
    *,
    backup_dir: Path,
    lock_path: Path,
    policy: BackupPolicy | None = None,
    force: bool = False,
    disk_usage_fn: DiskUsageFn | None = None,
    on_failure_alert: AlertCallback | None = None,
) -> dict[str, object]:
    """Snapshot active legacy ``goalx.db`` (+ research DB) via Online Backup API."""
    started = time.perf_counter()
    now = _utc_now()
    now_iso = now.isoformat(timespec="seconds")
    resolved_disk_usage = (
        disk_usage_fn if disk_usage_fn is not None else shutil.disk_usage
    )
    resolved_dir = backup_dir.expanduser().resolve(strict=False)
    resolved_policy = policy if policy is not None else BackupPolicy()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = resolved_dir / _RECEIPT_FILENAME

    with _backup_flock(lock_path):
        targets: list[tuple[str, Path]] = []
        try:
            if not ops_db_path.is_file():
                raise BackupError(
                    f"Required active legacy database missing: {ops_db_path}"
                )
            targets.append(("legacy_ops", ops_db_path))
            if research_db_path is not None and research_db_path.is_file():
                targets.append(("legacy_research", research_db_path))
            return _stage_and_archive_sources(
                targets,
                resolved_dir=resolved_dir,
                receipt_path=receipt_path,
                profile="core",
                policy=resolved_policy,
                force=force,
                disk_usage_fn=resolved_disk_usage,
                now=now,
                now_iso=now_iso,
                started=started,
            )
        except BackupError as exc:
            receipt = _failed_receipt(
                profile="core",
                included_dbs=tuple(name for name, _ in targets),
                error=str(exc),
                started=started,
                now_iso=now_iso,
            )
            _atomic_write_json(receipt_path, receipt)
            _notify_failure(on_failure_alert, "backup_failed", str(exc))
            raise


def _verify_sidecar_checksum(archive_path: Path) -> str:
    checksum_path = archive_path.with_name(f"{archive_path.name}.sha256")
    if not checksum_path.is_file():
        raise RestoreIntegrityError(f"Missing checksum sidecar: {checksum_path}")
    text = checksum_path.read_text(encoding="utf-8").strip()
    parts = text.split()
    if not parts or not _SHA256_RE.match(parts[0].lower()):
        raise RestoreIntegrityError(f"Malformed checksum sidecar: {checksum_path}")
    expected = f"sha256:{parts[0].lower()}"
    actual = _sha256_file(archive_path)
    if actual != expected:
        raise RestoreIntegrityError(
            f"Archive SHA-256 mismatch: expected={expected} actual={actual}"
        )
    return actual


def _safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    resolved_dest = dest_dir.resolve()
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise RestoreIntegrityError(
                    f"Archive contains forbidden entry type: {member.name}"
                )
            if member.name.startswith("/") or "\\" in member.name:
                raise RestoreIntegrityError(
                    f"Archive contains unsafe absolute path: {member.name}"
                )
            target = (resolved_dest / member.name).resolve()
            if not target.is_relative_to(resolved_dest):
                raise RestoreIntegrityError(
                    f"Archive entry escapes extraction root: {member.name}"
                )
        tf.extractall(resolved_dest, filter="data")


def _parse_archive_db_name(raw: str) -> ArchiveDbName:
    for dom in ALL_STORAGE_DOMAINS:
        if raw == dom:
            return dom
    for leg in LEGACY_BACKUP_DBS:
        if raw == leg:
            return leg
    raise RestoreIntegrityError(f"Unknown DB in archive manifest: {raw}")


def _verify_manifest_entry(
    entry: object,
    dest_dir: Path,
    resolved_root: Path,
    seen: set[ArchiveDbName],
) -> tuple[ArchiveDbName, Path, str]:
    if not isinstance(entry, dict):
        raise RestoreIntegrityError("Malformed database entry in manifest")
    dom = _parse_archive_db_name(str(entry.get("name", "")))
    if dom in seen:
        raise RestoreIntegrityError(f"Duplicate DB entry in manifest: {dom}")
    member = str(entry.get("archive_member", ""))
    if member != f"dbs/{dom}.sqlite":
        raise RestoreIntegrityError(f"Unexpected DB archive member: {member}")
    extracted = (dest_dir / member).resolve()
    if not extracted.is_relative_to(resolved_root) or not extracted.is_file():
        raise RestoreIntegrityError(f"Missing extracted DB member: {member}")
    report = inspect_sqlite(extracted)
    if report.file_sha256 != str(entry.get("file_sha256", "")):
        raise RestoreIntegrityError(f"DB {dom} file SHA-256 mismatch")
    if report.logical_sha256 != str(entry.get("logical_sha256", "")):
        raise RestoreIntegrityError(f"DB {dom} logical SHA-256 mismatch")
    return dom, extracted, report.logical_sha256


def _verify_manifest_artifacts(
    archive_path: Path, manifest_obj: dict[str, Any]
) -> str | None:
    artifact_entries = manifest_obj.get("artifacts")
    if not isinstance(artifact_entries, list) or not artifact_entries:
        return None
    art_digest = hashlib.sha256()
    root = archive_path.parent.resolve()
    for item in sorted(
        artifact_entries,
        key=lambda e: (str(e.get("kind", "")), str(e.get("relative_path", ""))),
    ):
        if not isinstance(item, dict):
            raise RestoreIntegrityError("Malformed artifact entry in manifest")
        rel_backup = str(item.get("backup_path", ""))
        expected_sha = str(item.get("file_sha256", ""))
        src_art = (archive_path.parent / rel_backup).resolve()
        if not src_art.is_relative_to(root):
            raise RestoreIntegrityError(
                f"Artifact path escapes backup directory: {rel_backup}"
            )
        if not src_art.is_file():
            raise RestoreIntegrityError(f"Missing backed-up artifact: {rel_backup}")
        if _sha256_file(src_art) != expected_sha:
            raise RestoreIntegrityError(f"Artifact SHA-256 mismatch: {rel_backup}")
        art_digest.update(
            f"{item.get('kind')}:{item.get('relative_path')}:{expected_sha}\n".encode()
        )
    art_sha = f"sha256:{art_digest.hexdigest()}"
    if art_sha != str(manifest_obj.get("artifacts_sha256", "")):
        raise RestoreIntegrityError("Artifacts combined SHA-256 mismatch")
    return art_sha


def _resolve_restore_artifact_target(
    kind: str, rel_path: str, expected_sha: str, layout: StorageLayout
) -> Path | None:
    if kind == "observations" and layout.observations_dir is not None:
        obs_root = layout.observations_dir.resolve()
        dst_art = (obs_root / rel_path).resolve()
        if not dst_art.is_relative_to(obs_root):
            raise RestoreIntegrityError(
                f"Observation artifact path escapes target root: {rel_path}"
            )
        # Never overwrite or mutate an existing immutable observation original.
        if dst_art.exists():
            if not dst_art.is_file() or _sha256_file(dst_art) != expected_sha:
                logger.warning(
                    "Preserving existing observation original untouched: {}",
                    dst_art,
                )
            return None
        return dst_art
    if kind == "calibration" and layout.calibration_artifact_path is not None:
        dst_art = layout.calibration_artifact_path
        if dst_art.is_file() and _sha256_file(dst_art) == expected_sha:
            return None
        return dst_art
    return None


def _restore_artifacts(
    archive_path: Path, manifest: dict[str, Any], layout: StorageLayout
) -> list[str]:
    restored: list[str] = []
    raw_artifacts = manifest.get("artifacts")
    if not isinstance(raw_artifacts, list):
        return restored
    for item in raw_artifacts:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", ""))
        rel_path = str(item.get("relative_path", ""))
        expected_sha = str(item.get("file_sha256", ""))
        dst_art = _resolve_restore_artifact_target(kind, rel_path, expected_sha, layout)
        if dst_art is None:
            continue
        src_art = (archive_path.parent / str(item.get("backup_path", ""))).resolve()
        dst_art.parent.mkdir(parents=True, exist_ok=True)
        tmp_art = dst_art.with_name(f".{dst_art.name}.{os.getpid()}.restore")
        try:
            shutil.copy2(src_art, tmp_art)
            if _sha256_file(tmp_art) != expected_sha:
                raise RestoreIntegrityError(
                    f"Restored artifact SHA-256 mismatch: {rel_path}"
                )
            tmp_art.replace(dst_art)
            restored.append(f"{kind}:{rel_path}")
        except BaseException:
            tmp_art.unlink(missing_ok=True)
            raise
    return restored


def _extract_and_verify_into(  # noqa: C901 - linear fail-closed verification steps
    archive_path: Path, dest_dir: Path
) -> tuple[str, dict[str, Any], dict[ArchiveDbName, tuple[Path, str]]]:
    """Verify checksum, safely extract once, and validate every DB in ``dest_dir``."""
    archive_sha256 = _verify_sidecar_checksum(archive_path)
    try:
        _safe_extract_tar(archive_path, dest_dir)
    except RestoreIntegrityError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise RestoreIntegrityError(f"Archive extraction failed: {exc}") from exc

    manifest_path = dest_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RestoreIntegrityError("Archive is missing manifest.json")
    try:
        manifest_obj: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RestoreIntegrityError(f"Corrupt archive manifest.json: {exc}") from exc
    if not isinstance(manifest_obj, dict):
        raise RestoreIntegrityError("Archive manifest.json must be an object")
    entries = manifest_obj.get("databases")
    if not isinstance(entries, list) or not entries:
        raise RestoreIntegrityError("Archive manifest has no databases")

    resolved_root = dest_dir.resolve()
    logical_pairs: list[tuple[str, str]] = []
    available: dict[ArchiveDbName, tuple[Path, str]] = {}
    seen: set[ArchiveDbName] = set()
    for entry in entries:
        dom, extracted, logical_sha = _verify_manifest_entry(
            entry, dest_dir, resolved_root, seen
        )
        seen.add(dom)
        logical_pairs.append((dom, logical_sha))
        available[dom] = (extracted, logical_sha)

    has_v2 = any(k in ALL_STORAGE_DOMAINS for k in available)
    has_legacy = any(k in LEGACY_BACKUP_DBS for k in available)
    if has_v2 and has_legacy:
        raise RestoreIntegrityError(
            "Mixed v2 and legacy DB entries in archive manifest"
        )

    if (art_sha := _verify_manifest_artifacts(archive_path, manifest_obj)) is not None:
        logical_pairs.append(("artifacts", art_sha))

    combined = _combined_logical_hash(logical_pairs)
    if combined != str(manifest_obj.get("combined_logical_sha256", "")):
        raise RestoreIntegrityError("Combined logical SHA-256 mismatch")
    manifest_obj["_combined_logical_sha256"] = combined
    return archive_sha256, manifest_obj, available


def verify_backup_archive(archive_path: Path) -> dict[str, object]:
    """Verify ``.sha256``, tar safety, manifest, integrity, and logical hashes."""
    resolved = archive_path.expanduser().resolve(strict=False)
    if not resolved.is_file():
        raise RestoreIntegrityError(f"Backup archive not found: {resolved}")
    with tempfile.TemporaryDirectory(prefix=".goalx-verify-") as tmp_str:
        archive_sha256, manifest, available = _extract_and_verify_into(
            resolved, Path(tmp_str)
        )
    return {
        "ok": True,
        "archive_path": str(resolved),
        "archive_sha256": archive_sha256,
        "profile": str(manifest.get("profile", "")),
        "verified_dbs": list(available.keys()),
        "combined_logical_sha256": str(manifest["_combined_logical_sha256"]),
    }


def _resolve_restore_plan(
    layout: StorageLayout,
    available: dict[ArchiveDbName, tuple[Path, str]],
    *,
    dbs: Sequence[str] | None,
    legacy_ops_path: Path | None,
    legacy_research_path: Path | None,
) -> tuple[
    tuple[ArchiveDbName, ...],
    tuple[ArchiveDbName, ...],
    dict[ArchiveDbName, Path],
    bool,
]:
    is_legacy = any(k in LEGACY_BACKUP_DBS for k in available)
    if is_legacy:
        universe: tuple[ArchiveDbName, ...] = LEGACY_BACKUP_DBS
        ops_dst = (
            legacy_ops_path
            if legacy_ops_path is not None
            else layout.state_root / "goalx.db"
        )
        res_dst = (
            legacy_research_path
            if legacy_research_path is not None
            else layout.state_root / "goalx-research.db"
        )
        target_map: dict[ArchiveDbName, Path] = {
            "legacy_ops": ops_dst,
            "legacy_research": res_dst,
        }
    else:
        universe = ALL_STORAGE_DOMAINS
        target_map = {}
        for dom in ALL_STORAGE_DOMAINS:
            target_map[dom] = layout.db_path(dom)
    if dbs is not None:
        requested = [
            tok.strip().lower()
            for item in dbs
            for tok in item.split(",")
            if tok.strip()
        ]
        if not requested:
            raise BackupConfigError(
                "At least one database must be specified for restore"
            )
        unknown = [name for name in requested if name not in available]
        if unknown:
            raise BackupConfigError(
                f"Requested DB(s) not present in archive: {', '.join(unknown)}"
            )
        req_set = set(requested)
        selected = tuple(name for name in universe if name in req_set)
    else:
        selected = tuple(name for name in universe if name in available)
    if not selected:
        raise BackupConfigError("No restorable databases present in archive")
    untouched = tuple(name for name in universe if name not in selected)
    return selected, untouched, target_map, (not is_legacy)


def restore_workstation(
    archive_path: Path,
    layout: StorageLayout,
    *,
    dbs: Sequence[str] | None = None,
    repo_root: Path | None = None,
    legacy_ops_path: Path | None = None,
    legacy_research_path: Path | None = None,
) -> dict[str, object]:
    """Verify archive once and fail-closed restore selected SQLite DBs."""
    started = time.perf_counter()
    resolved = archive_path.expanduser().resolve(strict=False)
    if not resolved.is_file():
        raise RestoreIntegrityError(f"Backup archive not found: {resolved}")

    with tempfile.TemporaryDirectory(prefix=".goalx-restore-") as tmp_str:
        _archive_sha, manifest, available = _extract_and_verify_into(
            resolved, Path(tmp_str)
        )
        selected, untouched, target_map, ensure_layout_dirs = _resolve_restore_plan(
            layout,
            available,
            dbs=dbs,
            legacy_ops_path=legacy_ops_path,
            legacy_research_path=legacy_research_path,
        )

        lock_targets = [(dom, target_map[dom]) for dom in selected]
        held = probe_active_locks(layout, lock_targets, repo_root=repo_root)
        if held:
            raise RestoreLockError(
                f"WORKSTATION_RESTORE_ACTIVE_LOCK: {', '.join(held)}"
            )

        if ensure_layout_dirs:
            layout.ensure_dirs()
        logical_hashes: dict[str, str] = {}
        for dom in selected:
            src_file, expected_logical = available[dom]
            target = target_map[dom]
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = target.with_name(f".{target.name}.{os.getpid()}.restore")
            try:
                shutil.copy2(src_file, staged)
                # Verify staged image BEFORE touching target or unlinking WAL/SHM.
                pre_swap = inspect_sqlite(staged)
                if pre_swap.logical_sha256 != expected_logical:
                    raise RestoreIntegrityError(
                        f"Staged restore logical hash mismatch for {dom}"
                    )
                staged.replace(target)
                for suffix in ("-wal", "-shm", "-journal"):
                    target.with_name(f"{target.name}{suffix}").unlink(missing_ok=True)
                logical_hashes[dom] = pre_swap.logical_sha256
            except BaseException:
                staged.unlink(missing_ok=True)
                raise

        restored_artifacts = _restore_artifacts(resolved, manifest, layout)

        return {
            "status": "completed",
            "profile": str(manifest.get("profile", "")),
            "archive_path": str(resolved),
            "state_root": str(layout.state_root),
            "restored_dbs": list(selected),
            "untouched_dbs": list(untouched),
            "restored_artifacts": restored_artifacts,
            "logical_hashes": logical_hashes,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "restored_at": _utc_now().isoformat(timespec="seconds"),
        }
