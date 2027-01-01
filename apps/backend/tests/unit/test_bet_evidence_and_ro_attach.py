"""Tests for Ticket 05: content-addressed bet quote evidence & RO peer ATTACH."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from goalx_backend import db, storage_schemas, tasks
from goalx_backend.betting import bets as bt_bets
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.ledger_audit import audit_ledger
from goalx_backend.config import Settings
from goalx_backend.data import (
    cutover_recompute,
    quote_evidence,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.models import (
    BetMode,
    DecisionStage,
    LegInput,
    ObservationInput,
    SnapshotInput,
)
from goalx_backend.storage_layout import StorageLayout


def _init_v2_layout(tmp_path: Path) -> tuple[StorageLayout, Settings]:
    layout = StorageLayout(
        state_root=tmp_path / "state",
        lake_root=tmp_path / "lake",
    )
    storage_schemas.init_storage_v2(layout)
    ref = db.connect_reference(layout.reference_db_path)
    try:
        ref.execute(
            "INSERT INTO competitions (id, name, tier, created_at) "
            "VALUES (1, '英超', 'tier1', '2026-12-20T00:00:00+00:00')"
        )
        for tid, name in (
            (1, "阿森纳"),
            (2, "切尔西"),
            (3, "利物浦"),
            (4, "曼城"),
        ):
            ref.execute(
                "INSERT INTO teams (id, canonical_name, created_at) "
                "VALUES (?, ?, '2026-12-20T00:00:00+00:00')",
                (tid, name),
            )
        ref.execute(
            "INSERT INTO fixtures "
            "(id, competition_id, kickoff_utc, home_team_id, away_team_id) "
            "VALUES (10, 1, '2026-12-30T20:00:00+00:00', 1, 2)"
        )
        ref.execute(
            "INSERT INTO fixtures "
            "(id, competition_id, kickoff_utc, home_team_id, away_team_id) "
            "VALUES (20, 1, '2026-12-30T22:00:00+00:00', 3, 4)"
        )
        ref.commit()
    finally:
        ref.close()
    settings = Settings(
        state_root=layout.state_root,
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_root,
        backup_dir=layout.state_root / "backups" / "workstation",
        backup_min_free_bytes=1024,
    )
    return layout, settings


def _seed_two_observation_batches(
    cat_conn: sqlite3.Connection, *, reverse: bool = False
) -> dict[str, int]:
    """
    Write two batches of official observations & snapshots (10 rows each).

    Normal order: batch A gets ids 1..10, batch B gets ids 11..20 (id=11 is
    fixture 10 HAD home @ 2.15 with sha_B).
    Reversed order: batch B is inserted first so id=1 is fixture 10 HAD home @ 2.15
    with sha_B, and id=11 is fixture 20 HAD away @ 4.80 with sha_A.
    """
    batch_a_rows = [
        (20, "had", "a", 4.80, "2026-12-29T10:00:00+00:00"),
        (20, "had", "d", 3.60, "2026-12-29T10:00:00+00:00"),
        (20, "had", "h", 1.55, "2026-12-29T10:00:00+00:00"),
        (20, "hhad", "h", 2.40, "2026-12-29T10:00:00+00:00"),
        (20, "hhad", "d", 3.30, "2026-12-29T10:00:00+00:00"),
        (20, "hhad", "a", 2.50, "2026-12-29T10:00:00+00:00"),
        (20, "ttg", "0", 11.00, "2026-12-29T10:00:00+00:00"),
        (20, "ttg", "1", 5.20, "2026-12-29T10:00:00+00:00"),
        (20, "ttg", "2", 3.60, "2026-12-29T10:00:00+00:00"),
        (20, "ttg", "3", 3.80, "2026-12-29T10:00:00+00:00"),
    ]
    batch_b_rows = [
        (10, "had", "h", 2.15, "2026-12-29T11:00:00+00:00"),
        (10, "had", "d", 3.25, "2026-12-29T11:00:00+00:00"),
        (10, "had", "a", 2.95, "2026-12-29T11:00:00+00:00"),
        (10, "hhad", "h", 4.10, "2026-12-29T11:00:00+00:00"),
        (10, "hhad", "d", 3.45, "2026-12-29T11:00:00+00:00"),
        (10, "hhad", "a", 1.72, "2026-12-29T11:00:00+00:00"),
        (10, "ttg", "0", 9.50, "2026-12-29T11:00:00+00:00"),
        (10, "ttg", "1", 4.40, "2026-12-29T11:00:00+00:00"),
        (10, "ttg", "2", 3.20, "2026-12-29T11:00:00+00:00"),
        (10, "ttg", "3", 3.70, "2026-12-29T11:00:00+00:00"),
    ]
    batches = [
        ("sha_B", "2026-12-29T11:00:00+00:00", batch_b_rows),
        ("sha_A", "2026-12-29T10:00:00+00:00", batch_a_rows),
    ]
    if not reverse:
        batches = list(reversed(batches))

    target_ids: dict[str, int] = {}
    for raw_sha, obs_at, rows in batches:
        obs_id = fx_store.record_quote_observation(
            cat_conn,
            ObservationInput(
                source="sporttery",
                observed_at=obs_at,
                source_updated_at=obs_at,
                raw_sha256=raw_sha,
                parse_version="test-v1",
            ),
        )
        for fid, mkt, sel, odds, cap in rows:
            meta = {"goal_line": "-1"} if mkt == "hhad" else None
            inserted = fx_store.insert_odds_snapshot(
                cat_conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code=mkt,
                    selection_code=sel,
                    source="sporttery",
                    odds=odds,
                    captured_at=cap,
                    observed_at=obs_at,
                    source_updated_at=obs_at,
                    observation_id=obs_id,
                    meta=meta,
                ),
            )
            assert inserted is not None
            snap_id = cat_conn.execute(
                "SELECT id FROM odds_snapshots "
                "WHERE fixture_id = ? AND market_code = ? AND selection_code = ? "
                "AND source = 'sporttery' AND captured_at = ? AND odds = ?",
                (fid, mkt, sel, cap, odds),
            ).fetchone()[0]
            if raw_sha == "sha_B" and fid == 10 and mkt == "had" and sel == "h":
                target_ids["sha_B_home"] = int(snap_id)
            if raw_sha == "sha_A" and fid == 20 and mkt == "had" and sel == "a":
                target_ids["sha_A_away"] = int(snap_id)
    cat_conn.commit()
    return target_ids


def test_workstation_additive_migration_idempotent_and_preserves_rows(
    tmp_path: Path,
) -> None:
    layout = StorageLayout(state_root=tmp_path / "state", lake_root=tmp_path / "lake")
    layout.ensure_dirs()
    conn = db.connect_workstation(layout.workstation_db_path)
    try:
        storage_schemas.migrate_workstation(conn)
        # Simulate pre-Ticket-05 workstation DB by rebuilding old bet_legs / timeline
        conn.executescript(
            """
            DROP TABLE bet_legs;
            CREATE TABLE bet_legs (
                id INTEGER PRIMARY KEY,
                bet_id INTEGER NOT NULL REFERENCES bets(id),
                fixture_id INTEGER NOT NULL,
                market_code TEXT NOT NULL,
                selection_code TEXT NOT NULL,
                locked_odds REAL NOT NULL CHECK (locked_odds > 0),
                snapshot_id INTEGER,
                meta TEXT,
                actual_odds REAL
            ) STRICT;
            DROP TABLE bet_price_timeline;
            CREATE TABLE bet_price_timeline (
                id INTEGER PRIMARY KEY,
                bet_id INTEGER NOT NULL REFERENCES bets(id),
                fixture_id INTEGER NOT NULL,
                selection_code TEXT NOT NULL,
                stage TEXT NOT NULL
                    CHECK (stage IN ('discovery', 'decision', 'confirm', 'ticket')),
                odds REAL,
                snapshot_id INTEGER,
                recorded_at TEXT NOT NULL,
                UNIQUE (bet_id, fixture_id, stage)
            ) STRICT;
            INSERT INTO bets (id, mode, market_kind, stake, created_at)
                VALUES (1, 'paper', 'fixed', 10.0, '2026-12-20T00:00:00+00:00');
            INSERT INTO bet_legs
                (id, bet_id, fixture_id, market_code, selection_code, locked_odds,
                 snapshot_id)
                VALUES (1, 1, 10, 'had', 'h', 2.10, 7);
            INSERT INTO bet_price_timeline
                (id, bet_id, fixture_id, selection_code, stage, odds, snapshot_id,
                 recorded_at)
                VALUES (1, 1, 10, 'h', 'discovery', 2.10, 7,
                        '2026-12-20T00:00:00+00:00');
            """
        )
        conn.commit()
        assert storage_schemas.migrate_workstation(conn) == 1
        assert storage_schemas.migrate_workstation(conn) == 1
        assert storage_schemas.verify_strict_tables(conn) == []
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        for tbl in ("bet_legs", "bet_price_timeline"):
            cols = {
                str(r[1]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            }
            assert {
                "observation_sha256",
                "quote_source",
                "quote_observed_at",
            } <= cols
        leg = conn.execute("SELECT * FROM bet_legs WHERE id = 1").fetchone()
        assert leg["locked_odds"] == 2.10
        assert leg["snapshot_id"] == 7
        assert leg["observation_sha256"] is None
        tl = conn.execute("SELECT * FROM bet_price_timeline WHERE id = 1").fetchone()
        assert tl["odds"] == 2.10
        assert tl["snapshot_id"] == 7
        assert tl["observation_sha256"] is None
    finally:
        conn.close()


def _rebuild_catalog_reversed(layout: StorageLayout) -> dict[str, int]:
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{layout.catalog_db_path}{suffix}")
        if p.exists():
            p.unlink()
    db._VERIFIED_V2_DOMAINS.clear()
    cat_rebuilt = db.connect_catalog(layout.catalog_db_path)
    try:
        storage_schemas.migrate_catalog(cat_rebuilt)
        return _seed_two_observation_batches(cat_rebuilt, reverse=True)
    finally:
        cat_rebuilt.close()


def _create_content_and_legacy_bets(ws: sqlite3.Connection) -> tuple[int, int]:
    bindings = quote_evidence.had_quote_binding(ws, 10, "2026-12-29T12:00:00+00:00")
    assert bindings is not None
    h_bind = bindings["h"]
    assert h_bind.snapshot_id == 11
    assert h_bind.observation_sha256 == "sha_B"
    assert h_bind.quote_source == "sporttery"
    assert h_bind.quote_observed_at == "2026-12-29T11:00:00+00:00"
    bound_leg = LegInput(
        fixture_id=10,
        market_code="had",
        selection_code="h",
        locked_odds=h_bind.odds,
        snapshot_id=h_bind.snapshot_id,
        observation_sha256=h_bind.observation_sha256,
        quote_source=h_bind.quote_source,
        quote_observed_at=h_bind.quote_observed_at,
    )
    bet_id = bt_bets.create_bet_with_legs(
        ws,
        bt_bets.BetDraft(mode=BetMode.PAPER, stake=10, legs=[bound_leg]),
        price_source="manual_research",
        decision_stage=DecisionStage.LOCKED_PAPER,
        placed_at="2026-12-29T11:05:00+00:00",
    )
    legacy_leg = LegInput(
        fixture_id=10,
        market_code="had",
        selection_code="h",
        locked_odds=2.15,
        snapshot_id=11,
    )
    legacy_bet_id = bt_bets.create_bet_with_legs(
        ws,
        bt_bets.BetDraft(mode=BetMode.PAPER, stake=10, legs=[legacy_leg]),
        price_source="manual_research",
        decision_stage=DecisionStage.LOCKED_PAPER,
        placed_at="2026-12-29T11:06:00+00:00",
    )
    return bet_id, legacy_bet_id


def _assert_rebuilt_resolution_and_audit(
    ws_ro: sqlite3.Connection, bet_id: int, legacy_bet_id: int
) -> None:
    resolved = quote_evidence.resolve_quote_evidence(
        ws_ro,
        observation_sha256="sha_B",
        market_code="had",
        selection_code="h",
        snapshot_id=11,
        fixture_id=10,
        quote_source="sporttery",
    )
    assert resolved is not None
    assert resolved.resolution == "content_address"
    assert resolved.snapshot_id == 1
    assert resolved.odds == 2.15

    fallback = quote_evidence.resolve_quote_evidence(
        ws_ro,
        observation_sha256=None,
        market_code="had",
        selection_code="a",
        snapshot_id=11,
        fixture_id=20,
        quote_source="sporttery",
    )
    assert fallback is not None
    assert fallback.resolution == "snapshot_id_fallback"
    assert fallback.snapshot_id == 11
    assert fallback.odds == 4.80

    # Unknown SHA MUST NOT fall back to scrambled snapshot_id!
    assert (
        quote_evidence.resolve_quote_evidence(
            ws_ro,
            observation_sha256="sha_DOES_NOT_EXIST",
            market_code="had",
            selection_code="h",
            snapshot_id=1,
            fixture_id=10,
        )
        is None
    )

    audit = audit_ledger(ws_ro)
    flagged = {
        int(item["bet_id"]): item["issues"]
        for item in audit["manual_review"]
        if "bet_id" in item
    }
    assert bet_id not in flagged
    assert "locked_quote_evidence_mismatch" in flagged[legacy_bet_id]


def _assert_cutover_reconciles(
    layout: StorageLayout, settings: Settings, bet_id: int
) -> None:
    ws_ro = db.connect(layout.workstation_db_path, readonly=True)
    try:
        report = tasks.cutover_recompute_audit(
            ws_ro,
            through_day="2026-12-30",
            settings=settings,
            now=datetime(2026, 12, 31, 1, 0, tzinfo=UTC),
        )
        bet_layer = report.layers["decision"]
        assert bet_layer.mismatched == 0
        expected_key = cutover_recompute.key_of("bet", bet_id)
        item = {entry.key: entry for entry in bet_layer.keys}[expected_key]
        assert item.verdict == cutover_recompute.MATCHED
        assert isinstance(item.recorded, dict)
        assert isinstance(item.recomputed, dict)
        assert item.recorded["quote_evidence"]["resolution"] == "content_address"
        assert item.recomputed["quote_evidence"]["matched"] is True
    finally:
        ws_ro.close()


def test_catalog_rebuild_reversed_ids_reconciles_by_content_address(
    tmp_path: Path,
) -> None:
    layout, settings = _init_v2_layout(tmp_path)
    cat = db.connect_catalog(layout.catalog_db_path)
    try:
        ids = _seed_two_observation_batches(cat, reverse=False)
    finally:
        cat.close()
    assert (ids["sha_B_home"], ids["sha_A_away"]) == (11, 1)

    ws = db.connect(layout.workstation_db_path)
    try:
        bet_id, legacy_bet_id = _create_content_and_legacy_bets(ws)
        leg_row = ws.execute(
            "SELECT * FROM bet_legs WHERE bet_id = ?", (bet_id,)
        ).fetchone()
        assert leg_row["observation_sha256"] == "sha_B"
        assert leg_row["quote_source"] == "sporttery"
        assert leg_row["quote_observed_at"] == "2026-12-29T11:00:00+00:00"
        tl_rows = {
            str(r["stage"]): r
            for r in ws.execute(
                "SELECT * FROM bet_price_timeline WHERE bet_id = ?", (bet_id,)
            ).fetchall()
        }
        assert tl_rows["discovery"]["observation_sha256"] == "sha_B"
        assert tl_rows["confirm"]["observation_sha256"] == "sha_B"
    finally:
        ws.close()

    rebuilt_ids = _rebuild_catalog_reversed(layout)
    assert (rebuilt_ids["sha_B_home"], rebuilt_ids["sha_A_away"]) == (1, 11)

    ws_ro = db.connect(layout.workstation_db_path, readonly=True)
    try:
        _assert_rebuilt_resolution_and_audit(ws_ro, bet_id, legacy_bet_id)
    finally:
        ws_ro.close()

    ws_rw = db.connect(layout.workstation_db_path)
    try:
        slip = bt_store.create_slip(
            ws_rw, BetMode.PAPER, placed_at="2026-12-29T11:10:00+00:00"
        )
        bt_store.attach_bets_to_slip(ws_rw, slip, [bet_id], "2026-12-29T11:10:00+00:00")
        ws_rw.execute("DELETE FROM bet_legs WHERE bet_id = ?", (legacy_bet_id,))
        ws_rw.execute(
            "DELETE FROM bet_price_timeline WHERE bet_id = ?", (legacy_bet_id,)
        )
        ws_rw.execute("DELETE FROM bets WHERE id = ?", (legacy_bet_id,))
        ws_rw.commit()
    finally:
        ws_rw.close()

    _assert_cutover_reconciles(layout, settings, bet_id)


def test_default_workstation_attach_is_ro_and_isolated_from_catalog_write_lock(
    tmp_path: Path,
) -> None:
    layout, _settings = _init_v2_layout(tmp_path)

    # Clear cache so workstation open must NOT try to write-lock catalog.
    db._VERIFIED_V2_DOMAINS.clear()

    cat_locker = db.connect_catalog(layout.catalog_db_path)
    try:
        cat_locker.execute("BEGIN IMMEDIATE")
        cat_locker.execute(
            "INSERT INTO dataset_watermarks (job_key, last_status, updated_at) "
            "VALUES ('lock-test', 'running', '2026-12-31T00:00:00+00:00')"
        )

        # Default workstation connection MUST open immediately, write workstation
        # tables without blocking on catalog's write lock, and forbid peer writes.
        ws = db.connect(layout.workstation_db_path)
        try:
            ws.execute(
                "INSERT INTO fixture_notes (fixture_id, note_kind, body, created_at) "
                "VALUES (10, 'prematch', 'no lock wait', '2026-12-31T00:00:00+00:00')"
            )
            bet_id = bt_bets.create_bet_with_legs(
                ws,
                bt_bets.BetDraft(
                    mode=BetMode.PAPER,
                    stake=10,
                    legs=[
                        LegInput(
                            fixture_id=10,
                            market_code="had",
                            selection_code="h",
                            locked_odds=2.15,
                        )
                    ],
                ),
                price_source="manual_research",
                decision_stage=DecisionStage.LOCKED_PAPER,
                placed_at="2026-12-31T00:00:00+00:00",
            )
            assert bet_id > 0
            ws.commit()

            with pytest.raises(sqlite3.OperationalError):
                ws.execute(
                    "INSERT INTO reference.teams (id, canonical_name, created_at) "
                    "VALUES (99, 'Blocked', '2026-12-31T00:00:00+00:00')"
                )
            with pytest.raises(sqlite3.OperationalError):
                ws.execute(
                    "INSERT INTO catalog.dataset_watermarks "
                    "(job_key, last_status, updated_at) "
                    "VALUES ('blocked', 'running', '2026-12-31T00:00:00+00:00')"
                )
        finally:
            ws.close()
        cat_locker.rollback()
    finally:
        cat_locker.close()

    # Explicit writable_peers=True restores full writable peer semantics.
    ws_wp = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        assert ws_wp.execute("PRAGMA main.synchronous").fetchone()[0] == 2
        assert ws_wp.execute("PRAGMA reference.synchronous").fetchone()[0] == 2
        assert ws_wp.execute("PRAGMA catalog.synchronous").fetchone()[0] == 1
    finally:
        ws_wp.close()


def _seed_five_market_observations(
    cat_conn: sqlite3.Connection, *, reverse: bool = False
) -> None:
    """Seed two batches across all 5 fixed-odds markets (normal vs scrambled IDs)."""
    batch_a = [
        (20, "had", "h", 1.55, None),
        (20, "had", "d", 3.60, None),
        (20, "had", "a", 4.80, None),
        (20, "hhad", "h", 2.40, {"goal_line": "-1"}),
        (20, "crs", "1:0", 6.50, None),
        (20, "ttg", "2", 3.60, None),
        (20, "hafu", "hh", 2.35, None),
    ]
    batch_b = [
        (10, "had", "h", 2.15, None),
        (10, "had", "d", 3.25, None),
        (10, "had", "a", 2.95, None),
        (10, "hhad", "h", 4.10, {"goal_line": "-1"}),
        (10, "hhad", "h", 8.80, {"goal_line": "-2"}),
        (10, "crs", "2:1", 8.20, None),
        (10, "ttg", "3", 3.70, None),
        (10, "hafu", "dh", 4.90, None),
    ]
    batches = [
        ("sha_5M_A", "2026-12-29T10:00:00+00:00", batch_a),
        ("sha_5M_B", "2026-12-29T11:00:00+00:00", batch_b),
    ]
    if reverse:
        batches = list(reversed(batches))
    for raw_sha, obs_at, rows in batches:
        obs_id = fx_store.record_quote_observation(
            cat_conn,
            ObservationInput(
                source="sporttery",
                observed_at=obs_at,
                source_updated_at=obs_at,
                raw_sha256=raw_sha,
                parse_version="test-v1",
            ),
        )
        for fid, mkt, sel, odds, meta in rows:
            fx_store.insert_odds_snapshot(
                cat_conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code=mkt,
                    selection_code=sel,
                    source="sporttery",
                    odds=odds,
                    captured_at=obs_at,
                    observed_at=obs_at,
                    source_updated_at=obs_at,
                    observation_id=obs_id,
                    meta=meta,
                ),
            )
    cat_conn.commit()


def _place_unbacked_diff_bets(ws: sqlite3.Connection) -> tuple[int, int]:
    mismatch_bound, _, mismatch_views = bt_bets.resolve_paper_price(
        ws,
        [
            LegInput(
                fixture_id=10,
                market_code="had",
                selection_code="h",
                locked_odds=9.99,
            )
        ],
    )
    assert len(mismatch_views) == 1
    assert mismatch_bound[0].observation_sha256 is None
    assert mismatch_bound[0].snapshot_id is None
    manual_diff_id = bt_bets.create_bet_with_legs(
        ws,
        bt_bets.BetDraft(mode=BetMode.PAPER, stake=2, legs=mismatch_bound),
        price_source="manual_research",
    )
    live_custom_id = bt_bets.create_bet_with_legs(
        ws,
        bt_bets.BetDraft(
            mode=BetMode.LIVE,
            stake=2,
            legs=[
                LegInput(
                    fixture_id=10,
                    market_code="had",
                    selection_code="h",
                    locked_odds=99.0,
                )
            ],
        ),
        price_source="live_backfill",
    )
    for unbacked_id in (manual_diff_id, live_custom_id):
        row = ws.execute(
            "SELECT observation_sha256 FROM bet_legs WHERE bet_id = ?",
            (unbacked_id,),
        ).fetchone()
        assert row["observation_sha256"] is None
    return manual_diff_id, live_custom_id


def _place_auto_v2_four_market_bets(ws: sqlite3.Connection) -> list[int]:
    from goalx_backend.betting import auto_strategy

    auto_bet_ids: list[int] = []
    for mkt, sel, line, odds in (
        ("had", "h", None, 2.15),
        ("hhad", "h", -1.0, 4.10),
        ("crs", "2:1", None, 8.20),
        ("ttg", "3", None, 3.70),
    ):
        fid = 20 if mkt == "hhad" else 10
        px = 2.40 if mkt == "hhad" else odds
        expected_sha = "sha_5M_A" if fid == 20 else "sha_5M_B"
        pick = auto_strategy.Pick(
            fixture_id=fid,
            match_code="周二001",
            market_code=mkt,
            selection_code=sel,
            goal_line=line,
            prob=0.55,
            odds=px,
            kickoff_utc="2026-12-30T20:00:00+00:00",
            valuation_id="val-auto-1",
        )
        vleg = auto_strategy._verified_leg(ws, pick, "2026-12-29T11:30:00+00:00")
        assert vleg is not None, mkt
        assert vleg.observation_sha256 == expected_sha
        assert vleg.quote_source == "sporttery"
        bid = bt_bets.create_bet_with_legs(
            ws,
            bt_bets.BetDraft(mode=BetMode.PAPER, stake=2, legs=[vleg]),
            price_source="system_paper",
            decision_stage=DecisionStage.LOCKED_PAPER,
            placed_at="2026-12-29T11:30:00+00:00",
        )
        auto_bet_ids.append(bid)
    return auto_bet_ids


def _scramble_five_market_catalog(layout: StorageLayout) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{layout.catalog_db_path}{suffix}")
        if p.exists():
            p.unlink()
    db._VERIFIED_V2_DOMAINS.clear()
    cat_rebuilt = db.connect_catalog(layout.catalog_db_path)
    try:
        storage_schemas.migrate_catalog(cat_rebuilt)
        _seed_five_market_observations(cat_rebuilt, reverse=True)
    finally:
        cat_rebuilt.close()


def test_all_five_markets_auto_v2_and_live_survive_scrambled_catalog_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-R2 Seam 2: auto-v2 + 非 had 纸面注 + 同价 live 注抗重建，异价保持 None。"""
    layout, settings = _init_v2_layout(tmp_path)
    cat = db.connect_catalog(layout.catalog_db_path)
    try:
        _seed_five_market_observations(cat, reverse=False)
    finally:
        cat.close()

    monkeypatch.setattr(bt_bets, "utc_now_iso", lambda: "2026-12-29T11:30:00+00:00")
    ws = db.connect(layout.workstation_db_path)
    try:
        auto_bet_ids = _place_auto_v2_four_market_bets(ws)

        # 2. Paper hhad(-1) + hafu via resolve_paper_price & rebind_paper_price
        paper_legs = [
            LegInput(
                fixture_id=10,
                market_code="hhad",
                selection_code="h",
                goal_line=-1.0,
                locked_odds=4.10,
            ),
            LegInput(
                fixture_id=20,
                market_code="hafu",
                selection_code="hh",
                locked_odds=2.35,
            ),
        ]
        bound_paper, paper_src, mismatches = bt_bets.resolve_paper_price(ws, paper_legs)
        assert mismatches == []
        assert paper_src == "manual_research"
        assert bound_paper[0].observation_sha256 == "sha_5M_B"
        assert bound_paper[1].observation_sha256 == "sha_5M_A"
        assert all(leg.recheck_price is True for leg in bound_paper)
        rebound_paper = bt_bets.rebind_paper_price(
            ws, bound_paper, allow_update=False, moment="2026-12-29T11:31:00+00:00"
        )
        assert rebound_paper[0].observation_sha256 == "sha_5M_B"
        paper_bet_id = bt_bets.create_bet_with_legs(
            ws,
            bt_bets.BetDraft(mode=BetMode.PAPER, stake=4, legs=rebound_paper),
            price_source=paper_src,
            decision_stage=DecisionStage.LOCKED_PAPER,
            placed_at="2026-12-29T11:31:00+00:00",
        )

        # 3. BetMode.LIVE with matching official price -> auto-binds content address
        live_same_id = bt_bets.create_bet_with_legs(
            ws,
            bt_bets.BetDraft(
                mode=BetMode.LIVE,
                stake=4,
                legs=[
                    LegInput(
                        fixture_id=10,
                        market_code="hhad",
                        selection_code="h",
                        goal_line=-1.0,
                        locked_odds=4.10,
                    )
                ],
            ),
            price_source="live_backfill",
        )

        # 4. Adjacent boundary: mismatched manual paper & custom-price live stay None!
        manual_diff_id, live_custom_id = _place_unbacked_diff_bets(ws)

        live_leg = ws.execute(
            "SELECT observation_sha256, quote_source FROM bet_legs WHERE bet_id = ?",
            (live_same_id,),
        ).fetchone()
        assert live_leg["observation_sha256"] == "sha_5M_B"
        assert live_leg["quote_source"] == "sporttery"

        # Attach slips to locked paper bets so cutover_recompute_audit checks them
        all_locked_paper = [*auto_bet_ids, paper_bet_id]
        slip_id = bt_store.create_slip(
            ws, BetMode.PAPER, placed_at="2026-12-29T11:32:00+00:00"
        )
        bt_store.attach_bets_to_slip(
            ws, slip_id, all_locked_paper, "2026-12-29T11:32:00+00:00"
        )
        ws.commit()
    finally:
        ws.close()

    _scramble_five_market_catalog(layout)

    ws_ro = db.connect(layout.workstation_db_path, readonly=True)
    try:
        audit = audit_ledger(ws_ro)
        flagged = {
            int(item["bet_id"]): item["issues"]
            for item in audit["manual_review"]
            if "bet_id" in item
        }
        for checked_id in (
            *auto_bet_ids,
            paper_bet_id,
            live_same_id,
            manual_diff_id,
            live_custom_id,
        ):
            assert checked_id not in flagged, flagged.get(checked_id)

        report = tasks.cutover_recompute_audit(
            ws_ro,
            through_day="2026-12-30",
            settings=settings,
            now=datetime(2026, 12, 31, 1, 0, tzinfo=UTC),
        )
        assert report.layers["decision"].mismatched == 0
    finally:
        ws_ro.close()


