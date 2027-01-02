"""v4 Wave 2 focused tests for Ticket 05 (Ex-C5): Schema v2 & integer-cent ledger."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import duckdb
import polars as pl
import pytest
from fastapi.testclient import TestClient

from goalx_backend import db, storage_backup, storage_layout, storage_schemas
from goalx_backend.betting import ledger_audit
from goalx_backend.betting import store as bt_store
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.main import create_app
from goalx_backend.models import BetMode, BetStatus, MarketKind, SettlementInput
from goalx_backend.money import cents_to_yuan, yuan_to_cents


def _seed_v1_three_db_stack(layout: storage_layout.StorageLayout) -> None:
    """Create a realistic user_version=1 three-DB stack with cent money & zombies."""
    layout.ensure_dirs()

    ws = sqlite3.connect(layout.workstation_db_path)
    ws.execute("PRAGMA journal_mode=WAL")
    ws.execute("PRAGMA synchronous=FULL")
    ws.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
    )
    ws.execute("INSERT INTO schema_migrations VALUES (1, '2026-12-25T00:00:00+00:00')")
    ws.execute(
        "CREATE TABLE bet_slips (id INTEGER PRIMARY KEY, mode TEXT NOT NULL, "
        "source TEXT NOT NULL DEFAULT 'manual', pool_period_id INTEGER, "
        "placed_at TEXT, note TEXT, created_at TEXT NOT NULL) STRICT"
    )
    ws.execute(
        "CREATE TABLE bets (id INTEGER PRIMARY KEY, "
        "slip_id INTEGER REFERENCES bet_slips(id), mode TEXT NOT NULL, "
        "market_kind TEXT NOT NULL, purchased INTEGER NOT NULL DEFAULT 0, "
        "stake REAL NOT NULL, placed_at TEXT, created_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'open', payout REAL, profit REAL, "
        "settled_at TEXT, strategy_version TEXT, actual_stake REAL, "
        "snap_prob_consensus REAL, snap_prob_model REAL, snap_ev_consensus REAL, "
        "snap_ev_model REAL, price_source TEXT, client_request_id TEXT, "
        "intent_fingerprint TEXT, edge_source TEXT, clv REAL, "
        "decision_stage TEXT NOT NULL DEFAULT 'draft') STRICT"
    )
    ws.execute(
        "CREATE TABLE settlements (id INTEGER PRIMARY KEY, "
        "bet_id INTEGER UNIQUE REFERENCES bets(id), "
        "slip_id INTEGER UNIQUE REFERENCES bet_slips(id), "
        "status TEXT NOT NULL, stake REAL NOT NULL, payout REAL NOT NULL, "
        "profit REAL NOT NULL, detail TEXT NOT NULL, computed_at TEXT NOT NULL) STRICT"
    )
    ws.execute(
        "CREATE TABLE combinations (id INTEGER PRIMARY KEY, "
        "slip_id INTEGER NOT NULL REFERENCES bet_slips(id), seq INTEGER NOT NULL, "
        "stake REAL NOT NULL, selections TEXT NOT NULL, hit INTEGER, payout REAL, "
        "quarantine_reason TEXT, UNIQUE (slip_id, seq)) STRICT"
    )
    ws.execute(
        "CREATE TABLE bankroll_events (id INTEGER PRIMARY KEY, "
        "occurred_at TEXT NOT NULL, kind TEXT NOT NULL, amount_cny REAL NOT NULL, "
        "balance_after REAL NOT NULL, bet_id INTEGER REFERENCES bets(id), "
        "slip_id INTEGER REFERENCES bet_slips(id), note TEXT) STRICT"
    )
    ws.execute(
        "CREATE TABLE bet_execution_receipts (id INTEGER PRIMARY KEY, "
        "bet_id INTEGER NOT NULL UNIQUE REFERENCES bets(id), "
        "slip_id INTEGER REFERENCES bet_slips(id), outcome TEXT NOT NULL, "
        "decision_joint_odds REAL NOT NULL, walk_away_floor REAL, "
        "terminal_odds REAL NOT NULL, slippage_odds REAL NOT NULL, "
        "slippage_ev_delta REAL, printed_stake REAL, printed_at TEXT, "
        "bankroll_delta REAL NOT NULL DEFAULT 0, note TEXT, "
        "recorded_at TEXT NOT NULL) STRICT"
    )
    ws.execute(
        "CREATE TABLE cost_ledger (id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL, "
        "category TEXT NOT NULL, units REAL NOT NULL DEFAULT 1, "
        "amount_cny REAL NOT NULL DEFAULT 0, note TEXT, meta TEXT) STRICT"
    )
    ws.execute(
        "CREATE TABLE llm_proposal_costs (id INTEGER PRIMARY KEY, "
        "proposal_id TEXT NOT NULL, phase TEXT NOT NULL, model TEXT NOT NULL, "
        "prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL, "
        "cost_cny REAL NOT NULL, ts TEXT NOT NULL) STRICT"
    )
    ws.execute(
        "CREATE TABLE forecast_coverage (business_date TEXT NOT NULL, "
        "fixture_id INTEGER NOT NULL, covered INTEGER NOT NULL, reason TEXT, "
        "detail TEXT, recorded_at TEXT NOT NULL, "
        "PRIMARY KEY (business_date, fixture_id)) STRICT"
    )
    ws.execute(
        "INSERT INTO forecast_coverage VALUES "
        "('2026-12-30', 10, 1, NULL, 'ok', '2026-12-30T10:00:00+00:00')"
    )
    ws.execute(
        "INSERT INTO bet_slips (id, mode, created_at) "
        "VALUES (1, 'live', '2026-12-30T10:00:00+00:00')"
    )
    ws.execute(
        "INSERT INTO bets (id, slip_id, mode, market_kind, purchased, stake, "
        "placed_at, created_at, status, payout, profit, settled_at, decision_stage) "
        "VALUES "
        "(1, 1, 'live', 'fixed', 1, 20.00, '2026-12-30T10:00:00+00:00', "
        "'2026-12-30T10:00:00+00:00', 'won', 34.67, 14.67, "
        "'2026-12-30T14:00:00+00:00', 'purchased_live'), "
        "(2, 1, 'live', 'fixed', 1, 20.00, '2026-12-30T10:00:00+00:00', "
        "'2026-12-30T10:00:00+00:00', 'won', 19.13, -0.87, "
        "'2026-12-30T14:00:00+00:00', 'purchased_live')"
    )
    ws.execute(
        "INSERT INTO bankroll_events VALUES "
        "(1, '2026-12-30T09:00:00+00:00', 'deposit', "
        "1000.00, 1000.00, NULL, NULL, 'init'),"
        "(2, '2026-12-30T10:00:00+00:00', 'bet_stake', -20.00, 980.00, 1, 1, NULL),"
        "(3, '2026-12-30T14:00:00+00:00', 'bet_payout', 34.67, 1014.67, 1, 1, NULL),"
        "(4, '2026-12-30T10:00:00+00:00', 'bet_stake', -20.00, 994.67, 2, 1, NULL),"
        "(5, '2026-12-30T14:00:00+00:00', 'bet_payout', 19.13, 1013.80, 2, 1, NULL)"
    )
    ws.execute(
        "INSERT INTO bet_execution_receipts VALUES "
        "(1, 1, 1, 'purchased', 1.75, 1.70, 1.7335, -0.0165, -0.009, 20.00, "
        "'2026-12-30T10:05:00+00:00', -20.00, 'shop', '2026-12-30T10:06:00+00:00')"
    )
    ws.execute(
        "INSERT INTO cost_ledger VALUES "
        "(1, '2026-12-30T12:00:00+00:00', 'llm', 1, 1.25, 'note', '{\"k\": 1}')"
    )
    ws.execute("PRAGMA user_version = 1")
    ws.commit()
    ws.close()

    ref = sqlite3.connect(layout.reference_db_path)
    ref.execute("PRAGMA journal_mode=WAL")
    ref.execute("PRAGMA synchronous=FULL")
    ref.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
    )
    ref.execute("INSERT INTO schema_migrations VALUES (1, '2026-12-25T00:00:00+00:00')")
    ref.execute(
        "CREATE TABLE hist_matches (id INTEGER PRIMARY KEY, competition TEXT NOT NULL, "
        "season TEXT NOT NULL, match_date TEXT NOT NULL, home_team TEXT NOT NULL, "
        "away_team TEXT NOT NULL, fthg INTEGER NOT NULL, ftag INTEGER NOT NULL, "
        "ftr TEXT NOT NULL) STRICT"
    )
    ref.execute(
        "INSERT INTO hist_matches VALUES "
        "(1, 'E0', '2025-26', '2026-01-10', 'Arsenal', 'Chelsea', 2, 1, 'H'), "
        "(2, 'E0', '2025-26', '2026-01-17', 'Liverpool', 'Everton', 3, 0, 'H')"
    )
    ref.execute(
        "CREATE TABLE markets (code TEXT PRIMARY KEY, name TEXT NOT NULL, "
        "kind TEXT NOT NULL) STRICT"
    )
    ref.execute("INSERT INTO markets VALUES ('had', '胜平负', 'fixed')")
    ref.execute(
        "CREATE TABLE selections (id INTEGER PRIMARY KEY, "
        "market_code TEXT NOT NULL REFERENCES markets(code), "
        "code TEXT NOT NULL, label TEXT NOT NULL, UNIQUE (market_code, code)) STRICT"
    )
    ref.execute("INSERT INTO selections VALUES (1, 'had', 'h', '主胜')")
    ref.execute("PRAGMA user_version = 1")
    ref.commit()
    ref.close()

    cat = sqlite3.connect(layout.catalog_db_path)
    cat.execute("PRAGMA journal_mode=WAL")
    cat.execute("PRAGMA synchronous=NORMAL")
    cat.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
    )
    cat.execute("INSERT INTO schema_migrations VALUES (1, '2026-12-25T00:00:00+00:00')")
    cat.execute(
        "CREATE TABLE srcb_change_rows "
        "(id INTEGER PRIMARY KEY, mid TEXT NOT NULL) STRICT"
    )
    cat.execute(
        "CREATE TABLE tm_snap_players "
        "(player_id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT"
    )
    cat.execute("INSERT INTO tm_snap_players VALUES (42, 'Sample Player')")
    cat.execute("PRAGMA user_version = 1")
    cat.commit()
    cat.close()


def test_c5_money_decimal_helpers() -> None:
    assert yuan_to_cents(1000.00) == 100_000
    assert yuan_to_cents(34.67) == 3467
    assert yuan_to_cents(19.13) == 1913
    assert yuan_to_cents("6.54") == 654
    assert cents_to_yuan(101_380) == 1013.80


def test_c5_v1_to_v2_backup_first_migration_and_300_cent_conservation(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        storage_backup.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10**12, used=0, free=10**12),
    )
    layout = storage_layout.StorageLayout(state_root=tmp_path / "state")
    _seed_v1_three_db_stack(layout)

    versions = storage_schemas.init_storage_v2(layout)
    assert versions == {"catalog": 2, "reference": 2, "workstation": 2}

    # Pre-migration backup snapshot MUST exist in resolved_backup_dir.
    archives = list(layout.resolved_backup_dir.rglob("*.tar.gz"))
    assert len(archives) >= 1
    assert any(
        p.name.endswith(".sha256") for p in layout.resolved_backup_dir.rglob("*")
    )

    # Verify all 3 DBs: user_version==2, 100% STRICT, 0 unindexed FKs.
    for domain in storage_layout.ALL_STORAGE_DOMAINS:
        conn = db.connect_domain(domain, layout.db_path(domain))
        try:
            assert storage_schemas.read_user_version(conn) == 2
            assert storage_schemas.verify_strict_tables(conn) == []
            assert storage_schemas.find_unindexed_foreign_keys(conn) == []
        finally:
            conn.close()

    # Verify WITHOUT ROWID on markets and selections.
    ref = db.connect_reference(layout.reference_db_path, readonly=True)
    try:
        for tbl in ("markets", "selections"):
            sql = str(
                ref.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (tbl,),
                ).fetchone()[0]
            ).upper()
            assert "WITHOUT ROWID" in sql
        assert not db.table_exists(ref, "hist_matches")
    finally:
        ref.close()

    # hist_matches exported to Parquet and readable via DuckDB.
    hist_pq = layout.lake_dir / "silver" / "fdhist" / "hist_matches" / "compact.parquet"
    assert hist_pq.is_file()
    assert pl.read_parquet(hist_pq).height == 2
    duck = duckdb.connect(":memory:")
    try:
        assert (
            duck.execute(f"SELECT COUNT(*) FROM read_parquet('{hist_pq}')").fetchone()[
                0
            ]
            == 2
        )
    finally:
        duck.close()
    assert corpus_duckdb.hist_matches_count is not None

    # Non-empty retired zombie table archived to lake/archive/; dropped from SQLite.
    zombie_pq = layout.lake_dir / "archive" / "tm_snap_players.parquet"
    assert zombie_pq.is_file()
    assert pl.read_parquet(zombie_pq).height == 1
    cat = db.connect_catalog(layout.catalog_db_path, readonly=True)
    try:
        assert not db.table_exists(cat, "srcb_change_rows")
        assert not db.table_exists(cat, "tm_snap_players")
        # Relocated table copied from workstation -> catalog.
        assert cat.execute("SELECT COUNT(*) FROM forecast_coverage").fetchone()[0] == 1
    finally:
        cat.close()

    # Verify exact cent conversion & append 300 cent-bearing settled bets.
    ws = db.connect(layout.workstation_db_path)
    try:
        # Relocated table must live in attached catalog, not workstation main schema.
        assert (
            ws.execute(
                "SELECT 1 FROM main.sqlite_master "
                "WHERE type='table' AND name='forecast_coverage'"
            ).fetchone()
            is None
        )
        assert (
            ws.execute(
                "SELECT 1 FROM catalog.sqlite_master "
                "WHERE type='table' AND name='forecast_coverage'"
            ).fetchone()
            is not None
        )
        p1, p2 = ws.execute(
            "SELECT id, payout_cents FROM bets WHERE id IN (1, 2) ORDER BY id"
        ).fetchall()
        assert (int(p1["payout_cents"]), int(p2["payout_cents"])) == (3467, 1913)
        assert bt_store.bankroll_balance_cents(ws) == 101_380

        slip_id = bt_store.create_slip(ws, BetMode.LIVE, note="batch-300")
        for i in range(300):
            bid = bt_store.create_bet(
                ws,
                BetMode.LIVE,
                MarketKind.FIXED,
                2.00,
                purchased=True,
                slip_id=slip_id,
            )
            bt_store.record_bankroll_event(
                ws, "bet_stake", -2.00, bet_id=bid, slip_id=slip_id
            )
            bt_store.save_settlement(
                ws,
                SettlementInput(
                    bet_id=bid,
                    status=BetStatus.WON,
                    stake=2.00,
                    payout=6.54,
                    profit=4.54,
                    detail={"seq": i},
                ),
            )
            bt_store.record_bankroll_event(
                ws, "bet_payout", 6.54, bet_id=bid, slip_id=slip_id
            )
        ws.commit()

        sum_cents = int(
            ws.execute("SELECT SUM(amount_cents) FROM bankroll_events").fetchone()[0]
        )
        latest_cents = int(
            ws.execute(
                "SELECT balance_after_cents FROM bankroll_events "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        assert sum_cents == latest_cents == 101_380 + 300 * 454
        audit = ledger_audit.audit_ledger(ws)
        assert not [
            f for f in audit["manual_review"] if f.get("kind") == "balance_mismatch"
        ]
    finally:
        ws.close()

    # HTTP contract compatibility: float yuan rounded to 2 decimals.
    settings = Settings(
        storage_mode="v2",
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_dir,
    )
    with TestClient(create_app(settings=settings)) as client:
        br = client.get("/api/v1/bankroll")
        assert br.status_code == 200
        assert br.json()["balance"] == pytest.approx(round(latest_cents / 100.0, 2))
        bets_resp = client.get("/api/v1/bets")
        assert bets_resp.status_code == 200
        payload = bets_resp.json()
        assert isinstance(payload, list)
        assert len(payload) >= 5
        assert payload[0]["payout"] == pytest.approx(6.54)


def test_c5_rejects_unknown_and_legacy_v80_versions() -> None:
    bad = sqlite3.connect(":memory:")
    bad.execute("PRAGMA user_version = 99")
    with pytest.raises(db.UnsupportedHistoricalSchemaVersionError):
        storage_schemas.migrate_workstation(bad)
    bad.close()

    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    legacy.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    legacy.execute(
        "INSERT INTO schema_migrations VALUES (80, '2026-12-01T00:00:00+00:00')"
    )
    with pytest.raises(db.UnsupportedHistoricalSchemaVersionError):
        storage_schemas.migrate_workstation(legacy)
    with pytest.raises(db.UnsupportedHistoricalSchemaVersionError):
        db.migrate(legacy)
    legacy.close()
