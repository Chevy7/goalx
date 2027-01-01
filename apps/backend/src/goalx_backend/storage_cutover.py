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

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from goalx_backend.db import connect_domain
from goalx_backend.errors import GoalxError
from goalx_backend.money import yuan_to_cents_or_none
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
    CATALOG_SCHEMA_VERSION,
    DOMAIN_TABLES,
    RETIRED_ZOMBIE_TABLES,
    WORKSTATION_SCHEMA_VERSION,
    _archive_table_to_parquet,
    apply_domain_indexes_and_triggers,
    apply_domain_tables,
    migrate_catalog,
    read_user_version,
    record_domain_version,
    table_domain,
    verify_strict_tables,
)

_RETIRED_OR_SUNK_TABLES: Final[frozenset[str]] = frozenset(
    (*RETIRED_ZOMBIE_TABLES, "hist_matches")
)
_LEGACY_MONEY_TO_CENTS: Final[dict[tuple[str, str], str]] = {
    ("bankroll_events", "amount_cny"): "amount_cents",
    ("bankroll_events", "balance_after"): "balance_after_cents",
    ("bets", "stake"): "stake_cents",
    ("bets", "payout"): "payout_cents",
    ("bets", "profit"): "profit_cents",
    ("bets", "actual_stake"): "actual_stake_cents",
    ("settlements", "stake"): "stake_cents",
    ("settlements", "payout"): "payout_cents",
    ("settlements", "profit"): "profit_cents",
    ("combinations", "stake"): "stake_cents",
    ("combinations", "payout"): "payout_cents",
    ("bet_execution_receipts", "printed_stake"): "printed_stake_cents",
    ("bet_execution_receipts", "bankroll_delta"): "bankroll_delta_cents",
    ("cost_ledger", "amount_cny"): "amount_cents",
    ("llm_proposal_costs", "cost_cny"): "cost_cents",
}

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
_RAG_IMPORT_BATCH_SIZE: Final[int] = 2000
_RAG_SPOOL_FILENAME: Final[str] = ".rag_embeddings_spool.jsonl.gz"
_RAG_SPOOL_TMP_FILENAME: Final[str] = ".rag_embeddings_spool.tmp.jsonl.gz"
_RAG_SPOOL_META_FILENAME: Final[str] = ".rag_embeddings_spool.meta.json"
_RAG_SPOOL_META_TMP_FILENAME: Final[str] = ".rag_embeddings_spool.tmp.meta.json"
_WORKSTATION_COMPACT_TMP_FILENAME: Final[str] = ".workstation.sqlite.compact"
_RAG_MIN_FREE_BYTES: Final[int] = 128 * 1024 * 1024
_RAG_ROW_COLUMNS: Final[int] = 7


class StorageMigrationError(GoalxError, RuntimeError):
    """Base fail-closed error raised during ``migrate-storage-v2``."""

    default_http_status = 500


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
        "SELECT name FROM pragma_table_list "
        "WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite_%' "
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
                if table in _RETIRED_OR_SUNK_TABLES:
                    counts[table] = _table_row_count(conn, table)
                    continue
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