def test_v2_readyz_rejects_unmigrated_workstation_columns_then_heals_cleanly(
    tmp_path: Path,
) -> None:
    """Ex-R2 Seam 2: 缺列旧 v2 workstation 在 /readyz 报 503，补列后 200 且只读正常。"""
    from fastapi.testclient import TestClient

    from goalx_backend.main import create_app

    layout, settings = _init_v2_layout(tmp_path)
    ws_raw = db.connect_workstation(layout.workstation_db_path)
    try:
        ws_raw.executescript(
            """
            DROP TABLE bet_legs;
            CREATE TABLE bet_legs (
                id INTEGER PRIMARY KEY,
                bet_id INTEGER NOT NULL REFERENCES bets(id),
                fixture_id INTEGER NOT NULL,
                market_code TEXT NOT NULL,
                selection_code TEXT NOT NULL,
                locked_odds REAL NOT NULL CHECK (locked_odds > 0),
                snapshot_id INTEGER,
                meta TEXT,
                actual_odds REAL
            ) STRICT;
            DROP TABLE bet_price_timeline;
            CREATE TABLE bet_price_timeline (
                id INTEGER PRIMARY KEY,
                bet_id INTEGER NOT NULL REFERENCES bets(id),
                fixture_id INTEGER NOT NULL,
                selection_code TEXT NOT NULL,
                stage TEXT NOT NULL
                    CHECK (stage IN ('discovery', 'decision', 'confirm', 'ticket')),
                odds REAL,
                snapshot_id INTEGER,
                recorded_at TEXT NOT NULL,
                UNIQUE (bet_id, fixture_id, stage)
            ) STRICT;
            INSERT INTO bets (id, mode, market_kind, stake, created_at)
                VALUES (77, 'paper', 'fixed', 10.0, '2026-12-20T00:00:00+00:00');
            INSERT INTO bet_legs
                (id, bet_id, fixture_id, market_code, selection_code, locked_odds,
                 snapshot_id)
                VALUES (1, 77, 10, 'had', 'h', 2.10, 7);
            """
        )
        ws_raw.commit()
    finally:
        ws_raw.close()

    with pytest.raises(RuntimeError, match="missing additive columns"):
        db.verify_storage_ready(layout.workstation_db_path)

    with TestClient(create_app(settings)) as ro_client:
        rz_503 = ro_client.get("/readyz")
        assert rz_503.status_code == 503
        assert "missing additive columns" in rz_503.json()["detail"]

    assert db.ensure_v2_workstation_additive_schema(layout.workstation_db_path) is True
    assert db.ensure_v2_workstation_additive_schema(layout.workstation_db_path) is False
    assert db.verify_storage_ready(layout.workstation_db_path) == 1

    with TestClient(create_app(settings)) as healed_client:
        rz_200 = healed_client.get("/readyz")
        assert rz_200.status_code == 200
        assert rz_200.json() == {"status": "ready", "schema_version": "1"}

        bets_resp = healed_client.get("/api/v1/bets")
        assert bets_resp.status_code == 200
        listed = bets_resp.json()
        assert len(listed) == 1
        assert listed[0]["id"] == 77
        assert listed[0]["legs"][0]["locked_odds"] == 2.10


