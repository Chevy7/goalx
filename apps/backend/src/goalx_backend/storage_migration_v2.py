"""
Stop-service migration tool from legacy 3-DB layout to five-domain STRICT SQLite.

Migrates legacy ``goalx.db``, ``goalx-research.db``, and CorpusStore
``checkpoint.db`` into:
- ``workstation/workstation.sqlite`` (RPO=0, ``synchronous=FULL``)
- ``reference/reference.sqlite`` (RPO=0, ``synchronous=FULL``, receiving
  ``jc_identity_adjudications`` and ``jc_srct_manual_variants`` from research DB)
- ``catalog/catalog.sqlite`` (rebuildable, ``synchronous=NORMAL``)

Legacy source databases are never modified or deleted.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from goalx_backend.db import connect_domain
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    StorageDomain,
    StorageLayout,
    open_readonly_sqlite,
    probe_active_locks,
    quote_ident,
    remove_sqlite_artifacts,
)
from goalx_backend.storage_schemas import (
    apply_domain_indexes_and_triggers,
    apply_domain_tables,
    record_domain_version,
    table_domain,
    verify_strict_tables,
)

# Ignore schema bookkeeping and SQLite `.recover` orphan-page residue.
_IGNORED_TABLES: Final[frozenset[str]] = frozenset(
    {"schema_migrations", "lost_and_found"}
)
_SHARED_BACKTEST_TABLES: Final[frozenset[str]] = frozenset(
    {
        "backtest_runs",
        "backtest_predictions",
        "backtest_bets",
        "backtest_metrics",
    }
)
_STRICT_SAFE_TYPES: Final[frozenset[str]] = frozenset(
    {"INTEGER", "REAL", "TEXT", "BLOB"}
)
_COPY_BATCH_SIZE: Final[int] = 500


class StorageMigrationError(RuntimeError):
    """Base fail-closed error raised during ``migrate-storage-v2``."""


class ActiveLockError(StorageMigrationError):
    """Raised when an active serve/watchdog lock or SQLite writer lock is held."""


class UnmappedTableError(StorageMigrationError):
    """Raised when a legacy database contains a table with no v2 domain owner."""


@dataclass(frozen=True, slots=True)
class LegacySources:
    """Explicit paths to legacy GoalX SQLite databases."""

    ops_db_path: Path | None = None
    research_db_path: Path | None = None
    checkpoint_db_path: Path | None = None

    def existing(self) -> list[tuple[str, Path]]:
        """Return ``(label, path)`` pairs for source databases that exist on disk."""
        out: list[tuple[str, Path]] = []
        for label, path in (
            ("ops", self.ops_db_path),
            ("research", self.research_db_path),
            ("checkpoint", self.checkpoint_db_path),
        ):
            if path is not None and path.is_file():
                out.append((label, path))
        return out


@dataclass(frozen=True, slots=True)
class _SourceTableInfo:
    label: str
    path: Path
    table: str
    domain: StorageDomain
    row_count: int


def check_active_locks(
    layout: StorageLayout,
    sources: LegacySources,
    *,
    repo_root: Path | None = None,
) -> list[str]:
    """Check runtime/scratch flock files and SQLite write locks without mutating."""
    return probe_active_locks(layout, sources.existing(), repo_root=repo_root)


def _list_user_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows if str(r[0]) not in _IGNORED_TABLES]


def _check_integrity(conn: sqlite3.Connection, label: str, path: Path) -> None:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    result = "\n".join(str(r[0]) for r in rows)
    if result != "ok":
        raise StorageMigrationError(
            f"Source DB {label} ({path}) failed PRAGMA integrity_check: {result}"
        )


def _table_row_count(conn: sqlite3.Connection, table: str) -> int:
    quoted = quote_ident(table)
    row = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()  # noqa: S608
    return int(row[0]) if row is not None else 0


def _table_columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str]]:
    quoted = quote_ident(table)
    rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
    return [(str(r[1]), str(r[2]).upper().strip()) for r in rows]


def _unique_key_sets(conn: sqlite3.Connection, table: str) -> list[list[str]]:
    quoted = quote_ident(table)
    rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
    pks = [
        name
        for _, name in sorted(
            ((int(r[5]), str(r[1])) for r in rows if int(r[5]) > 0),
            key=lambda item: item[0],
        )
    ]
    key_sets: list[list[str]] = [pks] if pks else []
    for idx in conn.execute(f"PRAGMA index_list({quoted})").fetchall():
        if not int(idx[2]) or int(idx[4]):  # non-unique or partial index
            continue
        idx_name = quote_ident(str(idx[1]))
        cols = [
            str(r[2])
            for r in conn.execute(f"PRAGMA index_info({idx_name})").fetchall()
            if r[2] is not None
        ]
        if cols and cols not in key_sets:
            key_sets.append(cols)
    return key_sets


def _inspect_sources(
    sources: LegacySources,
) -> tuple[dict[str, dict[str, int]], list[str]]:
    """Inspect existing legacy DBs read-only, check integrity and table ownership."""
    inventory: dict[str, dict[str, int]] = {}
    unmapped: list[str] = []
    for label, path in sources.existing():
        conn = open_readonly_sqlite(path, timeout_seconds=1.0)
        try:
            _check_integrity(conn, label, path)
            counts: dict[str, int] = {}
            for table in _list_user_tables(conn):
                if table_domain(table) is None:
                    unmapped.append(f"{label}:{table}")
                counts[table] = _table_row_count(conn, table)
            inventory[label] = counts
        finally:
            conn.close()
    return inventory, unmapped


def _verify_no_conflicting_backtest_rows(
    ops_path: Path, research_path: Path, table: str
) -> None:
    ops_conn = open_readonly_sqlite(ops_path, timeout_seconds=1.0)
    res_conn = open_readonly_sqlite(research_path, timeout_seconds=1.0)
    try:
        ops_cols = [name for name, _ in _table_columns(ops_conn, table)]
        res_cols = [name for name, _ in _table_columns(res_conn, table)]
        common = [c for c in ops_cols if c in res_cols]
        key_sets = [
            ks
            for ks in _unique_key_sets(res_conn, table)
            if all(k in common for k in ks)
        ]
        if not key_sets:
            raise StorageMigrationError(
                f"Cannot reconcile duplicate table {table!r} without shared PK/UNIQUE"
            )
        sel = ", ".join(quote_ident(c) for c in common)
        quoted = quote_ident(table)
        res_rows = [
            tuple(row)
            for row in res_conn.execute(f"SELECT {sel} FROM {quoted}")  # noqa: S608
        ]
        ops_rows = [
            tuple(row)
            for row in ops_conn.execute(f"SELECT {sel} FROM {quoted}")  # noqa: S608
        ]
        for key_cols in key_sets:
            idxs = [common.index(k) for k in key_cols]
            res_map = {tuple(row[i] for i in idxs): row for row in res_rows}
            for row in ops_rows:
                key = tuple(row[i] for i in idxs)
                if any(v is None for v in key):
                    continue
                existing = res_map.get(key)
                if existing is not None and existing != row:
                    raise StorageMigrationError(
                        f"Conflicting rows in {table!r} for key {key_cols}={key} "
                        "between ops and research DBs"
                    )
    finally:
        ops_conn.close()
        res_conn.close()


def _select_copy_plan(
    sources: LegacySources,
    inventory: dict[str, dict[str, int]],
) -> tuple[list[_SourceTableInfo], dict[str, str]]:
    """Choose authoritative source per table; fail closed on conflicting duplicates."""
    source_paths = dict(sources.existing())
    by_table: dict[str, list[tuple[str, int]]] = {}
    for label, counts in inventory.items():
        for table, row_count in counts.items():
            by_table.setdefault(table, []).append((label, row_count))

    plan: list[_SourceTableInfo] = []
    dedup_decisions: dict[str, str] = {}
    for table in sorted(by_table):
        domain = table_domain(table)
        if domain is None:
            raise UnmappedTableError(f"Unmapped legacy table: {table}")
        candidates = by_table[table]
        if len(candidates) == 1:
            label, count = candidates[0]
            plan.append(
                _SourceTableInfo(label, source_paths[label], table, domain, count)
            )
            continue

        if table not in _SHARED_BACKTEST_TABLES:
            raise StorageMigrationError(
                f"Unexpected duplicate table {table!r} across sources: {candidates}"
            )
        counts_map = dict(candidates)
        ops_count = counts_map.get("ops", 0)
        res_count = counts_map.get("research", 0)
        if res_count > 0 and ops_count == 0:
            chosen = "research"
            dedup_decisions[table] = "research (ops empty)"
            plan.append(
                _SourceTableInfo(chosen, source_paths[chosen], table, domain, res_count)
            )
        elif ops_count > 0 and res_count == 0:
            chosen = "ops"
            dedup_decisions[table] = "ops (research empty)"
            plan.append(
                _SourceTableInfo(chosen, source_paths[chosen], table, domain, ops_count)
            )
        elif ops_count == 0 and res_count == 0:
            chosen = "research" if "research" in counts_map else "ops"
            dedup_decisions[table] = f"{chosen} (both empty)"
            plan.append(
                _SourceTableInfo(chosen, source_paths[chosen], table, domain, 0)
            )
        else:
            _verify_no_conflicting_backtest_rows(
                source_paths["ops"], source_paths["research"], table
            )
            dedup_decisions[table] = "research first, then ops INSERT OR IGNORE"
            # Insert authoritative research rows FIRST so research columns win.
            plan.append(
                _SourceTableInfo(
                    "research", source_paths["research"], table, domain, res_count
                )
            )
            plan.append(
                _SourceTableInfo("ops", source_paths["ops"], table, domain, ops_count)
            )
    return plan, dedup_decisions


def _coerce_strict_value(
    value: object, target_type: str, *, table: str, column: str
) -> object:
    if value is None or target_type not in _STRICT_SAFE_TYPES:
        return value
    result: object = value
    try:
        if target_type == "INTEGER":
            if isinstance(value, str) or (
                isinstance(value, float) and value.is_integer()
            ):
                result = int(value)
        elif target_type == "REAL" and isinstance(value, str):
            result = float(value)
        elif target_type == "TEXT":
            if isinstance(value, bytes):
                result = value.decode("utf-8")
            elif not isinstance(value, str):
                result = str(value)
    except (ValueError, UnicodeDecodeError) as exc:
        raise StorageMigrationError(
            f"STRICT coercion failed on {table}.{column} ({target_type}): {value!r}"
        ) from exc
    return result


def _copy_table_rows(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    table: str,
    *,
    ignore_existing: bool = False,
) -> int:
    src_cols = [name for name, _ in _table_columns(src_conn, table)]
    dst_type_map = dict(_table_columns(dst_conn, table))
    common = [c for c in src_cols if c in dst_type_map]
    if not common:
        return 0
    quoted = quote_ident(table)
    sel_cols = ", ".join(quote_ident(c) for c in common)
    placeholders = ", ".join("?" for _ in common)
    verb = "INSERT OR IGNORE" if ignore_existing else "INSERT"
    insert_sql = f"{verb} INTO {quoted} ({sel_cols}) VALUES ({placeholders})"
    col_types = [dst_type_map[c] for c in common]
    copied = 0
    batch: list[tuple[object, ...]] = []
    for row in src_conn.execute(f"SELECT {sel_cols} FROM {quoted}"):  # noqa: S608
        batch.append(
            tuple(
                _coerce_strict_value(
                    row[i], col_types[i], table=table, column=common[i]
                )
                for i in range(len(common))
            )
        )
        if len(batch) >= _COPY_BATCH_SIZE:
            dst_conn.executemany(insert_sql, batch)
            copied += len(batch)
            batch.clear()
    if batch:
        dst_conn.executemany(insert_sql, batch)
        copied += len(batch)
    return copied


def _compute_dry_run_report(
    layout: StorageLayout,
    sources: LegacySources,
    copy_plan: list[_SourceTableInfo],
    dedup_decisions: dict[str, str],
    held_locks: list[str],
    existing_targets: dict[StorageDomain, str],
    *,
    force: bool,
) -> dict[str, object]:
    domain_max_rows: dict[StorageDomain, dict[str, int]] = {
        "workstation": {},
        "reference": {},
        "catalog": {},
    }
    for item in copy_plan:
        cur = domain_max_rows[item.domain].get(item.table, 0)
        domain_max_rows[item.domain][item.table] = max(cur, item.row_count)

    adjudications_count = domain_max_rows["reference"].get(
        "jc_identity_adjudications", 0
    )
    manual_variants_count = domain_max_rows["reference"].get(
        "jc_srct_manual_variants", 0
    )
    return {
        "status": "dry_run",
        "state_root": str(layout.state_root),
        "held_locks": held_locks,
        "existing_targets": existing_targets,
        "sources": {label: str(path) for label, path in sources.existing()},
        "domain_planned_rows": {
            dom: sum(tbl_map.values()) for dom, tbl_map in domain_max_rows.items()
        },
        "table_count": len({item.table for item in copy_plan}),
        "dedup_decisions": dedup_decisions,
        "adjudications_to_reference": adjudications_count,
        "manual_variants_to_reference": manual_variants_count,
        "would_fail_active_lock": bool(held_locks),
        "would_fail_existing_target": bool(existing_targets) and not force,
    }


def _stage_domain_db(
    domain: StorageDomain,
    staged: Path,
    domain_items: list[_SourceTableInfo],
    source_conns: dict[str, sqlite3.Connection],
) -> dict[str, int]:
    """Build and verify one staged STRICT domain database before publish."""
    dst_conn = connect_domain(domain, staged)
    try:
        dst_conn.execute("PRAGMA foreign_keys=OFF")
        dst_conn.execute("BEGIN IMMEDIATE")
        apply_domain_tables(dst_conn, domain)
        seen_tables: set[str] = set()
        for item in domain_items:
            _copy_table_rows(
                source_conns[item.label],
                dst_conn,
                item.table,
                ignore_existing=item.table in seen_tables,
            )
            seen_tables.add(item.table)
        apply_domain_indexes_and_triggers(dst_conn, domain)
        record_domain_version(dst_conn, domain)
        dst_conn.commit()
        dst_conn.execute("PRAGMA foreign_keys=ON")

        non_strict = verify_strict_tables(dst_conn)
        if non_strict:
            raise StorageMigrationError(
                f"{domain}.sqlite has non-STRICT table(s): {non_strict}"
            )
        _check_integrity(dst_conn, domain, staged)
        fk_errors = dst_conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise StorageMigrationError(
                f"{domain}.sqlite failed foreign_key_check: {fk_errors[:5]}"
            )
        row_counts = _verify_domain_row_counts(dst_conn, domain, domain_items)
        dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst_conn.execute("PRAGMA journal_mode=DELETE")
        return row_counts
    finally:
        dst_conn.close()


def _verify_domain_row_counts(
    dst_conn: sqlite3.Connection,
    domain: StorageDomain,
    domain_items: list[_SourceTableInfo],
) -> dict[str, int]:
    counts_by_table: dict[str, list[int]] = {}
    for item in domain_items:
        counts_by_table.setdefault(item.table, []).append(item.row_count)

    verified: dict[str, int] = {}
    for table, src_counts in counts_by_table.items():
        actual = _table_row_count(dst_conn, table)
        if len(src_counts) > 1:
            if not (max(src_counts) <= actual <= sum(src_counts)):
                raise StorageMigrationError(
                    f"Row-count mismatch on merged {domain}.{table}: "
                    f"actual={actual} sources={src_counts}"
                )
        elif actual != src_counts[0]:
            raise StorageMigrationError(
                f"Row-count mismatch on {domain}.{table}: "
                f"expected={src_counts[0]} actual={actual}"
            )
        verified[table] = actual
    return verified


def _publish_staged_dbs(
    layout: StorageLayout,
    staged_paths: dict[StorageDomain, Path],
    *,
    force: bool,
) -> None:
    for domain in ALL_STORAGE_DOMAINS:
        target = layout.db_path(domain)
        staged = staged_paths[domain]
        if force:
            staged.replace(target)
            for suffix in ("-wal", "-shm", "-journal"):
                target.with_name(f"{target.name}{suffix}").unlink(missing_ok=True)
        else:
            target.hardlink_to(staged)
        remove_sqlite_artifacts(staged)


def _execute_migration(
    layout: StorageLayout,
    existing_sources: list[tuple[str, Path]],
    copy_plan: list[_SourceTableInfo],
    dedup_decisions: dict[str, str],
    *,
    force: bool,
) -> dict[str, object]:
    layout.ensure_dirs()
    pid = os.getpid()
    staged_paths: dict[StorageDomain, Path] = {
        domain: layout.db_path(domain).with_name(
            f".{layout.db_path(domain).name}.{pid}.partial"
        )
        for domain in ALL_STORAGE_DOMAINS
    }
    for staged in staged_paths.values():
        remove_sqlite_artifacts(staged)

    source_conns: dict[str, sqlite3.Connection] = {}
    migrated_row_counts: dict[str, dict[str, int]] = {}
    try:
        for label, path in existing_sources:
            source_conns[label] = open_readonly_sqlite(path, timeout_seconds=1.0)
        for domain in ALL_STORAGE_DOMAINS:
            domain_items = [item for item in copy_plan if item.domain == domain]
            migrated_row_counts[domain] = _stage_domain_db(
                domain, staged_paths[domain], domain_items, source_conns
            )
        _publish_staged_dbs(layout, staged_paths, force=force)
    except BaseException:
        for staged in staged_paths.values():
            remove_sqlite_artifacts(staged)
        raise
    finally:
        for conn in source_conns.values():
            conn.close()

    return {
        "status": "completed",
        "state_root": str(layout.state_root),
        "targets": {
            domain: str(layout.db_path(domain)) for domain in ALL_STORAGE_DOMAINS
        },
        "dedup_decisions": dedup_decisions,
        "adjudications_migrated": migrated_row_counts["reference"].get(
            "jc_identity_adjudications", 0
        ),
        "manual_variants_migrated": migrated_row_counts["reference"].get(
            "jc_srct_manual_variants", 0
        ),
        "row_counts_by_domain": {
            domain: sum(counts.values())
            for domain, counts in migrated_row_counts.items()
        },
        "table_row_counts": migrated_row_counts,
        "legacy_sources_untouched": {
            label: str(path) for label, path in existing_sources
        },
    }


def migrate_storage_v2(
    layout: StorageLayout,
    sources: LegacySources,
    *,
    dry_run: bool = True,
    force: bool = False,
    repo_root: Path | None = None,
) -> dict[str, object]:
    """Plan or execute stop-service migration into three pure STRICT SQLite DBs."""
    existing_sources = sources.existing()
    if not existing_sources:
        raise StorageMigrationError(
            "No legacy source databases found; refusing to create empty v2 databases"
        )
    held_locks = check_active_locks(layout, sources, repo_root=repo_root)
    existing_targets: dict[StorageDomain, str] = {
        domain: str(layout.db_path(domain))
        for domain in ALL_STORAGE_DOMAINS
        if layout.db_path(domain).exists()
    }
    inventory, unmapped = _inspect_sources(sources)
    if unmapped:
        raise UnmappedTableError(
            f"Legacy databases contain unmapped table(s): {', '.join(unmapped)}"
        )
    copy_plan, dedup_decisions = _select_copy_plan(sources, inventory)

    if dry_run:
        return _compute_dry_run_report(
            layout,
            sources,
            copy_plan,
            dedup_decisions,
            held_locks,
            existing_targets,
            force=force,
        )
    if held_locks:
        raise ActiveLockError(
            f"Cannot migrate while active lock(s) are held: {', '.join(held_locks)}"
        )
    if existing_targets and not force:
        raise StorageMigrationError(
            f"Target v2 database(s) already exist: {existing_targets}; "
            "pass --force to replace"
        )
    return _execute_migration(
        layout, existing_sources, copy_plan, dedup_decisions, force=force
    )
