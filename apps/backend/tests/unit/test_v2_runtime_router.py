"""Tests for Ticket 03 five-domain v2 runtime ATTACH router and DuckDB bridge."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import polars as pl
import pytest
from fastapi.testclient import TestClient

from goalx_backend import db, storage_schemas, tasks
from goalx_backend import storage_cutover as storage_migration_v2
from goalx_backend.betting.ledger_audit import audit_ledger
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, corpus_store
from goalx_backend.data.ingest import srct, srct_silver
from goalx_backend.evaluation import rag, research_audit
from goalx_backend.main import create_app
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    CORE_BACKUP_DOMAINS,
    StorageLayout,
    infer_domain_layout,
)


def _build_v2_fixture(tmp_path: Path) -> tuple[StorageLayout, Settings]:
    """Build a legacy 3-DB stack, migrate it to v2 STRICT, and return Settings."""
    legacy_ops = tmp_path / "legacy-goalx.db"
    legacy_res = tmp_path / "legacy-research.db"
    corpus_root = tmp_path / "lake"
    state_root = tmp_path / "state"

    from apps.backend.tests.conftest import apply_legacy_v80_for_cutover_test

    ops_conn = db.connect(legacy_ops)
    assert apply_legacy_v80_for_cutover_test(ops_conn) == 80
    ops_conn.execute(
        "INSERT INTO competitions (id, name, tier, odds_api_sport_key, created_at) "
        "VALUES (1, '英超', 'tier1', 'soccer_epl', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) "
        "VALUES (1, '阿森纳', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) "
        "VALUES (2, '切尔西', '2026-12-25T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
        "away_team_id) VALUES (10, 1, '2026-12-29T15:00:00+00:00', 1, 2)"
    )
    ops_conn.execute(
        "INSERT INTO hist_matches (id, competition, season, match_date, home_team, "
        "away_team, fthg, ftag, ftr) "
        "VALUES (1, 'E0', '2025-26', '2026-01-10', 'Arsenal', 'Chelsea', 2, 1, 'H')"
    )
    ops_conn.execute(
        "INSERT INTO understat_matches (id, match_id, league, season, datetime_utc, "
        "home_team_id, home_team, away_team_id, away_team, is_result, goals_home, "
        "goals_away, xg_home, xg_away, first_seen_at, observed_at) "
        "VALUES (1, 'u1', 'EPL', '2025', '2026-01-10T15:00:00+00:00', "
        "'1', 'Arsenal', '2', 'Chelsea', 1, 2, 1, 1.8, 0.9, "
        "'2026-01-11T00:00:00+00:00', '2026-01-11T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO prematch_standings (sid, league, season, kickoff, team_id, "
        "team_name, pts_home_pre, pts_away_pre, pts_total_pre, played_pre, "
        "matchday_index, rank_total_pre, tie_flag, snapshot_observed_at, rebuilt_at) "
        "VALUES ('555001', 'EPL', '2025', '2026-12-29T15:00:00+00:00', '1', 'Arsenal', "
        "12, 11, 23, 10, 10, 1, 0, '2026-12-28T00:00:00+00:00', "
        "'2026-12-28T00:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO face_derive_state (face, rebuilt_at, stats) "
        "VALUES ('prematch_standings', '2026-12-28T00:00:00+00:00', '{\"rows\":1}')"
    )
    ops_conn.execute(
        "INSERT INTO bets (id, mode, market_kind, stake, created_at) "
        "VALUES (1, 'paper', 'fixed', 10.0, '2026-12-25T02:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO settlements (id, bet_id, status, stake, payout, profit, "
        "detail, computed_at) VALUES (1, 1, 'won', 10.0, 20.0, 10.0, '{}', "
        "'2026-12-26T02:00:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO settlement_revisions (id, settlement_id, previous, replacement, "
        "reason, recorded_at) VALUES (1, 1, '{}', '{}', 'init', "
        "'2026-12-26T02:05:00+00:00')"
    )
    ops_conn.execute(
        "INSERT INTO rag_embeddings (namespace, item_id, model_id, dim, vec, "
        "content_hash, embedded_at) VALUES ('lesson', 'L-01', 'm1', 2, '[1.0, 0.0]', "
        "'h1', '2026-12-26T00:00:00+00:00')"
    )
    ops_conn.commit()
    ops_conn.close()

    from apps.backend.tests.conftest import apply_legacy_research_for_cutover_test

    res_conn = sqlite3.connect(legacy_res)
    res_conn.row_factory = sqlite3.Row
    apply_legacy_research_for_cutover_test(res_conn)
    res_conn.execute(
        "INSERT INTO jc_srct_catalog (jc_match_id, sid, league_jc, league_srct, "
        "season, home_jc, away_jc, home_srct, away_srct, last_change_date, "
        "kickoff_date, method, tier, status, cause, score_check, strict, meta, "
        "built_at) "
        "VALUES ('900001', '555001', '英超', 'EPL', '2025-26', '阿森纳', '切尔西', "
        "'阿森纳', '切尔西', '2026-12-28', '2026-12-29', 'exact', 'tier1', 'linked', "
        "'exact', 'match', 1, '{}', '2026-12-25T00:00:00+00:00')"
    )
    res_conn.execute(
        "INSERT INTO jc_identity_adjudications (id, subject, kind, decision, sid, "
        "reason, evidence_ref, decided_by, decided_at, supersedes) "
        "VALUES (1, '900001', 'catalog_orientation', 'confirm', '555001', "
        "'verified', 'ref:1', 'owner', '2026-12-25T01:00:00+00:00', NULL)"
    )
    res_conn.commit()
    res_conn.close()

    legacy_store = corpus_store.CorpusStore(corpus_root)
    legacy_store.ensure_tree()
    legacy_store.close()

    parquet_dir = corpus_store.CorpusStore.silver_dir(
        corpus_root, srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET
    )
    parquet_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "sid": ["555001"],
            "league": ["EPL"],
            "home_goals": [2],
            "away_goals": [1],
        }
    ).write_parquet(parquet_dir / "part-0.parquet")

    layout = StorageLayout(state_root=state_root, lake_root=corpus_root)
    sources = storage_migration_v2.LegacySources(
        ops_db_path=legacy_ops,
        research_db_path=legacy_res,
        checkpoint_db_path=corpus_root / "checkpoint.db",
    )
    report = storage_migration_v2.migrate_storage_v2(layout, sources, dry_run=False)
    assert report["status"] == "completed"

    settings = Settings(
        state_root=state_root,
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=corpus_root,
        backup_dir=state_root / "backups" / "workstation",
        backup_min_free_bytes=1024,
    )
    return layout, settings


def test_infer_domain_layout_only_matches_canonical_v2_paths(tmp_path: Path) -> None:
    layout = StorageLayout(state_root=tmp_path / "data")
    assert infer_domain_layout(tmp_path / "goalx.db") is None
    assert infer_domain_layout(tmp_path / "workstation.sqlite") is None
    assert infer_domain_layout(layout.workstation_db_path) == ("workstation", layout)
    assert infer_domain_layout(layout.reference_db_path) == ("reference", layout)
    assert infer_domain_layout(layout.catalog_db_path) == ("catalog", layout)


def test_v2_attach_router_and_readonly_isolation(tmp_path: Path) -> None:
    layout, _settings = _build_v2_fixture(tmp_path)
    _assert_workstation_default_ro_and_writable_peers(layout)
    _assert_readonly_and_research_isolation(layout)


def _assert_workstation_default_ro_and_writable_peers(layout: StorageLayout) -> None:

    conn = db.connect(layout.workstation_db_path)
    try:
        assert db.table_exists(conn, "bets") is True
        assert db.table_exists(conn, "fixtures") is True
        assert db.table_exists(conn, "jc_srct_catalog") is True
        assert db.table_exists(conn, "nonexistent_table_xyz") is False
        assert db.table_sql(conn, "fixtures") is not None
        assert db.trigger_sqls(conn, ("settlement_revisions_no_delete",))
        assert db.migrate(conn) == storage_schemas.WORKSTATION_SCHEMA_VERSION
        # Default writable workstation attaches peers strictly read-only.
        assert conn.execute("PRAGMA main.synchronous").fetchone()[0] == 2
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO reference.teams (id, canonical_name, created_at) "
                "VALUES (98, 'Blocked', '2026-12-29T00:00:00+00:00')"
            )
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "DELETE FROM catalog.face_derive_state "
                "WHERE face = 'prematch_standings'"
            )
        audit = audit_ledger(conn)
        assert audit["schema_version"] == 2
        assert len(audit["revision_history"]["settlement_revisions"]) == 1
    finally:
        conn.close()

    wp = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        # Writable peers: reference=FULL (2), catalog=NORMAL (1)
        assert wp.execute("PRAGMA main.synchronous").fetchone()[0] == 2
        assert wp.execute("PRAGMA reference.synchronous").fetchone()[0] == 2
        assert wp.execute("PRAGMA catalog.synchronous").fetchone()[0] == 1
    finally:
        wp.close()


def _assert_readonly_and_research_isolation(layout: StorageLayout) -> None:
    ro = db.connect(layout.workstation_db_path, readonly=True)
    try:
        assert ro.execute("SELECT COUNT(*) FROM fixtures").fetchone()[0] == 1
        assert ro.execute("SELECT COUNT(*) FROM jc_srct_catalog").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            ro.execute(
                "INSERT INTO fixture_notes (fixture_id, note_kind, body, created_at) "
                "VALUES (10, 'prematch', 'blocked', '2026-12-29T00:00:00+00:00')"
            )
        with pytest.raises(sqlite3.OperationalError):
            ro.execute(
                "INSERT INTO teams (id, canonical_name, created_at) "
                "VALUES (99, 'Blocked', '2026-12-29T00:00:00+00:00')"
            )
        with pytest.raises(sqlite3.OperationalError):
            ro.execute(
                "DELETE FROM face_derive_state WHERE face = 'prematch_standings'"
            )
    finally:
        ro.close()

    rconn = db.connect_research(layout.catalog_db_path, readonly=True)
    try:
        joined = rconn.execute(
            "SELECT c.jc_match_id, a.decision FROM jc_srct_catalog c "
            "JOIN jc_identity_adjudications a ON a.subject = c.jc_match_id"
        ).fetchone()
        assert joined is not None
        assert joined["decision"] == "confirm"
        with pytest.raises(RuntimeError, match="migrate_research"):
            db.migrate(rconn)
    finally:
        rconn.close()


def test_v2_missing_reference_fails_closed(tmp_path: Path) -> None:
    layout, _settings = _build_v2_fixture(tmp_path)
    # Missing reference.sqlite must fail closed on catalog open and review_queue.
    ref_bak = tmp_path / "reference.bak"
    layout.reference_db_path.replace(ref_bak)
    try:
        with pytest.raises(sqlite3.OperationalError, match="missing v2 attached"):
            db.connect_research(layout.catalog_db_path, readonly=True)
        with pytest.raises(ValueError, match=r"reference\.sqlite"):
            research_audit.review_queue(layout.catalog_db_path)
    finally:
        ref_bak.replace(layout.reference_db_path)


def test_v2_fastapi_probes_and_endpoints(tmp_path: Path) -> None:
    layout, settings = _build_v2_fixture(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["schema_version"] == "2"

        rz = client.get("/readyz")
        assert rz.status_code == 200
        assert rz.json() == {"status": "ready", "schema_version": "2"}

        sent = client.get("/api/v1/ops/sentinel")
        assert sent.status_code == 200

        today = client.get("/api/v1/fixtures/today")
        assert today.status_code == 200

    # Removing catalog.sqlite must make /readyz fail closed (503).
    backup_cat = tmp_path / "catalog.bak"
    layout.catalog_db_path.replace(backup_cat)
    try:
        with TestClient(create_app(settings)) as client:
            rz_fail = client.get("/readyz")
            assert rz_fail.status_code == 503
    finally:
        backup_cat.replace(layout.catalog_db_path)


def test_v2_corpus_store_duckdb_and_core_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from goalx_backend import storage_backup

    layout, settings = _build_v2_fixture(tmp_path)
    monkeypatch.setattr(db, "get_settings", lambda: settings)
    monkeypatch.setattr(
        storage_backup.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12),
    )

    store = corpus_store.CorpusStore(settings.corpus_root)
    try:
        assert store.checkpoint_path == layout.catalog_db_path
        store.ensure_tree()
        cat_conn = db.connect_catalog(layout.catalog_db_path, readonly=True)
        try:
            assert storage_schemas.verify_strict_tables(cat_conn) == []
        finally:
            cat_conn.close()

        corpus_duckdb.build_corpus_duckdb(store)
    finally:
        store.close()

    for con in (
        corpus_duckdb.connect(settings),
        corpus_duckdb.connect_lockfree(settings, attach_sqlite=True),
    ):
        try:
            assert con.execute("SELECT COUNT(*) FROM hist_matches").fetchone()[0] == 1
            assert con.execute("SELECT COUNT(*) FROM goalx.fixtures").fetchone()[0] == 1
            assert (
                con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_catalog = 'goalx_catalog' "
                    "AND table_name = 'understat_matches'"
                ).fetchone()[0]
                == 0
            )
            assert (
                con.execute(
                    "SELECT COUNT(*) FROM goalx_catalog.prematch_standings"
                ).fetchone()[0]
                == 1
            )
            assert (
                con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_catalog = 'goalx_catalog' "
                    "AND table_name = 'rag_embeddings'"
                ).fetchone()[0]
                == 0
            )
        finally:
            con.close()

    _assert_rag_only_in_catalog(layout)

    cat_conn = db.connect_domain("catalog", layout.catalog_db_path)
    try:
        rag.index_pending(
            cat_conn,
            namespace=rag.NAMESPACE_LESSON,
            items=[("L-01", "injury alert U-23")],
        )
        hits = rag.search_fts(
            cat_conn, namespace=rag.NAMESPACE_LESSON, query="U-23", top_k=1
        )
        assert len(hits) == 1
        assert hits[0].item_id == "L-01"
    finally:
        cat_conn.close()

    # Explicit GOALX_STORAGE_MODE=v2 fails closed on legacy db_path.
    v2_env_bad = Settings(storage_mode="v2", db_path=tmp_path / "goalx.db")
    monkeypatch.setattr(db, "get_settings", lambda: v2_env_bad)
    with pytest.raises(RuntimeError, match="GOALX_STORAGE_MODE=v2"):
        db.verify_storage_ready(tmp_path / "goalx.db")
    monkeypatch.setattr(db, "get_settings", lambda: settings)

    receipt = tasks.core_backup(settings=settings, force=True)
    assert receipt["status"] == "completed"
    assert receipt["included_dbs"] == list(CORE_BACKUP_DOMAINS)
    assert set(ALL_STORAGE_DOMAINS) == {"workstation", "reference", "catalog"}


def test_v2_lockfree_reader_and_scheduler_do_not_poison_wal_across_subprocesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock-free Parquet reader + scheduler must not cancel WAL fcntl locks."""
    import subprocess
    import sys

    from goalx_backend import schedules

    layout, settings = _build_v2_fixture(tmp_path)
    monkeypatch.setattr(db, "get_settings", lambda: settings)
    monkeypatch.setattr(
        corpus_store, "resolve_checkpoint_db_path", lambda _r: layout.catalog_db_path
    )

    store = corpus_store.CorpusStore(settings.corpus_root)
    try:
        sched = schedules.EmbeddedScheduler([], store, auto_catchup=False)
        sched._safe_record_start("job-a", started_at="2026-12-29T14:00:00+00:00")
        assert store._conn is None

        # Simulate an active ReadOnlyDbDep request holding v2 attached WAL locks.
        ro_conn = db.connect(layout.workstation_db_path, readonly=True)
        try:
            shm_path = layout.catalog_db_path.with_name(
                f"{layout.catalog_db_path.name}-shm"
            )
            shm_ino_before = shm_path.stat().st_ino if shm_path.exists() else None
            with corpus_duckdb.reader(settings) as duck_con:
                assert duck_con is not None
                assert duck_con.execute(
                    f"SELECT count(*) FROM {srct_silver.FIXTURE_DATASET}"
                ).fetchone() == (1,)
                assert corpus_duckdb.hist_matches_count(duck_con) == 1

            # Simulate an external CLI process writing and closing catalog.sqlite.
            cat_path = layout.catalog_db_path.resolve().as_posix()
            subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-c",
                    (
                        "import sqlite3; "
                        f"c = sqlite3.connect({cat_path!r}); "
                        'c.execute("INSERT INTO dataset_watermarks '
                        "(job_key, last_started_at, last_status, updated_at) "
                        "VALUES ('cli-job', '2026-12-29T14:01:00+00:00', 'ok', "
                        "'2026-12-29T14:01:00+00:00')\"); "
                        "c.commit(); c.close()"
                    ),
                ],
                check=True,
                timeout=15,
            )
            # The already-open ReadOnlyDbDep connection and SHM inode must stay valid.
            if shm_ino_before is not None:
                assert shm_path.exists()
                assert shm_path.stat().st_ino == shm_ino_before
            assert (
                ro_conn.execute(
                    "SELECT COUNT(*) FROM catalog.dataset_watermarks"
                ).fetchone()[0]
                == 2
            )
        finally:
            ro_conn.close()

        # Parent process fresh reads and scheduler finish writes MUST succeed.
        fresh_ro = db.connect(layout.workstation_db_path, readonly=True)
        try:
            cnt = fresh_ro.execute(
                "SELECT COUNT(*) FROM catalog.dataset_watermarks"
            ).fetchone()[0]
            assert cnt == 2
        finally:
            fresh_ro.close()

        sched._safe_record_finish(
            "job-a",
            status="ok",
            finished_at="2026-12-29T14:02:00+00:00",
        )
        assert store._conn is None
    finally:
        store.close()