def test_srct_pinnacle_line_closing_tie_breaks_and_pinned_oce_keeps_first_mat() -> None:
    """Ticket 02: AH/OU 收盘读口次级决胜排序与 first_materialized_at 投影保留。"""
    import duckdb

    assert "first_materialized_at" in quote_evidence._PINNED_OCE_COLUMNS
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TABLE odds_change_event (
                sid VARCHAR,
                bookmaker_id VARCHAR,
                market VARCHAR,
                kickoff TIMESTAMP,
                published_at TIMESTAMPTZ,
                observed_at TIMESTAMPTZ,
                first_materialized_at TIMESTAMPTZ,
                source_order INTEGER,
                line DOUBLE,
                home_water DOUBLE,
                away_water DOUBLE
            )
            """
        )
        # Same published_at; second row has later observed_at / higher source_order
        con.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('9501', 'srct:ah:47', 'ah', TIMESTAMP '2026-12-30 20:00:00',
             TIMESTAMPTZ '2026-12-30 19:50:00+00', TIMESTAMPTZ '2026-12-30 19:50:01+00',
             TIMESTAMPTZ '2026-12-31 00:05:00+00', 1, 0.5, 0.85, 1.05),
            ('9501', 'srct:ah:47', 'ah', TIMESTAMP '2026-12-30 20:00:00',
             TIMESTAMPTZ '2026-12-30 19:50:00+00', TIMESTAMPTZ '2026-12-30 19:50:01+00',
             TIMESTAMPTZ '2026-12-31 00:05:00+00', 2, 0.75, 0.92, 0.98)
            """
        )
        quote = quote_evidence.srct_pinnacle_line_closing(
            con,
            "Home",
            "Away",
            "2026-12-30T20:00:00+00:00",
            market="ah",
            sid="9501",
        )
        assert quote is not None
        assert quote.line == pytest.approx(-0.75)
        assert quote.side_a_odds == pytest.approx(1.92)
        assert quote.side_b_odds == pytest.approx(1.98)
    finally:
        con.close()


