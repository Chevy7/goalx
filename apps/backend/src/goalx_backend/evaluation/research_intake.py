"""Reconcile only identifiers from the frozen development archives."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from goalx_backend.data.research_ledger import Entry, ledger


def digest(path: Path) -> str:
    """SHA-256 of the supplied immutable artifact."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_menu(directory: Path) -> str:
    """Reject partial or substituted archival files before parsing observations."""
    index = directory / "SHA256SUMS"
    expected = {
        "days.csv",
        "fixtures.csv",
        "pairs.csv",
        "sources.csv",
        "weeks.csv",
        "report.md",
    }
    for row in index.read_text().splitlines():
        fingerprint, name = row.split("  ")
        if name not in expected or digest(directory / name) != fingerprint:
            raise ValueError("unverified menu artifact")
        expected.remove(name)
    if expected:
        raise ValueError("incomplete menu")
    return digest(index)


def _history(database: Path) -> tuple[list[Entry], dict[str, int]]:
    # Only a closed, isolated Online Backup is accepted. No attached live/WAL reads.
    fp = digest(database)
    by_match: dict[str, list[int]] = defaultdict(list)
    years: dict[str, str] = {}
    with closing(
        sqlite3.connect(
            database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=5
        )
    ) as conn:
        for sid, yr, run in conn.execute("""
            SELECT match_key,substr(match_date,1,4),run_id FROM backtest_predictions
            WHERE run_id IN (20,21,22,23) ORDER BY match_key,run_id"""):
            by_match[sid].append(run)
            years[sid] = yr
        aliases = [
            Entry(
                "alias",
                f"catalog:{mid}:{sid}",
                "catalog",
                (f"jc:{mid}", f"sid:{sid}"),
                fp,
            )
            for mid, sid in conn.execute("""SELECT jc_match_id,sid FROM jc_srct_catalog
             WHERE status='linked' AND strict=1 AND sid IN (
               SELECT match_key FROM backtest_predictions WHERE run_id IN (20,21,22,23)
             ) AND NOT coalesce(json_extract(meta,'$.orientation_swap'),0)
             AND score_check!='mismatch'""")
        ]
    counts = Counter({"run_union": len(by_match)})
    for sid, runs in by_match.items():
        yr = years[sid]
        counts[f"{yr}_union"] += 1
        if set(runs) == {20, 21, 22, 23}:
            counts[f"{yr}_intersection"] += 1
        aliases.append(
            Entry(
                "touch",
                f"runs:{runs}:{sid}",
                "historical_prediction",
                (f"sid:{sid}",),
                fp,
            )
        )
    return aliases, dict(counts)


def _trials(attempts: Path, edge: Path) -> Iterator[Entry]:
    fp = digest(attempts)
    for record in json.loads(attempts.read_bytes()):
        key = f"attempt:{record['h_id']}:{record['window_key']}"
        yield Entry("trial", key, record["family"], (record["ledger_ref"],), fp)
    edge_fp = digest(edge)
    for item in json.loads(edge.read_bytes()):
        yield Entry(
            "manifest",
            f"edge-ledger:{item['id']}",
            "documented_hypothesis",
            (),
            edge_fp,
        )


def register_baseline(
    *, journal: Path, database: Path, attempts: Path, edge: Path, menu: Path
) -> dict[str, object]:
    """Import Run 20-23, actual attempts, the E ledger and reviewed menu IDs once."""
    if Path(str(database) + "-wal").exists():
        raise ValueError("closed research backup required")
    history, counts = _history(database)
    trials = list(_trials(attempts, edge))
    fingerprint = verify_menu(menu)
    with (menu / "days.csv").open(encoding="utf-8-sig") as f:
        days = [x["编号日"] for x in csv.DictReader(f)]
    with (menu / "fixtures.csv").open(encoding="utf-8-sig") as f:
        # The reviewed manifest is explicitly development-only. Read no outcomes.
        ids = [(x["day"], x["mid"], x["fid"], x["sid"]) for x in csv.DictReader(f)]
    docs = {e.key for e in trials if e.action == "manifest"}
    with ledger(journal, create=True) as store:
        added = store.append([*history, *trials])
        # Compute intersections against the historical population, including on retry.
        known = {key for item in history for key in item.aliases}
        overlap = sum(
            f"jc:{mid}" in known or f"sid:{sid}" in known for _, mid, _, sid in ids
        )
        contacts = [Entry("manifest", "menu:" + fingerprint, "menu", (), fingerprint)]
        contacts.extend(
            Entry(
                "touch",
                f"menu-day:{day}",
                "official_calendar",
                (f"day:{day}",),
                fingerprint,
            )
            for day in days
        )
        for day, mid, fid, sid in ids:
            key = f"menu:{day}:{mid}"
            entities = (f"jc:{mid}", f"fixture:{fid}") + (
                (f"sid:{sid}",) if sid else ()
            )
            contacts.extend(
                (
                    Entry("touch", key, "menu_and_followup", entities, fingerprint),
                    Entry("alias", key, "menu", entities, fingerprint),
                )
            )
        added += store.append(contacts)
        counts.update(
            {
                "menu_rows": len(ids),
                "number_days": len(days),
                "fixture_days": len({d for d, *_ in ids}),
                "menu_overlap_by_id": overlap,
                "menu_overlap_unknown": len(ids) - overlap,
                "inserted": added,
                "documented_hypotheses": len(docs),
                "documented_refs_with_attempts": len(
                    {e.aliases[0] for e in trials if e.action == "trial"} & docs
                ),
            }
        )
        reveals = store.connection.execute(
            "SELECT COUNT(*) FROM evidence WHERE type='reveal'"
        ).fetchone()[0]
        return {
            "counts": counts,
            "attempts_by_family": store.counts(),
            "manifest": fingerprint,
            "independent_window": None,
            "reveal_count": reveals,
        }