def _assert_rag_only_in_catalog(
    layout: StorageLayout, *, expect_legacy_embeddings: bool = False
) -> None:
    ws_check = db.connect_domain(
        "workstation", layout.workstation_db_path, readonly=True
    )
    cat_check = db.connect_domain("catalog", layout.catalog_db_path, readonly=True)
    try:
        ws_tbls = {
            str(r[0])
            for r in ws_check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        cat_tbls = {
            str(r[0])
            for r in cat_check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "rag_embeddings" not in ws_tbls
        if expect_legacy_embeddings:
            assert "rag_embeddings" in cat_tbls
        else:
            assert "rag_fts" in cat_tbls
    finally:
        ws_check.close()
        cat_check.close()


def _seed_pre_relocation_workstation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> StorageLayout:
    layout = StorageLayout(state_root=tmp_path / "state", lake_root=tmp_path / "lake")
    storage_schemas.init_storage_v2(layout)
    settings = Settings(
        storage_mode="v2",
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_root,
    )
    monkeypatch.setattr(db, "get_settings", lambda: settings)

    # Simulate pre-relocation v1: rag_embeddings in workstation, absent in catalog.
    ws_conn = db.connect_domain("workstation", layout.workstation_db_path)
    try:
        ws_conn.execute(
            "CREATE TABLE rag_embeddings ("
            "namespace TEXT NOT NULL, item_id TEXT NOT NULL, model_id TEXT NOT NULL, "
            "dim INTEGER NOT NULL, vec TEXT NOT NULL, content_hash TEXT NOT NULL, "
            "embedded_at TEXT NOT NULL, PRIMARY KEY (namespace, item_id, model_id)"
            ") STRICT"
        )
        ws_conn.execute(
            "CREATE INDEX ix_rag_embeddings_ns_model "
            "ON rag_embeddings (namespace, model_id)"
        )
        ws_conn.execute(
            "INSERT INTO bets (id, mode, market_kind, stake_cents, created_at) "
            "VALUES (42, 'paper', 'fixed', 1000, '2026-12-29T00:00:00+00:00')"
        )
        ws_conn.execute(
            "INSERT INTO anchor_sentinel_weekly "
            "(id, iso_year, iso_week, axis, status, n_fixtures, metrics_json, "
            "computed_at) VALUES (7, 2026, 52, 'had', 'ok', 10, '{}', "
            "'2026-12-29T00:00:00+00:00')"
        )
        ws_conn.executemany(
            "INSERT INTO rag_embeddings "
            "(namespace, item_id, model_id, dim, vec, content_hash, embedded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "lesson",
                    "L-01",
                    "m1",
                    2,
                    "[1.0,0.0]",
                    "h1",
                    "2026-12-26T00:00:00+00:00",
                ),
                (
                    "guardian_article",
                    "g-99",
                    "m1",
                    2,
                    "[0.0,1.0]",
                    "h2",
                    "2026-12-27T00:00:00+00:00",
                ),
            ],
        )
        ws_conn.commit()
    finally:
        ws_conn.close()

    cat_conn = db.connect_domain("catalog", layout.catalog_db_path)
    try:
        cat_conn.execute("DROP TABLE IF EXISTS rag_embeddings")
        cat_conn.commit()
    finally:
        cat_conn.close()
    return layout