def _select_copy_plan(  # noqa: C901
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
        if table in _RETIRED_OR_SUNK_TABLES:
            continue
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
    col_pairs: list[tuple[str, str, bool]] = []
    for src_col in src_cols:
        if src_col in dst_type_map:
            col_pairs.append((src_col, src_col, False))
        elif (mapped := _LEGACY_MONEY_TO_CENTS.get((table, src_col))) is not None and (
            mapped in dst_type_map
        ):
            col_pairs.append((src_col, mapped, True))
    if not col_pairs:
        return 0
    quoted = quote_ident(table)
    sel_cols = ", ".join(quote_ident(src) for src, _dst, _conv in col_pairs)
    ins_cols = ", ".join(quote_ident(dst) for _src, dst, _conv in col_pairs)
    placeholders = ", ".join("?" for _ in col_pairs)
    verb = "INSERT OR IGNORE" if ignore_existing else "INSERT"
    insert_sql = f"{verb} INTO {quoted} ({ins_cols}) VALUES ({placeholders})"
    col_types = [dst_type_map[dst] for _src, dst, _conv in col_pairs]
    copied = 0
    batch: list[tuple[object, ...]] = []
    for row in src_conn.execute(f"SELECT {sel_cols} FROM {quoted}"):  # noqa: S608
        vals: list[object] = []
        for i, (_src_col, dst_col, conv) in enumerate(col_pairs):
            raw = row[i]
            if conv:
                vals.append(yuan_to_cents_or_none(raw))
            else:
                vals.append(
                    _coerce_strict_value(raw, col_types[i], table=table, column=dst_col)
                )
        batch.append(tuple(vals))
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


def _execute_migration(  # noqa: C901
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
        # Archive retired zombie tables and export hist_matches to Parquet sink.
        for _label, sconn in source_conns.items():
            for tbl in _list_user_tables(sconn):
                if tbl == "hist_matches":
                    _archive_table_to_parquet(
                        sconn,
                        tbl,
                        layout.lake_dir
                        / "silver"
                        / "fdhist"
                        / "hist_matches"
                        / "compact.parquet",
                    )
                elif tbl in RETIRED_ZOMBIE_TABLES:
                    _archive_table_to_parquet(
                        sconn, tbl, layout.lake_dir / "archive" / f"{tbl}.parquet"
                    )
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


def _read_rag_spool_meta(meta_path: Path) -> tuple[int, str] | None:
    if not meta_path.is_file():
        return None
    try:
        loaded: object = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    rows = loaded.get("rows")
    sha256 = loaded.get("sha256")
    if (
        isinstance(rows, bool)
        or not isinstance(rows, int)
        or rows < 0
        or not isinstance(sha256, str)
        or len(sha256) != 64  # noqa: PLR2004
    ):
        return None
    return rows, sha256


def _parse_rag_spool_line(line: str) -> tuple[str, str, str, int, str, str, str]:
    loaded: object = json.loads(line)
    if not isinstance(loaded, list) or len(loaded) != _RAG_ROW_COLUMNS:
        raise StorageMigrationError("Malformed rag_embeddings spool line")
    ns, item_id, model_id, dim, vec, content_hash, embedded_at = loaded
    if (
        not isinstance(ns, str)
        or not isinstance(item_id, str)
        or not isinstance(model_id, str)
        or isinstance(dim, bool)
        or not isinstance(dim, int)
        or not isinstance(vec, str)
        or not isinstance(content_hash, str)
        or not isinstance(embedded_at, str)
    ):
        raise StorageMigrationError("Invalid field type in rag_embeddings spool line")
    return (ns, item_id, model_id, dim, vec, content_hash, embedded_at)


def _verify_rag_spool(spool_path: Path) -> tuple[int, str]:
    hasher = hashlib.sha256()
    count = 0
    try:
        with gzip.open(spool_path, "rt", encoding="utf-8") as handle:
            for line in handle:
                _parse_rag_spool_line(line)
                hasher.update(line.encode("utf-8"))
                count += 1
    except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StorageMigrationError(
            f"rag_embeddings spool verification failed: {exc}"
        ) from exc
    return count, hasher.hexdigest()


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _spool_rag_embeddings_from_workstation(
    workstation_db_path: Path,
    spool_path: Path,
    meta_path: Path,
) -> tuple[int, str]:
    """Stream ``workstation.rag_embeddings`` into a verified gzipped JSONL spool."""
    existing_meta = _read_rag_spool_meta(meta_path)
    if spool_path.is_file() and existing_meta is not None:
        try:
            verified_rows, verified_sha = _verify_rag_spool(spool_path)
        except StorageMigrationError:
            verified_rows, verified_sha = -1, ""
        if (verified_rows, verified_sha) == existing_meta:
            return existing_meta

    spool_tmp = spool_path.with_name(_RAG_SPOOL_TMP_FILENAME)
    meta_tmp = meta_path.with_name(_RAG_SPOOL_META_TMP_FILENAME)
    spool_tmp.unlink(missing_ok=True)
    meta_tmp.unlink(missing_ok=True)

    ws_conn = open_readonly_sqlite(workstation_db_path, timeout_seconds=1.0)
    hasher = hashlib.sha256()
    src_rows = 0
    try:
        _check_integrity(ws_conn, "workstation", workstation_db_path)
        with (
            spool_tmp.open("wb") as raw_out,
            gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=6) as gz_out,
        ):
            for row in ws_conn.execute(
                "SELECT namespace, item_id, model_id, dim, vec, "
                "content_hash, embedded_at FROM rag_embeddings "
                "ORDER BY namespace, item_id, model_id"
            ):
                line = (
                    json.dumps(
                        [
                            str(row[0]),
                            str(row[1]),
                            str(row[2]),
                            int(row[3]),
                            str(row[4]),
                            str(row[5]),
                            str(row[6]),
                        ],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                encoded = line.encode("utf-8")
                gz_out.write(encoded)
                hasher.update(encoded)
                src_rows += 1
            gz_out.flush()
            raw_out.flush()
            os.fsync(raw_out.fileno())
    except BaseException:
        spool_tmp.unlink(missing_ok=True)
        meta_tmp.unlink(missing_ok=True)
        raise
    finally:
        ws_conn.close()

    src_sha256 = hasher.hexdigest()
    try:
        verify_rows, verify_sha256 = _verify_rag_spool(spool_tmp)
        if verify_rows != src_rows or verify_sha256 != src_sha256:
            raise StorageMigrationError(
                "rag_embeddings spool checksum mismatch: "
                f"src=({src_rows}, {src_sha256}) "
                f"verify=({verify_rows}, {verify_sha256})"
            )
        meta_payload = json.dumps(
            {"rows": src_rows, "sha256": src_sha256},
            ensure_ascii=False,
            indent=2,
        )
        with meta_tmp.open("w", encoding="utf-8") as meta_out:
            meta_out.write(meta_payload + "\n")
            meta_out.flush()
            os.fsync(meta_out.fileno())
        spool_tmp.replace(spool_path)
        meta_tmp.replace(meta_path)
        _fsync_dir(spool_path.parent)
    except BaseException:
        spool_tmp.unlink(missing_ok=True)
        meta_tmp.unlink(missing_ok=True)
        raise
    return src_rows, src_sha256


def _preserve_sqlite_sequence(
    src_ws: sqlite3.Connection, dst_ws: sqlite3.Connection
) -> None:
    has_src_seq = src_ws.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    has_dst_seq = dst_ws.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    if has_src_seq is None or has_dst_seq is None:
        return
    allowed = DOMAIN_TABLES["workstation"]
    for row in src_ws.execute("SELECT name, seq FROM sqlite_sequence"):
        name = str(row[0])
        src_seq = int(row[1])
        if name == "rag_embeddings" or name not in allowed:
            continue
        existing = dst_ws.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?", (name,)
        ).fetchone()
        if existing is None:
            dst_ws.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                (name, src_seq),
            )
        elif src_seq > int(existing[0]):
            dst_ws.execute(
                "UPDATE sqlite_sequence SET seq = ? WHERE name = ?",
                (src_seq, name),
            )


def _verify_compacted_workstation(
    dst_ws: sqlite3.Connection,
    staged_ws: Path,
    expected_counts: dict[str, int],
) -> None:
    non_strict = verify_strict_tables(dst_ws)
    if non_strict:
        raise StorageMigrationError(
            f"compacted workstation.sqlite has non-STRICT table(s): {non_strict}"
        )
    _check_integrity(dst_ws, "workstation", staged_ws)
    fk_errors = dst_ws.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise StorageMigrationError(
            f"compacted workstation.sqlite failed foreign_key_check: {fk_errors[:5]}"
        )
    if "rag_embeddings" in _list_user_tables(dst_ws):
        raise StorageMigrationError(
            "compacted workstation.sqlite unexpectedly retained rag_embeddings"
        )
    for table, expected in expected_counts.items():
        actual = _table_row_count(dst_ws, table)
        if actual != expected:
            raise StorageMigrationError(
                f"Row-count mismatch on compacted workstation.{table}: "
                f"expected={expected} actual={actual}"
            )


def _verify_source_workstation_schema(
    src_ws: sqlite3.Connection,
    dst_ws: sqlite3.Connection,
    src_tables: list[str],
) -> None:
    """Fail closed before replacing RPO=0 workstation if version/columns diverge."""
    src_uv = read_user_version(src_ws)
    if src_uv != WORKSTATION_SCHEMA_VERSION:
        raise StorageMigrationError(
            f"Unsupported workstation user_version={src_uv}; "
            f"expected {WORKSTATION_SCHEMA_VERSION}"
        )
    unknown = [t for t in src_tables if t not in DOMAIN_TABLES["workstation"]]
    if unknown:
        raise UnmappedTableError(
            f"workstation.sqlite contains unexpected table(s): {', '.join(unknown)}"
        )
    for table in src_tables:
        src_col_names = [c for c, _ in _table_columns(src_ws, table)]
        dst_col_set = {c for c, _ in _table_columns(dst_ws, table)}
        missing = [c for c in src_col_names if c not in dst_col_set]
        if missing:
            raise StorageMigrationError(
                f"workstation.{table} has unmapped column(s) not in STRICT v1 "
                f"target: {missing}"
            )


def _compact_workstation_without_rag(workstation_db_path: Path) -> dict[str, int]:
    """Rebuild ``workstation.sqlite`` without ``rag_embeddings`` and swap atomically."""
    staged_ws = workstation_db_path.with_name(_WORKSTATION_COMPACT_TMP_FILENAME)
    remove_sqlite_artifacts(staged_ws)
    src_ws = open_readonly_sqlite(workstation_db_path, timeout_seconds=1.0)
    dst_ws = connect_domain("workstation", staged_ws)
    try:
        src_tables = [t for t in _list_user_tables(src_ws) if t != "rag_embeddings"]
        expected_counts: dict[str, int] = {}
        dst_ws.execute("PRAGMA foreign_keys=OFF")
        dst_ws.execute("BEGIN IMMEDIATE")
        apply_domain_tables(dst_ws, "workstation")
        _verify_source_workstation_schema(src_ws, dst_ws, src_tables)
        for table in src_tables:
            expected_counts[table] = _copy_table_rows(src_ws, dst_ws, table)
        has_src_migrations = src_ws.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if has_src_migrations is not None:
            _copy_table_rows(src_ws, dst_ws, "schema_migrations", ignore_existing=True)
        _preserve_sqlite_sequence(src_ws, dst_ws)
        apply_domain_indexes_and_triggers(dst_ws, "workstation")
        record_domain_version(dst_ws, "workstation")
        dst_ws.commit()
        dst_ws.execute("PRAGMA foreign_keys=ON")

        _verify_compacted_workstation(dst_ws, staged_ws, expected_counts)
        dst_ws.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst_ws.execute("PRAGMA journal_mode=DELETE")
    except BaseException:
        dst_ws.close()
        src_ws.close()
        remove_sqlite_artifacts(staged_ws)
        raise
    else:
        dst_ws.close()
        src_ws.close()

    staged_ws.replace(workstation_db_path)
    for suffix in ("-wal", "-shm", "-journal"):
        workstation_db_path.with_name(f"{workstation_db_path.name}{suffix}").unlink(
            missing_ok=True
        )
    remove_sqlite_artifacts(staged_ws)
    _fsync_dir(workstation_db_path.parent)
    return expected_counts


def _flush_rag_catalog_batch(
    cat_conn: sqlite3.Connection,
    batch: list[tuple[str, str, str, int, str, str, str]],
) -> None:
    cat_conn.execute("BEGIN IMMEDIATE")
    try:
        cat_conn.executemany(
            "INSERT INTO rag_embeddings "
            "(namespace, item_id, model_id, dim, vec, content_hash, embedded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (namespace, item_id, model_id) DO UPDATE SET "
            "dim = excluded.dim, vec = excluded.vec, "
            "content_hash = excluded.content_hash, embedded_at = excluded.embedded_at",
            batch,
        )
        cat_conn.commit()
    except BaseException:
        cat_conn.rollback()
        raise
    cat_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    batch.clear()


def _import_rag_spool_into_catalog(
    catalog_db_path: Path,
    spool_path: Path,
    meta_path: Path,
) -> int:
    meta = _read_rag_spool_meta(meta_path)
    if meta is None:
        raise StorageMigrationError(
            f"Missing or invalid rag_embeddings spool metadata: {meta_path}"
        )
    expected_rows, expected_sha256 = meta
    # Verify spool checksum before committing any batch into catalog.sqlite.
    pre_rows, pre_sha256 = _verify_rag_spool(spool_path)
    if (pre_rows, pre_sha256) != (expected_rows, expected_sha256):
        raise StorageMigrationError(
            "rag_embeddings spool checksum mismatch before catalog import: "
            f"expected=({expected_rows}, {expected_sha256}) "
            f"actual=({pre_rows}, {pre_sha256})"
        )
    cat_conn = connect_domain("catalog", catalog_db_path)
    hasher = hashlib.sha256()
    imported = 0
    batch: list[tuple[str, str, str, int, str, str, str]] = []
    try:
        migrate_catalog(cat_conn)
        cat_conn.execute(
            "CREATE TABLE IF NOT EXISTS rag_embeddings ("
            "namespace TEXT NOT NULL, item_id TEXT NOT NULL, model_id TEXT NOT NULL, "
            "dim INTEGER NOT NULL, vec TEXT NOT NULL, content_hash TEXT NOT NULL, "
            "embedded_at TEXT NOT NULL, PRIMARY KEY (namespace, item_id, model_id)"
            ") STRICT"
        )
        cat_conn.commit()
        with gzip.open(spool_path, "rt", encoding="utf-8") as handle:
            for line in handle:
                batch.append(_parse_rag_spool_line(line))
                hasher.update(line.encode("utf-8"))
                imported += 1
                if len(batch) >= _RAG_IMPORT_BATCH_SIZE:
                    _flush_rag_catalog_batch(cat_conn, batch)
        if batch:
            _flush_rag_catalog_batch(cat_conn, batch)

        actual_sha256 = hasher.hexdigest()
        if imported != expected_rows or actual_sha256 != expected_sha256:
            raise StorageMigrationError(
                "rag_embeddings spool import verification mismatch: "
                f"expected=({expected_rows}, {expected_sha256}) "
                f"actual=({imported}, {actual_sha256})"
            )
        cat_total = _table_row_count(cat_conn, "rag_embeddings")
        if cat_total < expected_rows:
            raise StorageMigrationError(
                f"catalog.rag_embeddings row count {cat_total} "
                f"< expected {expected_rows}"
            )
        non_strict = verify_strict_tables(cat_conn)
        if non_strict:
            raise StorageMigrationError(
                f"catalog.sqlite has non-STRICT table(s): {non_strict}"
            )
        quick = cat_conn.execute("PRAGMA quick_check").fetchall()
        quick_res = "\n".join(str(r[0]) for r in quick)
        if quick_res != "ok":
            raise StorageMigrationError(
                f"catalog.sqlite failed PRAGMA quick_check: {quick_res}"
            )
        cat_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return cat_total
    finally:
        cat_conn.close()


def _inspect_rag_relocation_state(
    layout: StorageLayout,
) -> tuple[bool, int, int, int, int]:
    ws_conn = open_readonly_sqlite(layout.workstation_db_path, timeout_seconds=1.0)
    try:
        ws_uv = read_user_version(ws_conn)
        ws_tables = _list_user_tables(ws_conn)
        ws_has_rag = "rag_embeddings" in ws_tables
        ws_rag_rows = _table_row_count(ws_conn, "rag_embeddings") if ws_has_rag else 0
    finally:
        ws_conn.close()

    cat_conn = open_readonly_sqlite(layout.catalog_db_path, timeout_seconds=1.0)
    try:
        cat_uv = read_user_version(cat_conn)
        cat_tables = _list_user_tables(cat_conn)
        cat_rag_rows = (
            _table_row_count(cat_conn, "rag_embeddings")
            if "rag_embeddings" in cat_tables
            else 0
        )
    finally:
        cat_conn.close()
    return ws_has_rag, ws_rag_rows, cat_rag_rows, ws_uv, cat_uv


def _required_rag_relocation_free_bytes(
    *, ws_has_rag: bool, ws_bytes_before: int, spool_path: Path
) -> int:
    if ws_has_rag:
        return max(_RAG_MIN_FREE_BYTES, ws_bytes_before // 2 + _RAG_MIN_FREE_BYTES)
    if spool_path.is_file():
        return max(_RAG_MIN_FREE_BYTES, spool_path.stat().st_size * 3)
    return 0


def _validate_rag_relocation_preconditions(
    *,
    held_locks: list[str],
    ws_uv: int,
    cat_uv: int,
    low_disk: bool,
    free_bytes: int,
    required_free_bytes: int,
) -> None:
    if held_locks:
        raise ActiveLockError(
            "Cannot relocate rag_embeddings while active lock(s) are held: "
            f"{', '.join(held_locks)}"
        )
    if ws_uv != WORKSTATION_SCHEMA_VERSION:
        raise StorageMigrationError(
            f"Unsupported workstation user_version={ws_uv}; "
            f"expected {WORKSTATION_SCHEMA_VERSION}"
        )
    if cat_uv != CATALOG_SCHEMA_VERSION:
        raise StorageMigrationError(
            f"Unsupported catalog user_version={cat_uv}; "
            f"expected {CATALOG_SCHEMA_VERSION}"
        )
    if low_disk:
        raise StorageMigrationError(
            "Insufficient free disk space for rag_embeddings relocation: "
            f"free={free_bytes} required={required_free_bytes}"
        )


def relocate_rag_embeddings(
    layout: StorageLayout,
    *,
    dry_run: bool = True,
    repo_root: Path | None = None,
    disk_usage_fn: Callable[[Path], Any] | None = None,
) -> dict[str, object]:
    """
    Crash-resumably move ``rag_embeddings`` from ``workstation`` to ``catalog``.

    Low-peak spool order keeps extra disk usage bounded by the compressed spool
    (``< 680 MiB`` for ~1.6 GiB table):
    1. Stream ``workstation.rag_embeddings`` into a verified ``.jsonl.gz`` spool.
    2. Build & verify a fresh compact STRICT ``workstation.sqlite`` without
       ``rag_embeddings`` and swap it in to free space BEFORE ``catalog`` grows.
    3. Import the spool into ``catalog.sqlite`` in 2,000-row batches with
       ``PRAGMA wal_checkpoint(TRUNCATE)`` after each batch, verify, then clean up.
    """
    ws_path = layout.workstation_db_path
    cat_path = layout.catalog_db_path
    if not ws_path.is_file() or not cat_path.is_file():
        missing = ws_path if not ws_path.is_file() else cat_path
        raise StorageMigrationError(f"Missing required DB: {missing}")

    lock_targets: list[tuple[str, Path]] = [
        ("workstation", ws_path),
        ("catalog", cat_path),
    ]
    if layout.reference_db_path.is_file():
        lock_targets.append(("reference", layout.reference_db_path))
    held_locks = probe_active_locks(layout, lock_targets, repo_root=repo_root)
    spool_path = layout.catalog_dir / _RAG_SPOOL_FILENAME
    meta_path = layout.catalog_dir / _RAG_SPOOL_META_FILENAME

    ws_bytes_before = ws_path.stat().st_size
    cat_bytes_before = cat_path.stat().st_size
    ws_has_rag, ws_rag_rows, cat_rag_rows, ws_uv, cat_uv = (
        _inspect_rag_relocation_state(layout)
    )
    resolved_disk_usage = disk_usage_fn or shutil.disk_usage
    free_bytes = int(resolved_disk_usage(layout.catalog_dir).free)
    required_free_bytes = _required_rag_relocation_free_bytes(
        ws_has_rag=ws_has_rag,
        ws_bytes_before=ws_bytes_before,
        spool_path=spool_path,
    )
    low_disk = required_free_bytes > 0 and free_bytes < required_free_bytes

    if dry_run:
        return {
            "status": "dry_run",
            "state_root": str(layout.state_root),
            "held_locks": held_locks,
            "would_fail_active_lock": bool(held_locks),
            "workstation_user_version": ws_uv,
            "catalog_user_version": cat_uv,
            "workstation_has_rag_embeddings": ws_has_rag,
            "workstation_rag_rows": ws_rag_rows,
            "catalog_rag_rows": cat_rag_rows,
            "pending_spool": spool_path.is_file(),
            "workstation_bytes": ws_bytes_before,
            "catalog_bytes": cat_bytes_before,
            "free_bytes": free_bytes,
            "required_free_bytes": required_free_bytes,
            "would_fail_low_disk": low_disk,
        }

    _validate_rag_relocation_preconditions(
        held_locks=held_locks,
        ws_uv=ws_uv,
        cat_uv=cat_uv,
        low_disk=low_disk,
        free_bytes=free_bytes,
        required_free_bytes=required_free_bytes,
    )

    if not ws_has_rag and not spool_path.is_file():
        upgrade_conn = connect_domain("catalog", cat_path)
        try:
            migrate_catalog(upgrade_conn)
        finally:
            upgrade_conn.close()
        return {
            "status": "noop_already_relocated",
            "state_root": str(layout.state_root),
            "workstation_bytes": ws_bytes_before,
            "catalog_bytes": cat_path.stat().st_size,
            "catalog_rag_rows": cat_rag_rows,
        }

    relocated_rows = 0
    if ws_has_rag:
        relocated_rows, _sha = _spool_rag_embeddings_from_workstation(
            ws_path, spool_path, meta_path
        )
        _compact_workstation_without_rag(ws_path)
    else:
        meta = _read_rag_spool_meta(meta_path)
        if meta is None:
            raise StorageMigrationError(
                f"Pending spool {spool_path} is missing valid metadata {meta_path}"
            )
        relocated_rows = meta[0]

    cat_total = _import_rag_spool_into_catalog(cat_path, spool_path, meta_path)
    spool_path.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)
    _fsync_dir(spool_path.parent)

    return {
        "status": "completed",
        "state_root": str(layout.state_root),
        "relocated_rows": relocated_rows,
        "catalog_rag_rows": cat_total,
        "workstation_bytes_before": ws_bytes_before,
        "workstation_bytes_after": ws_path.stat().st_size,
        "catalog_bytes_before": cat_bytes_before,
        "catalog_bytes_after": cat_path.stat().st_size,
    }