def test_selection_quote_binding_rejects_superseded_hhad_line_and_missing_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-1 regression: hhad line shift (-1 -> -2) must never bind stale -1 snapshot."""
    from goalx_backend.betting import bets as bet_mod
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data.fixtures import ObservationInput, SnapshotInput
    from goalx_backend.models import BetMode, LegInput, Tier

    conn = db.connect(tmp_path / "f1_hhad_shift.sqlite")
    db.migrate(conn)
    try:
        comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        h_id = fx_store.upsert_team(conn, "Arsenal")
        a_id = fx_store.upsert_team(conn, "Chelsea")
        fid = fx_store.upsert_fixture(
            conn, comp_id, "2026-12-30T21:00:00+00:00", h_id, a_id
        )
        obs_1800 = fx_store.record_quote_observation(
            conn,
            ObservationInput(
                source="sporttery",
                observed_at="2026-12-30T18:00:00+00:00",
                source_updated_at="2026-12-30T18:00:00+00:00",
                raw_sha256="a" * 64,
                parse_version="test-v1",
            ),
        )
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                source="sporttery",
                market_code="hhad",
                selection_code="h",
                odds=2.10,
                captured_at="2026-12-30T18:00:00+00:00",
                observed_at="2026-12-30T18:00:00+00:00",
                source_updated_at="2026-12-30T18:00:00+00:00",
                observation_id=obs_1800,
                meta={"goal_line": "-1"},
            ),
        )
        obs_2000 = fx_store.record_quote_observation(
            conn,
            ObservationInput(
                source="sporttery",
                observed_at="2026-12-30T20:00:00+00:00",
                source_updated_at="2026-12-30T20:00:00+00:00",
                raw_sha256="b" * 64,
                parse_version="test-v1",
            ),
        )
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                source="sporttery",
                market_code="hhad",
                selection_code="h",
                odds=4.20,
                captured_at="2026-12-30T20:00:00+00:00",
                observed_at="2026-12-30T20:00:00+00:00",
                source_updated_at="2026-12-30T20:00:00+00:00",
                observation_id=obs_2000,
                meta={"goal_line": "-2"},
            ),
        )
        conn.commit()

        as_of = "2026-12-30T20:05:00+00:00"
        assert (
            quote_evidence.selection_quote_binding(
                conn, fid, "hhad", "h", as_of, goal_line=-1.0
            )
            is None
        )
        assert (
            quote_evidence.selection_quote_binding(
                conn, fid, "hhad", "h", as_of, goal_line=None
            )
            is None
        )
        active = quote_evidence.selection_quote_binding(
            conn, fid, "hhad", "h", as_of, goal_line=-2.0
        )
        assert active is not None
        assert active.observation_sha256 == "b" * 64
        assert active.odds == pytest.approx(4.20)

        monkeypatch.setattr(bet_mod, "utc_now_iso", lambda: as_of)
        # Live bet at superseded -1 @ 2.10 leaves observation_sha256 honest None.
        bet_id = bet_mod.create_bet_with_legs(
            conn,
            bet_mod.BetDraft(
                mode=BetMode.LIVE,
                stake=10.0,
                legs=[
                    LegInput(
                        fixture_id=fid,
                        market_code="hhad",
                        selection_code="h",
                        locked_odds=2.10,
                        goal_line=-1.0,
                    )
                ],
            ),
            price_source="live_backfill",
        )
        leg_row = conn.execute(
            "SELECT observation_sha256, snapshot_id FROM bet_legs WHERE bet_id = ?",
            (bet_id,),
        ).fetchone()
        assert leg_row["observation_sha256"] is None
        assert leg_row["snapshot_id"] is None
    finally:
        conn.close()
