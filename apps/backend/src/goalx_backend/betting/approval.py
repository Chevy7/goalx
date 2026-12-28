"""
Same-menu checks on new proposals and paper locks.

Manual records make no claim of estimated edge. They still require the official
menu and strict change window. Quantitative drafts additionally require full
ticket admission, including a check for commits since the pricing read.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from goalx_backend.betting import decision, saleable, ticket
from goalx_backend.betting.decision import official_face
from goalx_backend.data import jc_menu
from goalx_backend.data.decision_supply import menu_receipt
from goalx_backend.data.selection import LegRef
from goalx_backend.db import read_revision
from goalx_backend.models import BetMode, LegInput


class RepriceRequired(ValueError):
    """A proposal cannot be reused following a change or lapse of evidence."""


@dataclass(frozen=True)
class Approval:
    """Short-lived in-process decision. Never accepted from a client."""

    legs: list[LegInput]
    revision: int | None


def revalue(
    conn: sqlite3.Connection,
    legs: list[LegInput],
    stake: float,
    at: datetime,
    *,
    mode: BetMode = BetMode.PAPER,
) -> Approval:
    """Do model work before acquiring a write lock. Ignore client numerics."""
    if all(leg.valuation_id is None for leg in legs):
        return Approval(legs, None)
    revision = read_revision(conn)
    try:
        refs = [
            LegRef.model_validate(
                {
                    "fixture_id": leg.fixture_id,
                    "market_code": leg.market_code,
                    "selection_code": leg.selection_code,
                    "goal_line": leg.goal_line,
                    "valuation_id": leg.valuation_id,
                    "quoted_odds": leg.locked_odds,
                }
            )
            for leg in legs
        ]
        entries = ticket.resolve(
            decision.read_book(conn, at, [leg.fixture_id for leg in legs]),
            ticket.Draft(ticket_id="lock", legs=refs),
        )
        joint = ticket.evaluate(
            entries,
            at,
            stake,
            ticket.Exposure.read(conn, mode),
        )
    except ValueError as exc:
        raise RepriceRequired("revaluation_required") from exc
    if joint.reasons:
        raise RepriceRequired(",".join(joint.reasons))
    return Approval(
        [
            leg.model_copy(update={"valuation_receipt": entry.value.model_dump_json()})
            for leg, entry in zip(legs, entries, strict=True)
        ],
        revision,
    )


def check_menu(
    conn: sqlite3.Connection, approved: Approval, *, manual_price: bool = False
) -> None:
    """At commit recheck prices, lines, full-page switches and effective deadlines."""
    if approved.revision is not None and read_revision(conn) != approved.revision:
        raise RepriceRequired("evidence_changed")
    at = datetime.now(UTC)
    page = menu_receipt(conn, at)
    if not page:
        raise RepriceRequired("official_menu_unavailable")
    beat = int(at.timestamp() * 1000)
    menus: dict[int, jc_menu.AnchorMenu] = {}
    proofs: dict[int, saleable.DecisionEvidence] = {}
    requests: list[saleable.LegRequest] = []
    for leg in approved.legs:
        fid = leg.fixture_id
        face = official_face(conn, page, fid, at)
        if not face or not (part := face.menu.market(leg.market_code)):
            raise RepriceRequired("sale_status_unknown")
        if not manual_price and part.prices.get(leg.selection_code) != leg.locked_odds:
            raise RepriceRequired("quote_changed")
        menus[fid] = face.menu
        requests.append(
            saleable.LegRequest(fid, leg.market_code, leg.selection_code, leg.goal_line)
        )
        proofs[fid] = saleable.DecisionEvidence(
            int(face.stop(leg.market_code).timestamp() * 1000),
            None,
            None,
            int(page.ready.timestamp() * 1000),
            int(page.seen.timestamp() * 1000),
            part.last_seen_at,
        )
    verdict = saleable.admit_ticket(
        beat, requests, menus, saleable.STRICT, proofs=proofs
    )
    # This gate validates sale only. Versioned recommendations already passed revalue().
    problems = set(verdict.problems) - {"adverse_risk_unknown", "reference_unknown"}
    if problems:
        raise RepriceRequired(",".join(sorted(problems)))