def test_relocate_rag_embeddings_low_peak_spool_and_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relocation compacts workstation, populates catalog, and is idempotent."""
    import fcntl
    from types import SimpleNamespace

    layout = _seed_pre_relocation_workstation(tmp_path, monkeypatch)
    big_disk = lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12)  # noqa: E731

    dry = storage_migration_v2.relocate_rag_embeddings(
        layout, dry_run=True, disk_usage_fn=big_disk
    )
    assert (
        dry["status"],
        dry["workstation_has_rag_embeddings"],
        dry["workstation_rag_rows"],
        dry["catalog_rag_rows"],
        dry["would_fail_active_lock"],
        dry["would_fail_low_disk"],
    ) == ("dry_run", True, 2, 0, False, False)

    lock_file = layout.runtime_dir / "watchdog.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("w", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(storage_migration_v2.ActiveLockError):
            storage_migration_v2.relocate_rag_embeddings(
                layout, dry_run=False, disk_usage_fn=big_disk
            )

    res = storage_migration_v2.relocate_rag_embeddings(
        layout, dry_run=False, disk_usage_fn=big_disk
    )
    assert res["status"] == "completed"
    assert res["relocated_rows"] == 2
    assert res["catalog_rag_rows"] == 2
    assert not (layout.catalog_dir / ".rag_embeddings_spool.jsonl.gz").exists()
    assert not (layout.catalog_dir / ".rag_embeddings_spool.meta.json").exists()

    _assert_rag_only_in_catalog(layout)
    ws_after = db.connect_domain(
        "workstation", layout.workstation_db_path, readonly=True
    )
    try:
        assert ws_after.execute("SELECT COUNT(*) FROM bets").fetchone()[0] == 1
        seq = ws_after.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'anchor_sentinel_weekly'"
        ).fetchone()
        assert seq is not None
        assert int(seq[0]) >= 7
        assert storage_schemas.verify_strict_tables(ws_after) == []
    finally:
        ws_after.close()

    attached = db.connect(layout.workstation_db_path, readonly=True)
    try:
        assert (
            rag.pending_count(
                attached, namespace="lesson", items=[("L-01", "x")], model_id="m1"
            )
            == 1
        )
    finally:
        attached.close()

    cat_check = db.connect_domain("catalog", layout.catalog_db_path)
    try:
        rows = cat_check.execute(
            "SELECT item_id FROM rag_embeddings ORDER BY item_id"
        ).fetchall()
        assert [r[0] for r in rows] == ["L-01", "g-99"]
    finally:
        cat_check.close()

    noop = storage_migration_v2.relocate_rag_embeddings(
        layout, dry_run=False, disk_usage_fn=big_disk
    )
    assert noop["status"] == "noop_already_relocated"
    assert noop["catalog_rag_rows"] == 2


def test_relocate_rag_embeddings_resumes_from_verified_spool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crash-resume imports pending verified spool after workstation compaction."""
    import gzip
    import hashlib
    import json
    from types import SimpleNamespace

    monkeypatch.setattr(
        storage_migration_v2.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12),
    )
    layout = StorageLayout(state_root=tmp_path / "state", lake_root=tmp_path / "lake")
    storage_schemas.init_storage_v2(layout)
    with sqlite3.connect(layout.catalog_db_path) as cat_init:
        cat_init.execute(
            "CREATE TABLE IF NOT EXISTS rag_embeddings ("
            "namespace TEXT NOT NULL, item_id TEXT NOT NULL, model_id TEXT NOT NULL, "
            "dim INTEGER NOT NULL, vec TEXT NOT NULL, content_hash TEXT NOT NULL, "
            "embedded_at TEXT NOT NULL, PRIMARY KEY (namespace, item_id, model_id)"
            ") STRICT"
        )
        cat_init.commit()
    spool = layout.catalog_dir / ".rag_embeddings_spool.jsonl.gz"
    meta = layout.catalog_dir / ".rag_embeddings_spool.meta.json"
    line = (
        json.dumps(
            [
                "lesson",
                "L-02",
                "m1",
                2,
                "[0.5,0.5]",
                "h3",
                "2026-12-28T00:00:00+00:00",
            ],
            separators=(",", ":"),
        )
        + "\n"
    )
    with gzip.open(spool, "wt", encoding="utf-8") as handle:
        handle.write(line)
    meta.write_text(
        json.dumps({"rows": 1, "sha256": "0" * 64}),
        encoding="utf-8",
    )
    with pytest.raises(
        storage_migration_v2.StorageMigrationError, match="checksum mismatch"
    ):
        storage_migration_v2.relocate_rag_embeddings(layout, dry_run=False)
    assert spool.exists()
    with sqlite3.connect(layout.catalog_db_path) as check:
        assert check.execute("SELECT COUNT(*) FROM rag_embeddings").fetchone() == (0,)

    meta.write_text(
        json.dumps({"rows": 1, "sha256": hashlib.sha256(line.encode()).hexdigest()}),
        encoding="utf-8",
    )
    resumed = storage_migration_v2.relocate_rag_embeddings(layout, dry_run=False)
    assert resumed["status"] == "completed"
    assert resumed["relocated_rows"] == 1
    assert resumed["catalog_rag_rows"] == 1
    assert not spool.exists()
    assert not meta.exists()

    with sqlite3.connect(layout.catalog_db_path) as check:
        assert check.execute(
            "SELECT item_id FROM rag_embeddings WHERE item_id = 'L-02'"
        ).fetchone() == ("L-02",)


