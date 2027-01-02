"""Ticket 06 (D-6) tests: five-domain layout, STRICT SQLite, migrate-v2, GFS backup."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, cast

import pytest

from goalx_backend import cli, datasets, db, schedules, storage_backup, tasks
from goalx_backend import storage_cutover as mig_v2
from goalx_backend import storage_schemas as schemas
from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    CORE_BACKUP_DOMAINS,
    StorageLayout,
)


class _FakeDiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_legacy_stack(root: Path) -> tuple[StorageLayout, mig_v2.LegacySources]:
    """Build populated legacy ops + research + checkpoint DBs under ``root``."""
    ops_path = root / "legacy-goalx.db"
    research_path = root / "legacy-research.db"
    corpus_root = root / "legacy-corpus"
    state_root = root / "v2-state"

    from apps.backend.tests.conftest import apply_legacy_v80_for_cutover_test

    ops_conn = db.connect(ops_path)
    assert apply_legacy_v80_for_cutover_test(ops_conn) == 80
    ops_conn.execute(
        "INSERT INTO competitions (id, name, created_at) "
        "VALUES (1, 'Premier League', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) "
        "VALUES (1, 'Arsenal', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) "
        "VALUES (2, 'Chelsea', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
        "away_team_id) VALUES (10, 1, '2026-12-26T15:00:00+00:00', 1, 2)"
    )
    ops_conn.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id, "
        "method, status, mapped_at, confirmed_at, evidence) "
        "VALUES (10, 'srct', '555001', 'manual', 'linked', "
        "'2026-12-25T01:00:00+00:00', '2026-12-25T01:00:00+00:00', 'manual')"
    )
    ops_conn.execute(
        "INSERT INTO bankroll_events (occurred_at, kind, amount_cny, balance_after) "
        "VALUES ('2026-12-25T02:00:00+00:00', 'deposit', 1000.0, 1000.0)"
    )
    ops_conn.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source, "
        "created_at) VALUES (10, 2, 1, 'uniform', '2026-12-25T23:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO bets (id, mode, market_kind, stake, created_at) "
        "VALUES (1, 'paper', 'fixed', 100.0, '2026-12-25T02:30:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO bet_execution_receipts "
        "(id, bet_id, outcome, decision_joint_odds, terminal_odds, slippage_odds, "
        "recorded_at) VALUES (1, 1, 'purchased', 2.10, 2.08, -0.02, "
        "'2026-12-25T02:35:00+00:00')"
    )
    ops_conn.commit()
    ops_conn.close()

    from apps.backend.tests.conftest import apply_legacy_research_for_cutover_test

    res_conn = sqlite3.connect(research_path)
    res_conn.row_factory = sqlite3.Row
    apply_legacy_research_for_cutover_test(res_conn)
    res_conn.execute(
        "INSERT INTO backtest_runs (id, label, params, status, created_at) "
        "VALUES (1, 'baseline-run', '{}', 'done', '2026-12-25T00:00:00+00:00')"
    )
    res_conn.execute(
        "INSERT INTO jc_identity_adjudications (id, subject, kind, decision, sid, "
        "reason, evidence_ref, decided_by, decided_at, supersedes) "
        "VALUES (1, '900001', 'catalog_orientation', 'confirm', '555001', "
        "'human-verified', 'ref:1', 'owner', '2026-12-25T03:00:00+00:00', NULL)"
    )
    res_conn.execute(
        "INSERT INTO jc_srct_manual_variants (id, jc_name, srct_name, evidence_ref, "
        "decided_by, decided_at, note) "
        "VALUES (1, '阿森纳', 'Arsenal FC', 'ref:2', 'owner', "
        "'2026-12-25T03:05:00+00:00', 'alias confirmed')"
    )
    res_conn.commit()
    res_conn.close()

    store = CorpusStore(corpus_root)
    store.ensure_tree()
    with store._checkpoint() as cp_conn:
        cp_conn.execute(
            "INSERT INTO dataset_watermarks (job_key, last_started_at, "
            "last_succeeded_at, last_status, last_error, missed_runs, updated_at) "
            "VALUES ('daily-capture', '2026-12-25T10:00:00+00:00', "
            "'2026-12-25T10:00:00+00:00', 'succeeded', NULL, 0, "
            "'2026-12-25T10:00:00+00:00')"
        )
        cp_conn.execute(
            "INSERT INTO corrupt_archive_quarantine "
            "(layer, provider, dataset, artifact_key, original_path, quarantine_path, "
            "byte_size, intact_rows, replayed_rows, reason, quarantined_at) "
            "VALUES ('bronze', 'srct', 'day_page', '20261225', 'bronze/a.gz', "
            "'quarantine/a.gz', 128, 0, 0, 'truncated', '2026-12-25T04:00:00+00:00')"
        )
        cp_conn.commit()
    store.close()

    layout = StorageLayout(state_root=state_root, lake_root=corpus_root)
    sources = mig_v2.LegacySources(
        ops_db_path=ops_path,
        research_db_path=research_path,
        checkpoint_db_path=corpus_root / "checkpoint.db",
    )
    return layout, sources


def _make_archive_with_timestamp(
    layout: StorageLayout,
    backup_dir: Path,
    stamp: datetime,
    *,
    profile: storage_backup.BackupProfile = "core",
) -> Path:
    receipt = storage_backup.backup_workstation(
        # 先保留全部测试输入。写入时的例行轮换不能抢先修剪 GFS 的样本。
        layout,
        profile=profile,
        backup_dir=backup_dir,
        force=True,
        policy=storage_backup.BackupPolicy(gfs_daily_keep=21),
        disk_usage_fn=lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    src_archive = Path(str(receipt["archive_path"]))
    src_checksum = Path(str(receipt["checksum_path"]))
    target_name = f"goalx-{profile}-{stamp.strftime('%Y%m%dT%H%M%S%fZ')}.tar.gz"
    dst_archive = backup_dir / target_name
    dst_checksum = backup_dir / f"{target_name}.sha256"
    src_archive.rename(dst_archive)
    hex_digest = src_checksum.read_text(encoding="utf-8").split()[0]
    dst_checksum.write_text(f"{hex_digest}  {target_name}\n", encoding="utf-8")
    src_checksum.unlink(missing_ok=True)
    return dst_archive


def test_five_domain_layout_and_rpo_pragmas(tmp_path: Path) -> None:
    layout = StorageLayout(state_root=tmp_path / "state")
    layout.ensure_dirs()
    assert layout.workstation_dir.is_dir()
    assert layout.reference_dir.is_dir()
    assert layout.catalog_dir.is_dir()
    assert layout.lake_dir.is_dir()
    assert layout.runtime_dir.is_dir()
    assert CORE_BACKUP_DOMAINS == ("workstation", "reference")

    expected_sync = {"workstation": 2, "reference": 2, "catalog": 1}  # FULL=2, NORMAL=1
    for domain in ALL_STORAGE_DOMAINS:
        conn = db.connect_domain(domain, layout.db_path(domain))
        try:
            sync_val = int(conn.execute("PRAGMA synchronous").fetchone()[0])
            jmode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            busy = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
            assert sync_val == expected_sync[domain]
            assert jmode == "wal"
            assert fk == 1
            assert busy == db.SQLITE_BUSY_TIMEOUT_MS
        finally:
            conn.close()


def test_three_pure_strict_baselines_and_version_guards(tmp_path: Path) -> None:
    layout = StorageLayout(state_root=tmp_path / "state")
    versions = schemas.init_storage_v2(layout)
    assert versions == {"workstation": 2, "reference": 2, "catalog": 2}
    # Idempotent re-init.
    assert schemas.init_storage_v2(layout) == versions

    # Disjoint partition covers all 131 active v2 domain tables (+reference.venues).
    w = schemas.DOMAIN_TABLES["workstation"]
    r = schemas.DOMAIN_TABLES["reference"]
    c = schemas.DOMAIN_TABLES["catalog"]
    assert w.isdisjoint(r)
    assert w.isdisjoint(c)
    assert r.isdisjoint(c)
    assert len(w | r | c) == 131
    assert "bet_execution_receipts" in w
    assert "fixture_notes" in w
    assert "jc_identity_adjudications" in r
    assert "jc_srct_manual_variants" in r
    assert "jc_identity_adjudications" not in c
    assert "dataset_watermarks" in c
    assert "rag_embeddings" not in c
    assert "rag_embeddings" not in w
    assert "rag_fts" in c
    assert "srct_player_impact" in c

    for domain in ALL_STORAGE_DOMAINS:
        conn = db.connect_domain(domain, layout.db_path(domain))
        try:
            assert schemas.verify_strict_tables(conn) == []
            assert schemas.read_user_version(conn) == 2
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            conn.close()

    # STRICT rejects wrong-type insert; source_match_links has contract_semantics.
    ref_conn = db.connect_reference(layout.reference_db_path)
    try:
        cols = {
            str(row["name"])
            for row in ref_conn.execute("PRAGMA table_info(source_match_links)")
        }
        assert "contract_semantics" in cols
        with pytest.raises(sqlite3.IntegrityError):
            ref_conn.execute(
                "INSERT INTO competitions (id, name, created_at) "
                "VALUES ('not-an-int', 'Bad', 't')"
            )
    finally:
        ref_conn.close()

    # Retired/future versions fail closed.
    bad_conn = sqlite3.connect(":memory:")
    bad_conn.execute("PRAGMA user_version = 99")
    with pytest.raises(db.UnsupportedHistoricalSchemaVersionError):
        schemas.migrate_workstation(bad_conn)
    bad_conn.close()

    legacy_conn = sqlite3.connect(":memory:")
    legacy_conn.row_factory = sqlite3.Row
    legacy_conn.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    legacy_conn.execute(
        "INSERT INTO schema_migrations VALUES (79, '2026-12-01T00:00:00+00:00')"
    )
    with pytest.raises(db.UnsupportedHistoricalSchemaVersionError):
        db.migrate(legacy_conn)
    legacy_conn.close()


def test_catalog_v1_additive_creates_strict_rag_embeddings(tmp_path: Path) -> None:
    """v4 Ticket 05 (Ex-C5): v1->v2 catalog upgrade drops retired rag_embeddings."""
    layout = StorageLayout(state_root=tmp_path / "state")
    schemas.init_storage_v2(layout)
    cat_conn = db.connect_catalog(layout.catalog_db_path)
    try:
        cat_conn.execute(
            "CREATE TABLE rag_embeddings ("
            "namespace TEXT NOT NULL, item_id TEXT NOT NULL, model_id TEXT NOT NULL, "
            "dim INTEGER NOT NULL, vec BLOB NOT NULL, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (namespace, item_id, model_id)) STRICT"
        )
        cat_conn.execute("PRAGMA user_version = 1")
        cat_conn.commit()
        assert schemas.migrate_catalog(cat_conn) == 2
        assert schemas.migrate_catalog(cat_conn) == 2
        cat_tables = {
            str(r[0])
            for r in cat_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "rag_embeddings" not in cat_tables
        assert "rag_fts" in cat_tables
        assert schemas.verify_strict_tables(cat_conn) == []
    finally:
        cat_conn.close()


def _assert_migrated_domain_rows(layout: StorageLayout) -> None:
    ws_conn = db.connect_workstation(layout.workstation_db_path, readonly=True)
    try:
        assert schemas.verify_strict_tables(ws_conn) == []
        row = ws_conn.execute(
            "SELECT balance_after_cents FROM bankroll_events"
        ).fetchone()
        assert row is not None
        assert int(row["balance_after_cents"]) == 100000
    finally:
        ws_conn.close()

    ref_conn = db.connect_reference(layout.reference_db_path)
    try:
        assert schemas.verify_strict_tables(ref_conn) == []
        adj = ref_conn.execute(
            "SELECT subject, kind FROM jc_identity_adjudications"
        ).fetchone()
        assert adj is not None
        assert tuple(adj) == ("900001", "catalog_orientation")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            ref_conn.execute("DELETE FROM jc_identity_adjudications WHERE id = 1")
    finally:
        ref_conn.close()

    cat_conn = db.connect_catalog(layout.catalog_db_path, readonly=True)
    try:
        assert schemas.verify_strict_tables(cat_conn) == []
        wm = cat_conn.execute("SELECT job_key FROM dataset_watermarks").fetchone()
        assert wm is not None
        assert str(wm["job_key"]) == "daily-capture"
        bt = cat_conn.execute("SELECT label FROM backtest_runs").fetchone()
        assert bt is not None
        assert str(bt["label"]) == "baseline-run"
    finally:
        cat_conn.close()


def test_migrate_storage_v2_dry_run_lock_guard_and_parity(tmp_path: Path) -> None:
    layout, sources = _seed_legacy_stack(tmp_path)

    # --dry-run creates zero files.
    plan = mig_v2.migrate_storage_v2(layout, sources, dry_run=True)
    assert plan["status"] == "dry_run"
    assert plan["adjudications_to_reference"] == 1
    assert plan["manual_variants_to_reference"] == 1
    assert not layout.state_root.exists()

    # Active flock fails closed.
    lock_file = layout.runtime_dir / "serve.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(mig_v2.ActiveLockError):
            mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # Active SQLite writer lock fails closed.
    assert sources.ops_db_path is not None
    writer = sqlite3.connect(sources.ops_db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(mig_v2.ActiveLockError):
            mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
        writer.rollback()
    finally:
        writer.close()

    # Execute full migration with parity checks.
    receipt = mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    assert receipt["status"] == "completed"
    assert receipt["adjudications_migrated"] == 1
    assert receipt["manual_variants_migrated"] == 1

    # Refuses overwrite without --force.
    with pytest.raises(mig_v2.StorageMigrationError):
        mig_v2.migrate_storage_v2(layout, sources, dry_run=False)

    _assert_migrated_domain_rows(layout)
    assert sources.ops_db_path.is_file()
    assert sources.research_db_path is not None
    assert sources.research_db_path.is_file()


def test_migrate_storage_v2_rejects_unmapped_table(tmp_path: Path) -> None:
    layout, sources = _seed_legacy_stack(tmp_path)
    assert sources.ops_db_path is not None
    conn = sqlite3.connect(sources.ops_db_path)
    conn.execute("CREATE TABLE rogue_unknown_table (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    with pytest.raises(mig_v2.UnmappedTableError, match="rogue_unknown_table"):
        mig_v2.migrate_storage_v2(layout, sources, dry_run=True)


def test_migrate_storage_v2_ignores_sqlite_recover_lost_and_found(
    tmp_path: Path,
) -> None:
    layout, sources = _seed_legacy_stack(tmp_path)
    assert sources.ops_db_path is not None
    conn = sqlite3.connect(sources.ops_db_path)
    conn.execute(
        "CREATE TABLE lost_and_found("
        "rootpgno INTEGER, pgno INTEGER, nfield INTEGER, id INTEGER, c0)"
    )
    conn.execute("INSERT INTO lost_and_found VALUES (1, 2, 1, 1, 'orphan')")
    conn.commit()
    conn.close()

    dry = mig_v2.migrate_storage_v2(layout, sources, dry_run=True)
    assert dry["status"] == "dry_run"

    done = mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    assert done["status"] == "completed"
    _assert_migrated_domain_rows(layout)
    for db_path in (
        layout.workstation_db_path,
        layout.reference_db_path,
        layout.catalog_db_path,
    ):
        dst = sqlite3.connect(db_path)
        try:
            row = dst.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='lost_and_found'"
            ).fetchone()
            assert row is None
        finally:
            dst.close()


def test_backup_dedup_space_breaker_config_error_and_gfs(tmp_path: Path) -> None:
    layout, sources = _seed_legacy_stack(tmp_path)
    mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    backup_dir = layout.resolved_backup_dir

    # Open WAL writer concurrently during online backup.
    writer = db.connect_workstation(layout.workstation_db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        first = storage_backup.backup_workstation(
            layout,
            profile="core",
            backup_dir=backup_dir,
            disk_usage_fn=lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
        )
        writer.rollback()
    finally:
        writer.close()

    assert first["status"] == "completed"
    assert first["included_dbs"] == ["workstation", "reference"]
    archive_path = Path(str(first["archive_path"]))
    assert archive_path.is_file()
    assert Path(str(first["checksum_path"])).is_file()
    verified = storage_backup.verify_backup_archive(archive_path)
    assert verified["ok"] is True
    assert verified["verified_dbs"] == ["workstation", "reference"]

    # Skip-if-unchanged produces zero new archive files.
    second = storage_backup.backup_workstation(
        layout,
        profile="core",
        backup_dir=backup_dir,
        disk_usage_fn=lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    assert second["status"] == "skipped_unchanged"
    assert second["skipped_unchanged"] is True
    assert len(list(backup_dir.glob("goalx-core-*.tar.gz"))) == 1

    # Unknown DB env var fails closed & invokes alert callback.
    alerts: list[tuple[str, str]] = []
    with pytest.raises(storage_backup.BackupConfigError):
        storage_backup.backup_workstation(
            layout,
            profile="core",
            env_enabled_dbs="workstation,nonexistent",
            backup_dir=backup_dir,
            on_failure_alert=lambda t, m: alerts.append((t, m)),
        )
    assert alerts
    assert alerts[0][0] == "backup_config_error"
    # Config typo must NOT overwrite healthy latest-receipt.json.
    receipt_data = cast(
        "dict[str, object]",
        json.loads((backup_dir / "latest-receipt.json").read_text(encoding="utf-8")),
    )
    assert receipt_data["status"] == "skipped_unchanged"

    # Low disk free space fails closed & writes failed receipt.
    alerts.clear()
    with pytest.raises(storage_backup.BackupSpaceError):
        storage_backup.backup_workstation(
            layout,
            profile="core",
            backup_dir=backup_dir,
            force=True,
            disk_usage_fn=lambda _p: _FakeDiskUsage(1024, 1020, 4),
            on_failure_alert=lambda t, m: alerts.append((t, m)),
        )
    assert alerts
    assert alerts[0][0] == "backup_failed"

    # GFS retention keeps newest 7 daily + 4 weekly and enforces byte cap (>=2 kept).
    gfs_dir = tmp_path / "gfs"
    gfs_dir.mkdir()
    base = datetime(2026, 12, 25, 23, 45, 0, tzinfo=UTC)
    for days_ago in range(15):
        _make_archive_with_timestamp(layout, gfs_dir, base - timedelta(days=days_ago))
    # Also add 3 older weekly snapshots.
    for weeks_ago in (4, 5, 6):
        _make_archive_with_timestamp(layout, gfs_dir, base - timedelta(weeks=weeks_ago))

    assert len(list(gfs_dir.glob("goalx-core-*.tar.gz"))) == 18
    pruned, retained_count, _total_bytes = storage_backup.prune_backups(
        gfs_dir,
        "core",
        storage_backup.BackupPolicy(
            max_dir_bytes=500 * 1024 * 1024,
            gfs_daily_keep=7,
            gfs_weekly_keep=4,
            min_keep_archives=2,
        ),
    )
    assert len(pruned) > 0
    # At most 7 daily + distinct weekly slots (some days overlap ISO weeks).
    assert retained_count <= 11
    assert retained_count >= 7

    # Tiny byte cap still retains at least min_keep_archives=2.
    _pruned2, retained2, _ = storage_backup.prune_backups(
        gfs_dir,
        "core",
        storage_backup.BackupPolicy(max_dir_bytes=1, min_keep_archives=2),
    )
    assert retained2 == 2


def test_restore_integrity_tar_safety_lock_guard_and_untouched(tmp_path: Path) -> None:
    layout, sources = _seed_legacy_stack(tmp_path)
    mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    receipt = storage_backup.backup_workstation(
        layout,
        profile="core",
        disk_usage_fn=lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    archive = Path(str(receipt["archive_path"]))

    # Tampered checksum rejected.
    tampered_archive = tmp_path / "tampered.tar.gz"
    tampered_archive.write_bytes(archive.read_bytes())
    tampered_sha = tmp_path / "tampered.tar.gz.sha256"
    tampered_sha.write_text("0" * 64 + "  tampered.tar.gz\n", encoding="utf-8")
    with pytest.raises(storage_backup.RestoreIntegrityError, match="SHA-256 mismatch"):
        storage_backup.verify_backup_archive(tampered_archive)

    # Path traversal archive rejected.
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo("../escape.txt")
        payload = b"bad"
        info.size = len(payload)
        import io

        tf.addfile(info, io.BytesIO(payload))
    digest = storage_backup._sha256_file(evil_tar).removeprefix("sha256:")
    tmp_path.joinpath("evil.tar.gz.sha256").write_text(
        f"{digest}  evil.tar.gz\n", encoding="utf-8"
    )
    with pytest.raises(storage_backup.RestoreIntegrityError, match="escapes"):
        storage_backup.verify_backup_archive(evil_tar)

    # Active SQLite writer blocks restore fail-closed.
    writer = db.connect_workstation(layout.workstation_db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(storage_backup.RestoreLockError):
            storage_backup.restore_workstation(archive, layout)
        writer.rollback()
    finally:
        writer.close()

    # Restore to clean drill root reports restored_dbs & untouched_dbs=("catalog",).
    drill_layout = StorageLayout(state_root=tmp_path / "drill")
    restored = storage_backup.restore_workstation(archive, drill_layout)
    assert restored["status"] == "completed"
    assert restored["restored_dbs"] == ["workstation", "reference"]
    assert restored["untouched_dbs"] == ["catalog"]
    assert drill_layout.workstation_db_path.is_file()
    assert drill_layout.reference_db_path.is_file()
    assert not drill_layout.catalog_db_path.exists()


def test_core_backup_task_schedule_and_cli_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        storage_backup.shutil,
        "disk_usage",
        lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    # Isolate repo_root lock check to tmp_path so tests do not collide with a
    # live workstation `.scratch/serve.lock` on the host machine.
    real_check_locks = mig_v2.check_active_locks
    monkeypatch.setattr(
        mig_v2,
        "check_active_locks",
        lambda layout, sources, **_kw: real_check_locks(
            layout, sources, repo_root=tmp_path
        ),
    )
    # Pre-cutover cleanly skips without raising.
    empty_settings = Settings(state_root=tmp_path / "unmigrated")
    assert tasks.core_backup(empty_settings)["status"] == "skipped_unmigrated"

    # Registered in daily schedules right after daily-wrap.
    jobs = schedules.build_jobs()
    assert "core-backup" in jobs
    assert jobs["core-backup"].cron == "45 23 * * *"
    assert jobs["core-backup"].timezone == "Asia/Shanghai"
    assert "core-backup" in datasets.resume_names()

    layout, sources = _seed_legacy_stack(tmp_path)
    assert (
        cli.main(
            [
                "migrate-storage-v2",
                "--state-root",
                str(layout.state_root),
                "--db-path",
                str(sources.ops_db_path),
                "--research-db-path",
                str(sources.research_db_path),
                "--corpus-root",
                str(layout.lake_dir),
                "--yes",
            ]
        )
        == 0
    )
    mig_out = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert mig_out["status"] == "completed"

    assert (
        cli.main(
            [
                "ops",
                "backup-core",
                "--state-root",
                str(layout.state_root),
                "--profile",
                "core",
                "--min-free-bytes",
                "1",
            ]
        )
        == 0
    )
    bk_out = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert bk_out["status"] == "completed"
    archive_str = str(bk_out["archive_path"])

    assert cli.main(["ops", "verify-backup", "--archive", archive_str]) == 0
    vf_out = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert vf_out["ok"] is True

    # Also invoke tasks.core_backup directly (hits skipped_unchanged).
    migrated_settings = Settings(
        state_root=layout.state_root,
        corpus_root=layout.lake_dir,
        backup_min_free_bytes=1,
    )
    assert tasks.core_backup(migrated_settings)["status"] == "skipped_unchanged"
    # Use Callable annotation check cleanly.
    cb: Callable[..., dict[str, object]] = tasks.core_backup
    assert callable(cb)


def test_review_blocker_regressions(tmp_path: Path) -> None:
    """Regressions for all 3-axis review Blockers (#1-#5)."""
    # Blocker #1: tm_snap_transfers preserves NULL from_club_id / to_club_id.
    layout, sources = _seed_legacy_stack(tmp_path)
    assert sources.research_db_path is not None
    rconn = sqlite3.connect(sources.research_db_path)
    rconn.execute(
        "INSERT INTO tm_snap_transfers "
        "(player_id, transfer_date, from_club_id, to_club_id, player_name) "
        "VALUES (42, '2026-07-01', NULL, NULL, 'Free Agent')"
    )
    rconn.commit()
    rconn.close()
    receipt = mig_v2.migrate_storage_v2(layout, sources, dry_run=False)
    assert receipt["status"] == "completed"
    cat = db.connect_catalog(layout.catalog_db_path, readonly=True)
    assert (
        "tm_snap_transfers"
        not in cat.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    )

    # Blocker #2: single missing RPO=0 core DB MUST fail closed, never skip.
    partial_root = tmp_path / "partial-core"
    partial_layout = StorageLayout(state_root=partial_root)
    schemas.init_storage_v2(partial_layout)
    partial_layout.reference_db_path.unlink()
    partial_settings = Settings(
        state_root=partial_root,
        alert_macos_enabled=False,
    )
    with pytest.raises(storage_backup.BackupError, match="reference"):
        tasks.core_backup(partial_settings)

    # Blocker #3: all-missing legacy sources fail closed instead of empty DBs.
    empty_sources = mig_v2.LegacySources(
        ops_db_path=tmp_path / "typo-goalx.db",
        research_db_path=tmp_path / "typo-research.db",
        checkpoint_db_path=tmp_path / "typo-checkpoint.db",
    )
    with pytest.raises(mig_v2.StorageMigrationError, match="No legacy source"):
        mig_v2.migrate_storage_v2(
            StorageLayout(state_root=tmp_path / "never-created"),
            empty_sources,
            dry_run=False,
        )

    # Blocker #5: corrupt manifest.json raises RestoreIntegrityError.
    corrupt_tar = tmp_path / "corrupt-manifest.tar.gz"
    import io

    with tarfile.open(corrupt_tar, "w:gz") as tf:
        payload = b"{not valid json"
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    digest = storage_backup._sha256_file(corrupt_tar).removeprefix("sha256:")
    tmp_path.joinpath("corrupt-manifest.tar.gz.sha256").write_text(
        f"{digest}  corrupt-manifest.tar.gz\n", encoding="utf-8"
    )
    with pytest.raises(storage_backup.RestoreIntegrityError, match="Corrupt archive"):
        storage_backup.verify_backup_archive(corrupt_tar)

    # Explicit empty --dbs "" raises BackupConfigError instead of default fallback.
    with pytest.raises(storage_backup.BackupConfigError):
        storage_backup.resolve_enabled_dbs("core", dbs=[""])


def test_core_backup_snapshots_active_legacy_db_over_stale_v2_clone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Active legacy goalx.db newer than frozen v2 clone MUST be backed up."""
    monkeypatch.setattr(
        storage_backup.shutil,
        "disk_usage",
        lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    state_root = tmp_path / "data"
    state_root.mkdir()
    legacy_ops = state_root / "goalx.db"
    legacy_res = state_root / "goalx-research.db"
    ops_conn = db.connect(legacy_ops)
    db.migrate(ops_conn)
    ops_conn.execute(
        "INSERT INTO bankroll_events "
        "(occurred_at, kind, amount_cents, balance_after_cents) "
        "VALUES ('2026-12-26T09:00:00+00:00', 'deposit', 50000, 50000)"
    )
    ops_conn.commit()
    ops_conn.close()
    res_conn = db.connect_research(legacy_res)
    res_conn.close()

    layout = StorageLayout(state_root=state_root, lake_root=tmp_path / "lake")
    schemas.init_storage_v2(layout)
    old_ts = datetime(2026, 12, 25, 17, 43, tzinfo=UTC).timestamp()
    os.utime(layout.workstation_db_path, (old_ts, old_ts))
    os.utime(layout.reference_db_path, (old_ts, old_ts))

    settings = Settings(
        db_path=legacy_ops,
        research_db_path=legacy_res,
        corpus_root=tmp_path / "lake",
        state_root=state_root,
        backup_dir=tmp_path / "backups",
        backup_min_free_bytes=1,
    )
    receipt = tasks.core_backup(settings)
    assert receipt["status"] == "completed"
    assert receipt["included_dbs"] == ["legacy_ops", "legacy_research"]
    archive_path = Path(str(receipt["archive_path"]))
    assert archive_path.is_file()
    second = tasks.core_backup(settings)
    assert second["status"] == "skipped_unchanged"
    assert second["included_dbs"] == ["legacy_ops", "legacy_research"]

    verified = storage_backup.verify_backup_archive(archive_path)
    assert verified["ok"] is True
    assert verified["verified_dbs"] == ["legacy_ops", "legacy_research"]

    drill_root = tmp_path / "drill"
    restored = storage_backup.restore_workstation(
        archive_path, StorageLayout(state_root=drill_root)
    )
    assert restored["restored_dbs"] == ["legacy_ops", "legacy_research"]
    assert not (drill_root / "workstation").exists()
    drill_conn = db.connect(drill_root / "goalx.db")
    try:
        row = drill_conn.execute(
            "SELECT kind, amount_cents FROM bankroll_events"
        ).fetchone()
    finally:
        drill_conn.close()
    assert row is not None
    assert tuple(row) == ("deposit", 50000)


def test_parse_half_ah_quotes_gbk_and_orphan_watermarks(tmp_path: Path) -> None:
    """Verify GBK/GB18030 decoding for Source T AH HTML and watermark recovery."""
    from goalx_backend.data.ingest import srct

    html = (
        "<table><tr><td>半场</td><td>0.92</td><td>平手/半球</td>"
        "<td>0.95</td><td>2026-12-26 10:00</td></tr></table>"
    ).encode("gbk")
    quotes = srct.parse_half_ah_quotes(html)
    assert len(quotes) == 1
    assert quotes[0]["label"] == "半场"
    assert quotes[0]["home_water"] == "0.92"

    store = CorpusStore(tmp_path / "corpus")
    try:
        store.record_job_start(
            "draw-results-sync", started_at="2026-12-25T21:30:00+00:00"
        )
        mode = str(
            store._checkpoint().execute("PRAGMA journal_mode").fetchone()[0]
        ).lower()
        assert mode == "wal"
        recovered = store.recover_orphaned_running_watermarks(
            recovered_at="2026-12-26T00:00:00+00:00"
        )
        assert recovered == ["draw-results-sync"]
        wm = store.list_watermarks()["draw-results-sync"]
        assert wm["last_status"] == "interrupted"
    finally:
        store.close()


def test_migrate_upgrades_pre_iteration_v80_idempotently(tmp_path: Path) -> None:
    """Fresh Schema v2 DB natively includes receipts/contract_semantics idempotently."""
    conn = db.connect(tmp_path / "legacy_v80.db")
    try:
        assert db.migrate(conn) == 2
        assert db.table_exists(conn, "bet_execution_receipts")
        cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(source_match_links)").fetchall()
        }
        assert "contract_semantics" in cols
        # Second pass is a pure read-only no-op.
        assert db.migrate(conn) == 2
    finally:
        conn.close()


def test_gfs_prunes_intraday_duplicates_and_upgrades_v1_catalog_remat_state(
    tmp_path: Path,
) -> None:
    """Intra-day duplicate backups prune when older days exist; Day-1 keeps floor=2."""
    layout, sources = _seed_legacy_stack(tmp_path)
    mig_v2.migrate_storage_v2(layout, sources, dry_run=False)

    # Day-1 only: two intra-day backups both survive to honor min_keep_archives=2.
    day1_dir = tmp_path / "day1_gfs"
    day1_dir.mkdir()
    _make_archive_with_timestamp(
        layout, day1_dir, datetime(2026, 12, 29, 2, 51, 0, tzinfo=UTC)
    )
    _make_archive_with_timestamp(
        layout, day1_dir, datetime(2026, 12, 29, 3, 6, 0, tzinfo=UTC)
    )
    pruned_d1, kept_d1, _ = storage_backup.prune_backups(
        day1_dir,
        "core",
        storage_backup.BackupPolicy(min_keep_archives=2),
    )
    assert pruned_d1 == ()
    assert kept_d1 == 2

    # Once prior distinct days exist, older same-day duplicate is pruned cleanly.
    seed_dir = tmp_path / "seed_gfs"
    seed_dir.mkdir()
    for extra_dt in (
        datetime(2026, 12, 27, 15, 45, 0, tzinfo=UTC),
        datetime(2026, 12, 26, 15, 45, 0, tzinfo=UTC),
    ):
        built = _make_archive_with_timestamp(layout, seed_dir, extra_dt)
        built_sha = built.with_name(f"{built.name}.sha256")
        built.rename(day1_dir / built.name)
        built_sha.rename(day1_dir / built_sha.name)
    pruned_multi, kept_multi, _ = storage_backup.prune_backups(
        day1_dir,
        "core",
        storage_backup.BackupPolicy(min_keep_archives=2),
    )
    assert len(pruned_multi) == 1
    assert "20261229T025100000000Z" in pruned_multi[0]
    assert kept_multi == 3

    # Pre-existing v1 catalog.sqlite auto-adds pending_repairs / repair_seq columns.
    old_cat = sqlite3.connect(tmp_path / "old_catalog.sqlite")
    try:
        old_cat.execute(
            "CREATE TABLE srct_remat_state ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "watermark TEXT NOT NULL, last_rowid INTEGER NOT NULL, "
            "bronze_sid_counts TEXT NOT NULL, updated_at TEXT NOT NULL) STRICT"
        )
        old_cat.execute("PRAGMA user_version = 1")
        old_cat.commit()
        assert schemas.migrate_catalog(old_cat) == 2
        cols = {
            str(r[1])
            for r in old_cat.execute("PRAGMA table_info(srct_remat_state)").fetchall()
        }
        assert {"pending_repairs", "repair_seq"} <= cols
    finally:
        old_cat.close()


def test_backup_artifacts_incremental_and_volume_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v4 Ticket 01 (Ex-C1): incremental artifact sync, restore, and st_dev check."""
    import gzip
    import shutil
    from types import SimpleNamespace

    obs_dir = tmp_path / "obs"
    obs_dir.mkdir(parents=True)
    for i in range(3):
        with gzip.open(obs_dir / f"obs-{i}.json.gz", "wt", encoding="utf-8") as fh:
            fh.write(f'{{"seq": {i}}}\n')
    cal_path = tmp_path / "calibration.json"
    cal_path.write_text('{"version": "v1"}\n', encoding="utf-8")

    layout = StorageLayout(
        state_root=tmp_path / "state",
        backup_dir=tmp_path / "backups",
        observations_dir=obs_dir,
        calibration_artifact_path=cal_path,
    )
    schemas.init_storage_v2(layout)
    big_disk = lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12)  # noqa: E731

    first = storage_backup.backup_workstation(
        layout, profile="core", disk_usage_fn=big_disk
    )
    assert first["artifacts_copied"] == 4
    assert first["artifacts_skipped"] == 0

    # Add 1 new observation -> second backup copies ONLY the new file.
    with gzip.open(obs_dir / "obs-3.json.gz", "wt", encoding="utf-8") as fh:
        fh.write('{"seq": 3}\n')
    second = storage_backup.backup_workstation(
        layout, profile="core", disk_usage_fn=big_disk
    )
    assert second["artifacts_copied"] == 1
    assert second["artifacts_skipped"] == 4

    archive_path = Path(str(second["archive_path"]))
    verified = storage_backup.verify_backup_archive(archive_path)
    assert verified["ok"] is True

    # Simulate loss of observations dir and restore from backup.
    shutil.rmtree(obs_dir)
    cal_path.unlink()
    restored = storage_backup.restore_workstation(archive_path, layout)
    restored_artifacts = restored["restored_artifacts"]
    assert isinstance(restored_artifacts, list)
    assert len(restored_artifacts) == 5
    assert (obs_dir / "obs-3.json.gz").is_file()
    assert cal_path.is_file()

    # Same volume -> warn / same_volume_backup_risk.
    same_vol = storage_backup.check_backup_volume_isolation(
        layout.state_root, layout.resolved_backup_dir
    )
    assert same_vol["status"] == "warn"
    assert same_vol["reason"] == "same_volume_backup_risk"

    # Different volume st_dev -> ok.
    real_stat = Path.stat

    def _fake_stat(self: Path, *, follow_symlinks: bool = True):
        st = real_stat(self, follow_symlinks=follow_symlinks)
        if str(self).endswith("backups"):
            return SimpleNamespace(st_dev=st.st_dev + 999)
        return st

    monkeypatch.setattr(Path, "stat", _fake_stat)
    diff_vol = storage_backup.check_backup_volume_isolation(
        layout.state_root, layout.resolved_backup_dir
    )
    assert diff_vol["status"] == "ok"
    assert diff_vol["reason"] is None


