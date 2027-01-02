"""
SQLite store for ``anchor_sentinel_weekly`` (ADR-0008 ``data`` ownership).

Owns the append-only weekly anchor sentinel table reads and writes so online
``api/ops`` can read the latest weekly sentinel face without depending upward on
``goalx_backend.evaluation``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from goalx_backend import db as db_mod

AXIS_COVERAGE_SECOND = "coverage_second"
AXIS_COVERAGE_ANCHOR = "coverage_anchor"
AXIS_DEV_ODDS = "dev_odds"
AXIS_DEV_PROB = "dev_prob"
AXES: tuple[str, ...] = (
    AXIS_COVERAGE_SECOND,
    AXIS_COVERAGE_ANCHOR,
    AXIS_DEV_ODDS,
    AXIS_DEV_PROB,
)
AXIS_COVERAGE_SECOND_AH = "coverage_second_ah"
AXIS_COVERAGE_SECOND_OU = "coverage_second_ou"
AXIS_DEV_PROB_AH = "dev_prob_ah"
AXIS_DEV_PROB_OU = "dev_prob_ou"
LINE_AXES: tuple[str, ...] = (
    AXIS_COVERAGE_SECOND_AH,
    AXIS_COVERAGE_SECOND_OU,
    AXIS_DEV_PROB_AH,
    AXIS_DEV_PROB_OU,
)


def prev_week_odds_median(
    conn: sqlite3.Connection, prev_year: int, prev_week: int
) -> float | None:
    """Return latest persisted ``dev_odds`` median for ``(prev_year, prev_week)``."""
    row = conn.execute(
        """
        SELECT status, metrics_json FROM anchor_sentinel_weekly
        WHERE iso_year = ? AND iso_week = ? AND axis = ?
        ORDER BY id DESC LIMIT 1
        """,
        (prev_year, prev_week, AXIS_DEV_ODDS),
    ).fetchone()
    if row is None:
        return None
    median_value = json.loads(str(row["metrics_json"])).get("median")
    return float(median_value) if median_value is not None else None


def insert_week_verdict_rows(
    conn: sqlite3.Connection,
    rows: Sequence[tuple[int | str | None, ...]],
) -> None:
    """Atomically append weekly axis verdict rows to ``anchor_sentinel_weekly``."""
    with db_mod.atomic(conn):
        for row in rows:
            conn.execute(
                """
                INSERT INTO anchor_sentinel_weekly
                    (iso_year, iso_week, axis, status, n_fixtures,
                     metrics_json, note, computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )


def latest_week_face(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """
    Return the latest ISO-week verdict row per sentinel axis.

    Orders by ``(iso_year, iso_week)`` descending with ``id`` tie-break so manual
    historical backfills never roll the sentinel surface backward to an older week.
    """
    if not db_mod.table_exists(conn, "anchor_sentinel_weekly"):
        return {}
    face: dict[str, dict[str, Any]] = {}
    for axis in (*AXES, *LINE_AXES):
        row = conn.execute(
            """
            SELECT iso_year, iso_week, status, n_fixtures, metrics_json,
                   computed_at
            FROM anchor_sentinel_weekly
            WHERE axis = ?
            ORDER BY iso_year DESC, iso_week DESC, id DESC LIMIT 1
            """,
            (axis,),
        ).fetchone()
        if row is None:
            continue
        face[axis] = {
            "iso_year": int(row["iso_year"]),
            "iso_week": int(row["iso_week"]),
            "status": str(row["status"]),
            "n_fixtures": int(row["n_fixtures"]),
            "metrics": json.loads(str(row["metrics_json"])),
            "computed_at": str(row["computed_at"]),
        }
    return face