def test_relocate_rag_embeddings_guards_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Version mismatch, extra columns, and low disk fail closed; CLI round-trips."""
    import json
    from types import SimpleNamespace

    from goalx_backend import cli

    layout = _seed_pre_relocation_workstation(tmp_path, monkeypatch)
    big_disk = lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12)  # noqa: E731
    tiny_disk = lambda _p: SimpleNamespace(total=10**12, used=10**12 - 1024, free=1024)  # noqa: E731

    # Low disk fails closed before creating spool.
    with pytest.raises(
        storage_migration_v2.StorageMigrationError, match="Insufficient free disk"
    ):
        storage_migration_v2.relocate_rag_embeddings(
            layout, dry_run=False, disk_usage_fn=tiny_disk
        )
    assert not (layout.catalog_dir / ".rag_embeddings_spool.jsonl.gz").exists()

    # Future user_version fails closed without modifying workstation.sqlite.
    with sqlite3.connect(layout.workstation_db_path) as conn:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    with pytest.raises(
        storage_migration_v2.StorageMigrationError, match="user_version=99"
    ):
        storage_migration_v2.relocate_rag_embeddings(
            layout, dry_run=False, disk_usage_fn=big_disk
        )
    with sqlite3.connect(layout.workstation_db_path) as conn:
        conn.execute("PRAGMA user_version = 2")
        conn.execute("ALTER TABLE bets ADD COLUMN extra_unmapped TEXT")
        conn.commit()

    # Unexpected column on workstation table fails closed without silently dropping it.
    with pytest.raises(
        storage_migration_v2.StorageMigrationError, match="extra_unmapped"
    ):
        storage_migration_v2.relocate_rag_embeddings(
            layout, dry_run=False, disk_usage_fn=big_disk
        )

    # Clean fixture round-trips through CLI --dry-run and --yes.
    cli_layout = _seed_pre_relocation_workstation(tmp_path / "cli", monkeypatch)
    monkeypatch.setattr(storage_migration_v2.shutil, "disk_usage", big_disk)
    monkeypatch.setattr(
        storage_migration_v2,
        "probe_active_locks",
        lambda *_a, **_kw: [],
    )
    assert (
        cli.main(
            [
                "ops",
                "relocate-rag-embeddings",
                "--state-root",
                str(cli_layout.state_root),
                "--dry-run",
            ]
        )
        == 0
    )
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["status"] == "dry_run"
    assert dry_out["would_fail_low_disk"] is False

    assert (
        cli.main(
            [
                "ops",
                "relocate-rag-embeddings",
                "--state-root",
                str(cli_layout.state_root),
                "--yes",
            ]
        )
        == 0
    )
    yes_out = json.loads(capsys.readouterr().out)
    assert yes_out["status"] == "completed"
    assert yes_out["relocated_rows"] == 2
