"""Wave C tests: BetLegView match_code/teams enrichment & real slippage/CLV."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from goalx_backend.api import bets as api_bets
from goalx_backend.betting import account
from goalx_backend.data import fixtures as fx_store
from goalx_backend.models import BetMode


def test_bet_leg_view_enriches_match_code_and_teams_plus_slippage_clv(
    db: sqlite3.Connection,
) -> None:
    """Verify fixture_briefs_by_ids enrichment & real slippage/CLV attribution."""
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC).isoformat()
    comp_id = fx_store.upsert_competition(db, "EPL")
    h_id = fx_store.upsert_team(db, "Arsenal")
    a_id = fx_store.upsert_team(db, "Chelsea")
    fx_id = fx_store.upsert_fixture(
        db, comp_id, "2026-12-26T16:00:00+00:00", h_id, a_id
    )
    db.execute(
        """
        INSERT INTO match_codes (fixture_id, kind, code, business_date, is_single)
        VALUES (?, 'jingcai', '周六001', '2026-12-26', 1)
        """,
        (fx_id,),
    )
    bet_id = int(
        db.execute(
            """
            INSERT INTO bets (
                mode, market_kind, purchased, decision_stage, stake_cents,
                status, profit_cents, settled_at, created_at, clv
            ) VALUES (
                'paper', 'fixed', 1, 'locked_paper', 10000,
                'won', 12000, ?, ?, 0.04
            )
            """,
            (now, now),
        ).lastrowid
        or 0
    )
    db.execute(
        """
        INSERT INTO bet_legs (
            bet_id, fixture_id, market_code, selection_code, locked_odds
        ) VALUES (?, ?, 'had', 'h', 2.20)
        """,
        (bet_id, fx_id),
    )
    db.execute(
        """
        INSERT INTO bet_execution_receipts (
            bet_id, outcome, decision_joint_odds, terminal_odds,
            slippage_odds, slippage_ev_delta, bankroll_delta_cents, recorded_at
        ) VALUES (?, 'purchased', 2.20, 2.10, -0.10, -0.05, 0, ?)
        """,
        (bet_id, now),
    )
    db.commit()

    # Check fixture_briefs_by_ids & api/bets list_bets enrichment.
    briefs = fx_store.fixture_briefs_by_ids(db, [fx_id])
    assert briefs[fx_id].match_code == "周六001"
    assert briefs[fx_id].home_team == "Arsenal"
    assert briefs[fx_id].away_team == "Chelsea"

    listed = api_bets.list_bets(db, mode=BetMode.PAPER, only_open=False)
    hit = next(b for b in listed if b.id == bet_id)
    assert hit.legs[0].match_code == "周六001"
    assert hit.legs[0].home_team == "Arsenal"
    assert hit.legs[0].away_team == "Chelsea"

    # Check real slippage & CLV totals in paper_account_face.
    face = account.paper_account_face(db)
    assert face.receipts_n == 1
    assert face.slippage_delta_total == pytest.approx(-5.0)
    assert face.clv_bets_n == 1
    assert face.clv_delta_total == pytest.approx(0.04 * 2.20 * 100.0)
