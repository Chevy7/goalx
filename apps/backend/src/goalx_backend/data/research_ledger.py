"""
Protected append-only experiment history and pre-read authorizations.

This ledger belongs with workstation evidence. It must be backed up independently
of the disposable research catalog. An unseen identifier is unknown, never fresh.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from goalx_backend.db import utc_now_iso

_DDL = """
CREATE TABLE IF NOT EXISTS evidence(
    seq INTEGER PRIMARY KEY, type TEXT NOT NULL, event TEXT NOT NULL,
    family TEXT NOT NULL, entities TEXT NOT NULL, origin TEXT NOT NULL,
    stamp TEXT NOT NULL, UNIQUE(type,event)
) STRICT;
CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON evidence
BEGIN SELECT RAISE(ABORT,'immutable evidence'); END;
CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON evidence
BEGIN SELECT RAISE(ABORT,'immutable evidence'); END;
"""
type Action = Literal[
    "touch",
    "reserve",
    "alias",
    "trial",
    "manifest",
    "reveal",
    "coverage",
    "approval",
    "scope",
    "freeze",
    "report",
]


class Status(StrEnum):
    """Eligibility is global across families and follows aliases."""

    TOUCHED = "touched_development_only"
    UNKNOWN = "history_unknown"
    RESERVED = "reserved_metadata_only"
    CONTAMINATED = "reservation_contaminated"


@dataclass(frozen=True)
class Entry:
    """Stable identity for an import, an attempted hypothesis or a contact."""

    action: Action
    key: str
    family: str
    aliases: tuple[str, ...]
    origin: str

    def fields(self) -> tuple[str, ...]:
        """Canonical content for exact-retry comparisons."""
        if (
            not self.key
            or not self.family
            or not self.origin
            or any(not key.strip() for key in self.aliases)
            or (
                not self.aliases
                and self.action in {"touch", "reserve", "alias", "reveal"}
            )
        ):
            raise ValueError("unscoped research entry")
        return (
            self.action,
            self.key,
            self.family,
            json.dumps(sorted(set(self.aliases))),
            self.origin,
        )


@contextmanager
def ledger(
    path: Path, *, create: bool = False, readonly: bool = False
) -> Generator[SampleTouchLedger]:
    """Open only an explicit journal. A reader never creates an empty one."""
    if create and readonly:
        raise ValueError("cannot create in read-only mode")
    mode = "ro" if readonly else ("rwc" if create else "rw")
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=5
    )
    try:
        conn.execute("PRAGMA recursive_triggers=ON")
        if create:
            conn.executescript(_DDL)
        conn.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
        yield SampleTouchLedger(conn)
        conn.commit()
    finally:
        conn.close()


def backup(path: Path, output: Path) -> str:
    """Verified online backup to a new path. Never replace an earlier generation."""
    with output.open("xb"):
        pass
    with ledger(path, readonly=True) as journal:
        dst = sqlite3.connect(output, timeout=5)
        try:
            journal.connection.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("ledger backup corrupted")
        finally:
            dst.close()
    with output.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@dataclass(frozen=True)
class Access:
    """Snapshot allow-list computed before loading any value or hitting a cache."""

    touched: frozenset[str]
    reserved: frozenset[str]
    attempts: dict[str, int]
    origins: frozenset[str]
    matches: frozenset[tuple[str, str]] = frozenset()

    grants: frozenset[tuple[str, str, str, str]] = frozenset()

    def status(self, key: str) -> Status:
        """Report unknown or reserved history without claiming independence."""
        if key in self.reserved:
            return Status.CONTAMINATED if key in self.touched else Status.RESERVED
        return Status.TOUCHED if key in self.touched else Status.UNKNOWN

    def require_development(
        self, keys: Sequence[str], *, origin: str | None = None
    ) -> None:
        """No partial returns, including on aliases or derived/cache reads."""
        if not keys or any(self.status(k) != Status.TOUCHED for k in keys):
            raise PermissionError("outside touched development allow-list")
        if origin is not None and origin not in self.origins:
            raise PermissionError("unregistered manifest")

    def development_pairs(self) -> frozenset[tuple[str, str]]:
        """Exact catalog pairs only. No cross-product of two known populations."""
        return frozenset(
            (mid, sid)
            for mid, sid in self.matches
            if self.status(f"jc:{mid}") == Status.TOUCHED
            and self.status(f"sid:{sid}") == Status.TOUCHED
        )

    def metadata_upper_bound(self, keys: Sequence[str]) -> dict[str, int]:
        """Only counts of canonical, registry-known reserved units are disclosed."""
        counts = Counter(self.status(key).value for key in set(keys))
        return dict(counts)


class HypothesisTrialRegistry:
    """A frozen ledger reference and a concrete attempt are different units."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Share the enclosing journal transaction."""
        self.connection = conn

    def append(self, entries: Iterable[Entry]) -> int:
        """Batch import, rejecting a changed replay before committing any row."""
        stamp = utc_now_iso()
        start = self.connection.total_changes
        for entry in entries:
            fields = entry.fields()
            result = self.connection.execute(
                "INSERT INTO evidence(type,event,family,entities,origin,stamp) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(type,event) DO NOTHING",
                (*fields, stamp),
            )
            if not result.rowcount:
                previous = self.connection.execute(
                    "SELECT type,event,family,entities,origin FROM evidence "
                    "WHERE type=? AND event=?",
                    fields[:2],
                ).fetchone()
                if previous != fields:
                    raise ValueError(f"changed evidence: {entry.key}")
        return self.connection.total_changes - start

    def counts(self) -> dict[str, int]:
        """Trial counts by hypothesis family, including failed runs."""
        return dict(
            self.connection.execute(
                "SELECT family,count(*) FROM evidence WHERE type='trial' GROUP BY 1"
            )
        )