def _seed_minimal_v1_layout(
    state_root: Path,
    *,
    with_hist: bool = False,
    retired_domain: str = "catalog",
    retired_table: str = "tm_snap_players",
) -> StorageLayout:
    layout = StorageLayout(state_root=state_root)
    for dom in ("workstation", "reference", "catalog"):
        db_file = layout.db_path(dom)
        db_file.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(db_file)
        c.execute(
            "CREATE TABLE schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
        )
        c.execute(
            "INSERT INTO schema_migrations VALUES (1, '2026-12-25T00:00:00+00:00')"
        )
        if with_hist and dom == "reference":
            c.execute(
                "CREATE TABLE hist_matches (id INTEGER PRIMARY KEY, "
                "competition TEXT NOT NULL, season TEXT NOT NULL, "
                "match_date TEXT NOT NULL, home_team TEXT NOT NULL, "
                "away_team TEXT NOT NULL, fthg INTEGER NOT NULL, "
                "ftag INTEGER NOT NULL, ftr TEXT NOT NULL) STRICT"
            )
            c.execute(
                "INSERT INTO hist_matches VALUES "
                "(1, 'E0', '2025-26', '2026-01-10', 'Arsenal', 'Chelsea', 2, 1, 'H')"
            )
        if dom == retired_domain:
            c.execute(
                f"CREATE TABLE {retired_table} "
                "(player_id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT"
            )
            c.execute(f"INSERT INTO {retired_table} VALUES (42, 'Sample Player')")
        c.execute("PRAGMA user_version = 1")
        c.commit()
        c.close()
    return layout


