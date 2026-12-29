"""Ex-Q6: positive identity, missing price, unknown history and read isolation."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from goalx_backend.data import ops_sentinel
from goalx_backend.data.research_ledger import Entry, Status, backup, ledger
from goalx_backend.evaluation import research_audit
from goalx_backend.storage_layout import StorageLayout


def test_40_links_never_imply_prices(db: sqlite3.Connection) -> None:
    now = datetime(2026, 12, 19, 10, tzinfo=UTC)
    at = now.isoformat()
    ko = (now + timedelta(hours=2)).isoformat()
    db.execute(
        "INSERT INTO competitions(id,name,created_at) VALUES(903,'league',?)", (at,)
    )
    db.executemany(
        "INSERT INTO teams(id,canonical_name,created_at) VALUES(?,?,?)",
        [(900 + i, str(i), at) for i in range(41)],
    )
    db.executemany(
        """INSERT INTO fixtures(id,competition_id,kickoff_utc,home_team_id,away_team_id)
        VALUES(?,903,?,900,?)""",
        [(i, ko, 900 + i) for i in range(1, 41)],
    )
    db.executemany(
        """INSERT INTO source_match_links
        (fixture_id,source,source_match_id,method,status,mapped_at,confirmed_at)
        VALUES (?,'srct',?,'manual','linked',?,?)""",
        [(i, str(i), at, at) for i in range(1, 41)],
    )
    empty = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=now)
    assert empty["competitions"][0]["identity_linked_n"] == 40
    assert empty["competitions"][0]["cid177_pct"] == 0.0
    assert empty["degraded_reason"] == "cid177_no_complete_quotes"
    for i in (1, 2):
        db.execute(
            """INSERT INTO quote_observations
          (id,source,observed_at,parse_version,raw_sha256,created_at)
          VALUES(?,'srct',?,'v1',?,?)""",
            (i, at, str(i) * 64, at),
        )

    def price(selection: str, obs: int, odds: float) -> None:
        db.execute(
            """INSERT INTO odds_snapshots
          (fixture_id,market_code,selection_code,source,odds,
           observed_at,captured_at,created_at,observation_id)
          VALUES (1,'had',?,'srct:1x2:177',?,?,?,?,?)""",
            (selection, odds, at, at, at, obs),
        )

    price("h", 1, 2.0)
    price("d", 1, 3.0)
    price("a", 2, 4.0)
    assert (
        ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=now)[
            "competitions"
        ][0]["cid177_pct"]
        == 0.0
    )
    price("a", 1, 4.1)
    good = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=now)
    assert good["competitions"][0]["cid177_pct"] == 2.5


def test_ledger_stops_renamed_samples_and_ambiguous_history(tmp_path: Path) -> None:
    source = tmp_path / "source.sqlite"
    dst = tmp_path / "backup.sqlite"
    touched = Entry("touch", "run22", "M0", ("sid:22",), "historical")
    with ledger(source, create=True) as store:
        store.append(
            [
                touched,
                Entry("alias", "a", "M1", ("sid:22", "jc:old"), "kickoff"),
                Entry("alias", "b", "M2", ("jc:old", "jc:new"), "rescheduled"),
                Entry("trial", "failed", "M0", (), "error"),
                Entry("coverage", "complete", "all", ("future",), "verified"),
            ]
        )
        assert store.append([touched]) == 0
        with pytest.raises(PermissionError):
            store.reserve("false-holdout", ("jc:new",), history_receipt="complete")
        with pytest.raises(PermissionError):
            store.reserve("unknown", ("absent",), history_receipt="complete")
        store.reserve("reserved", ("future",), history_receipt="complete")
        gate = store.access()
        assert gate.status("jc:new") == Status.TOUCHED
        assert gate.status("absent") == Status.UNKNOWN
        assert gate.status("future") == Status.RESERVED
        assert gate.attempts == {"M0": 1}
        gate.require_development(["sid:22", "jc:new"])
        with pytest.raises(PermissionError):
            gate.require_development(["sid:22", "future"])
        with pytest.raises(PermissionError):
            gate.require_development(["sid:22"], origin="stale-cache")
        with pytest.raises(sqlite3.IntegrityError):
            store.connection.execute("DELETE FROM evidence")
        with pytest.raises(sqlite3.IntegrityError):
            store.connection.execute("UPDATE evidence SET family='other'")
    with pytest.raises(ValueError, match="changed evidence"), ledger(source) as store:
        store.append([Entry("touch", "run22", "M2", ("x",), "tamper")])
    assert backup(source, dst)
    with ledger(dst, readonly=True) as store:
        assert gate == store.access()
    with pytest.raises(FileExistsError):
        backup(source, dst)


def test_inventory_counts_symlinks_as_unverified_without_mutation(
    tmp_path: Path,
) -> None:
    raw = tmp_path / "lake" / "raw"
    raw.mkdir(parents=True)
    (raw / "a").write_bytes(b"fixed")
    (tmp_path / "catalog").symlink_to(raw)
    result = research_audit.inventory(
        StorageLayout(tmp_path), disk_warning_gib=25.0, active=[raw / "a"]
    )
    assert result["publication_recovery"] == "unverified"
    assert (
        result["full_remat_min_free_disk_bytes"]
        == research_audit.FULL_REMAT_MIN_FREE_DISK_BYTES
    )
    assert (raw / "a").read_bytes() == b"fixed"
    assert not (tmp_path / "workstation").exists()


def test_supply_denominator_frozen_before_selection() -> None:
    from goalx_backend.evaluation.opportunities import Opportunity, Supply, coverage

    keys = [
        Opportunity(
            "2026-W48",
            "league",
            str(i),
            "v1",
            datetime(2026, 11, 24, 11, tzinfo=UTC),
            "had",
        )
        for i in range(4)
    ]
    facts = {
        keys[0]: Supply(True, False, None, True, None, "no_book"),
        keys[1]: Supply(True, True, True, True, True, ticket_ids=("x",)),
        keys[2]: Supply(True, True, True, True, True, ticket_ids=("x",)),
    }
    report = coverage(keys, facts, source="srct", contract="177/90m")
    overall = report["overall"]
    assert isinstance(overall, dict)
    assert overall["first_loss"] == {"no_book": 1, "missing_receipt": 1}
    assert overall["reverse"] == {"official_only": 1, "both": 2, "unknown": 1}
    assert overall["tickets"] == 1
    assert overall["funnel"]["ticket_admissible"]["confirmed"] == 2
    assert overall["funnel"]["ticket_admissible"]["of_total"] is None
    assert coverage([], {}, source="srct", contract="47")["status"] == "not_applicable"
    assert (
        coverage(None, {}, source="srct", contract="47")["status"] == "unknown_schedule"
    )
    with pytest.raises(ValueError, match="duplicate"):
        coverage([*keys, keys[0]], facts, source="srct", contract="177")