class SampleTouchLedger(HypothesisTrialRegistry):
    """Connect aliases, tickets and draws across all families."""

    def access(self) -> Access:  # noqa: C901 - traverse once per read campaign
        """Follow the complete alias graph, including aliases learned after a touch."""
        graph: dict[str, set[str]] = defaultdict(set)
        touched: set[str] = set()
        reserved: set[str] = set()
        origins: set[str] = set()
        matches: set[tuple[str, str]] = set()
        grants: set[tuple[str, str, str, str]] = set()
        for action, event, family, entities, origin in self.connection.execute(
            "SELECT type,event,family,entities,origin FROM evidence"
        ):
            keys = json.loads(entities)
            if action in {"trial", "scope", "approval"}:
                grants.add((action, event, family, origin))
            elif action == "manifest":
                origins.add(origin)
            elif action == "alias":
                matches.update(
                    (mid[3:], sid[4:])
                    for mid in keys
                    if mid.startswith("jc:")
                    for sid in keys
                    if sid.startswith("sid:")
                )
                for key in keys[1:]:
                    graph[keys[0]].add(key)
                    graph[key].add(keys[0])
            elif action in {"touch", "reveal"}:
                touched.update(keys)
            elif action == "reserve":
                reserved.update(keys)

        def expand(seed: set[str]) -> frozenset[str]:
            pending = list(seed)
            while pending:
                for other in graph.get(pending.pop(), ()):
                    if other not in seed:
                        pending.append(other)
                        seed.add(other)
            return frozenset(seed)

        return Access(
            expand(touched),
            expand(reserved),
            self.counts(),
            frozenset(origins),
            frozenset(matches),
            frozenset(grants),
        )

    def reveal_count(self) -> int:
        """Count all consumed confirmations, including interrupted ones."""
        row = self.connection.execute(
            "SELECT COUNT(*) FROM evidence WHERE type='reveal'"
        ).fetchone()
        return int(row[0])

    def record(self, action: Action, key: str) -> Entry | None:
        """Read one authorization or terminal result without touching a label."""
        row = self.connection.execute(
            "SELECT family,entities,origin FROM evidence WHERE type=? AND event=?",
            (action, key),
        ).fetchone()
        return (
            Entry(action, key, row[0], tuple(json.loads(row[1])), row[2])
            if row
            else None
        )

    def reserve(self, key: str, ids: tuple[str, ...], *, history_receipt: str) -> None:
        """Reserve only IDs with complete contact history before diagnostics."""
        access = self.access()
        if not ids or any(access.status(x) != Status.UNKNOWN for x in ids):
            raise PermissionError("touched or already reserved")
        covered: set[str] = set()
        for (entities,) in self.connection.execute(
            "SELECT entities FROM evidence WHERE type='coverage' AND event=?",
            (history_receipt,),
        ):
            covered.update(json.loads(entities))
        if not set(ids) <= covered:
            raise PermissionError("incomplete contact history")
        self.append([Entry("reserve", key, "all", ids, history_receipt)])