def test_connect_and_migrate_v2_honor_configured_corpus_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        storage_backup.shutil,
        "disk_usage",
        lambda _p: _FakeDiskUsage(10**12, 0, 10**12),
    )
    state_root = tmp_path / "state"
    external_lake = tmp_path / "external-lake"
    backup_dir = tmp_path / "backups"
    layout = _seed_minimal_v1_layout(
        state_root,
        with_hist=True,
        retired_domain="catalog",
        retired_table="tm_snap_players",
    )

    monkeypatch.setenv("GOALX_STATE_ROOT", str(state_root))
    monkeypatch.setenv("GOALX_DB_PATH", str(layout.workstation_db_path))
    monkeypatch.setenv("GOALX_RESEARCH_DB_PATH", str(layout.catalog_db_path))
    monkeypatch.setenv("GOALX_STORAGE_MODE", "v2")
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(external_lake))
    monkeypatch.setenv("GOALX_BACKUP_DIR", str(backup_dir))

    # Exercise _connection_v2_layout() directly via connect_reference/catalog.
    ref_conn = db.connect_reference(layout.reference_db_path)
    try:
        assert db.migrate(ref_conn) == 2
    finally:
        ref_conn.close()
    cat_conn = db.connect_catalog(layout.catalog_db_path)
    try:
        assert db.migrate_research(cat_conn) == 2
    finally:
        cat_conn.close()
    ws_conn = db.connect(writable_peers=True)
    try:
        assert db.migrate(ws_conn) == 2
        from goalx_backend.data import results as rs_store

        assert (
            rs_store.hist_matches_parquet_path(ws_conn)
            == external_lake / "silver" / "fdhist" / "hist_matches" / "compact.parquet"
        )
        assert len(rs_store.hist_all_dicts(ws_conn)) == 1
    finally:
        ws_conn.close()

    hist_pq = external_lake / "silver" / "fdhist" / "hist_matches" / "compact.parquet"
    archived_pq = external_lake / "archive" / "tm_snap_players.parquet"
    assert hist_pq.is_file()
    assert archived_pq.is_file()
    assert not (state_root / "lake").exists()

    # Unconfigured v2 root (and default relative state_root when db_path is already
    # canonical v2) must stay strictly isolated from external_lake.
    monkeypatch.delenv("GOALX_STATE_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    other_root = tmp_path / "data"
    other_layout = _seed_minimal_v1_layout(
        other_root,
        retired_domain="reference",
        retired_table="understat_matches",
    )
    other_conn = db.connect(other_layout.workstation_db_path, writable_peers=True)
    try:
        assert db.migrate(other_conn) == 2
    finally:
        other_conn.close()

    assert (other_root / "lake" / "archive" / "understat_matches.parquet").is_file()
    assert not (external_lake / "archive" / "understat_matches.parquet").exists()


def test_extract_venues_from_srct_archive_reads_meta_venue(tmp_path: Path) -> None:
    from goalx_backend.data import venues as venues_mod

    class _FakeBronze:
        def iter_bronze_lines(
            self, provider: str, dataset: str, *, limit_bytes: int | None = None
        ):
            del provider, dataset, limit_bytes
            return iter(
                [
                    json.dumps(
                        {"payload": {"meta": {"venue": "Emirates Stadium"}}},
                        ensure_ascii=False,
                    )
                ]
            )

    ref_conn = db.connect_reference(tmp_path / "reference" / "reference.sqlite")
    try:
        db.migrate(ref_conn)
        assert venues_mod.extract_venues_from_srct_archive(_FakeBronze(), ref_conn) == {
            "unique_labels": 1,
            "matched": 1,
            "unmatched": 0,
        }
    finally:
        ref_conn.close()
