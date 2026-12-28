"""Cutoff evidence shared by replay, publication and decision-time consumers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal

import duckdb


class EvidenceGrade(StrEnum):
    """Only A can support a live decision. B requires explicit source-clock research."""

    STRICT = "A_STRICT_LIVE_PIT"
    SOURCE = "B_SOURCE_CLOCK_RESEARCH"
    BENCHMARK = "C_POST_CUTOFF_BENCHMARK"
    QUARANTINED = "D_QUARANTINED"


def utc_time(value: object) -> datetime | None:
    """Reject unknown offsets instead of interpreting a naive time in the host zone."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    """
    One observation, its source version, reader publication and identity ruling.

    For coarse timestamps supply the latest possible instant of availability.
    A publication must refer to the same observation, not the current global watermark.
    """

    received: datetime | None
    published_read: datetime | None
    identity_confirmed: datetime | None
    source_published: datetime | None = None
    revoked: datetime | None = None
    quarantined: bool = False
    uncertainty: timedelta = timedelta(0)

    def grade(self, cutoff: datetime) -> EvidenceGrade:
        """Classify a version for a specific decision, never by ingestion order."""
        t = utc_time(cutoff)
        clocks = (self.received, self.published_read, self.identity_confirmed)
        if (
            self.quarantined
            or self.uncertainty < timedelta(0)
            or t is None
            or self.received is None
            or self.identity_confirmed is None
            or any(
                v is not None and utc_time(v) is None
                for v in (*clocks, self.source_published, self.revoked)
            )
        ):
            return EvidenceGrade.QUARANTINED
        if (self.revoked is not None and self.revoked <= t) or (
            self.published_read is not None and self.published_read < self.received
        ):
            return EvidenceGrade.QUARANTINED
        if self.source_published is not None and self.source_published > t:
            return EvidenceGrade.BENCHMARK
        if (
            self.published_read is not None
            and t
            - max(
                self.published_read,
                self.identity_confirmed,
                self.source_published or self.received,
            )
            >= self.uncertainty
        ):
            return EvidenceGrade.STRICT
        if self.source_published is not None:
            return EvidenceGrade.SOURCE
        return EvidenceGrade.QUARANTINED


@dataclass(frozen=True, slots=True)
class Version[T]:
    """Stable edition of one logical quote group. A withdrawal carries no prices."""

    observation_id: str
    evidence: Evidence
    value: T | None


def visible_version[T](
    versions: Iterable[Version[T]], cutoff: datetime
) -> Version[T] | None:
    """Resolve one visible observation or abstain on simultaneous changes."""
    latest = None
    latest_at = None
    conflict = False
    for v in versions:
        if v.evidence.grade(cutoff) != EvidenceGrade.STRICT:
            continue
        at = v.evidence.received
        if at is None:
            continue
        if latest_at is None or at > latest_at:
            latest, latest_at, conflict = v, at, False
        elif at == latest_at and latest is not None:
            conflict |= v.value != latest.value
            if v.observation_id > latest.observation_id:
                latest = v
    return None if conflict else latest


type PriceTable = Literal["odds_change_event", "market_quote", "jc_sp_change_event"]


def cutoff_sql(
    con: duckdb.DuckDBPyConnection,
    table: PriceTable,
    grade: EvidenceGrade,
) -> str:
    """
    Predicate for price relation p joined to a per-event cut.t (TIMESTAMPTZ).

    Archived silver schemas have no proof of the first readable version. They
    remain usable on the explicit source clock, never as strict observations.
    On two-way pages only open_* has a source clock.
    """
    if grade not in (EvidenceGrade.STRICT, EvidenceGrade.SOURCE):
        raise ValueError("decision inputs require A or explicit B research")
    names = {
        str(row[0]): str(row[1]) for row in con.execute(f"DESCRIBE {table}").fetchall()
    }
    source = "open_at" if table == "market_quote" else "published_at"
    required = {"observed_at", source}
    if grade == EvidenceGrade.STRICT:
        required.update({"published_read_at", "identity_confirmed_at"})
    if any(names.get(col) != "TIMESTAMP WITH TIME ZONE" for col in required):
        return "FALSE"
    parts = ["isfinite(p.observed_at)"]
    if grade == EvidenceGrade.SOURCE:
        parts.append(f"isfinite(p.{source}) AND p.{source} <= cut.t")
    else:
        parts.extend(
            (
                f"(p.{source} IS NULL OR "
                f"(isfinite(p.{source}) AND p.{source} <= cut.t))",
                "p.observed_at <= cut.t",
                "p.published_read_at BETWEEN p.observed_at AND cut.t",
                "isfinite(p.identity_confirmed_at)",
                "p.identity_confirmed_at <= cut.t",
            )
        )
    if grade == EvidenceGrade.STRICT and "available_upper_at" in names:
        # Upper endpoint of the clock precision interval for the entire chain.
        if names["available_upper_at"] != "TIMESTAMP WITH TIME ZONE":
            return "FALSE"
        parts.append("p.available_upper_at BETWEEN p.published_read_at AND cut.t")
    if "revoked_at" in names:
        if names["revoked_at"] != "TIMESTAMP WITH TIME ZONE":
            return "FALSE"
        parts.append("(p.revoked_at IS NULL OR p.revoked_at > cut.t)")
    if "quarantined" in names:
        parts.append("p.quarantined IS FALSE")
    return " AND ".join(parts)
