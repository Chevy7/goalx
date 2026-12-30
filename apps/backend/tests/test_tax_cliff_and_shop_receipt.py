"""Ticket 11 (D-4 / UX-3 / Rule U4): TaxCliff, Portfolio Kelly & Shop Receipts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend import db as db_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.tax_cliff import (
    PortfolioTicketInput,
    concurrent_portfolio_kelly,
    evaluate_tax_cliff,
)
from goalx_backend.config import Settings
from goalx_backend.db import migrate
from goalx_backend.main import create_app
from goalx_backend.models import BetMode, LegInput, MarketKind


def _make_app_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "test_w2_11.sqlite"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        migrate(conn)
        conn.commit()
    finally:
        conn.close()
    settings = Settings(
        db_path=db_path,
        corpus_root=corpus_root,
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
    )
    app = create_app(settings=settings)
    return TestClient(app), db_path


def _seed_fixtures(db_path: Path, fixture_ids: tuple[int, ...]) -> None:
    conn = db_mod.connect(db_path)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO competitions (id, name, created_at) "
            "VALUES (1, '欧冠', '2026-12-25T00:00:00Z')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO teams (id, canonical_name, created_at) "
            "VALUES (1, '阿森纳', '2026-12-25T00:00:00Z')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO teams (id, canonical_name, created_at) "
            "VALUES (2, '拜仁', '2026-12-25T00:00:00Z')"
        )
        for idx, fid in enumerate(fixture_ids):
            conn.execute(
                "INSERT OR IGNORE INTO fixtures "
                "(id, competition_id, kickoff_utc, home_team_id, away_team_id) "
                "VALUES (?, 1, ?, 1, 2)",
                (fid, f"2026-12-26T{18 + idx:02d}:00:00Z"),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_bet(
    db_path: Path,
    *,
    mode: BetMode,
    stake: float,
    legs: list[LegInput],
    snap_prob_model: float | None = 0.27,
) -> int:
    conn = db_mod.connect(db_path)
    try:
        bet_id = bt_store.create_bet(
            conn,
            mode=mode,
            market_kind=MarketKind.FIXED,
            stake=stake,
            strategy_version="w2-11-test",
        )
        for leg in legs:
            bt_store.add_leg(conn, bet_id, leg)
        if snap_prob_model is not None:
            conn.execute(
                "UPDATE bets SET snap_prob_model = ? WHERE id = ?",
                (snap_prob_model, bet_id),
            )
        conn.commit()
        return bet_id
    finally:
        conn.close()


# ---- Rule U4 exact tax cliff & walk-away floor tests ----


def test_rule_u4_tax_cliff_dead_zone_and_snap_cap() -> None:
    # 2.42 * 1.66 = 4.0172, p_conservative = 0.270
    dead = evaluate_tax_cliff(
        [2.42, 1.66],
        2600.0,
        conservative_prob=0.27,
    )
    assert dead.zone == "dead_zone"
    assert dead.blocked_by_default is True
    assert dead.allow_cross_cliff_override is False
    assert dead.tax_free_stake_cap == 2488.0
    # ¥2 base ticket round: 2 * 2.42 * 1.66 = 8.0344 -> 8.03; * 1300 = 10439.00
    assert dead.base_ticket_prize == 8.03
    assert dead.gross_prize == 10439.0
    assert dead.estimated_tax == round(10439.0 * 0.20, 2)
    assert dead.net_payout_after_tax == round(10439.0 - dead.estimated_tax, 2)
    assert dead.after_tax_ev is not None
    assert dead.after_tax_ev < 0.0
    assert dead.warning_message is not None

    safe = evaluate_tax_cliff(
        [2.42, 1.66],
        dead.tax_free_stake_cap,
        conservative_prob=0.27,
    )
    assert safe.zone == "tax_free"
    assert safe.blocked_by_default is False
    assert safe.estimated_tax == 0.0
    assert safe.gross_prize <= 10_000.0
    assert safe.after_tax_ev is not None
    assert safe.after_tax_ev > 0.0
    # Rule U4 exact floor: ceil(1 / 0.27 * 100) / 100 = 3.71
    assert safe.walk_away_odds_floor == 3.71


def test_base_ticket_rounding_prevents_silent_cliff() -> None:
    # 1.998 -> ¥2 base ticket = 3.996 -> ROUND_HALF_EVEN -> ¥4.00
    res = evaluate_tax_cliff([1.998], 5000.0, conservative_prob=0.52)
    assert res.base_ticket_prize == 4.0
    assert res.tax_free_stake_cap == 5000.0
    assert res.gross_prize == 10_000.0
    assert res.zone == "tax_free"

    over = evaluate_tax_cliff([1.998], 5002.0, conservative_prob=0.52)
    assert over.gross_prize == 10_004.0
    assert over.zone == "dead_zone"
    assert over.blocked_by_default is True


def test_above_cliff_allows_override_only_when_positive_ev() -> None:
    above_pos = evaluate_tax_cliff([5.0], 3000.0, conservative_prob=0.35)
    assert above_pos.zone == "above_cliff"
    assert above_pos.blocked_by_default is False
    assert above_pos.allow_cross_cliff_override is True
    assert above_pos.estimated_tax == 3000.0
    assert above_pos.net_payout_after_tax == 12_000.0
    # Taxed breakeven floor: 1 / (0.35 * 0.8) = 3.5714 -> 3.58
    assert above_pos.walk_away_odds_floor == 3.58

    above_neg = evaluate_tax_cliff([5.0], 3000.0, conservative_prob=0.20)
    assert above_neg.zone == "above_cliff"
    assert above_neg.allow_cross_cliff_override is False


def test_same_group_existing_prize_triggers_dead_zone() -> None:
    res = evaluate_tax_cliff(
        [2.5],
        2000.0,
        same_group_existing_prize=6000.0,
        conservative_prob=0.45,
    )
    assert res.combined_gross_prize == 11_000.0
    assert res.zone == "dead_zone"
    assert res.tax_free_stake_cap == 1600.0
    assert res.blocked_by_default is True


# ---- Baker-McHale concurrent portfolio Kelly tests ----


def test_portfolio_kelly_merges_same_direction_and_respects_cliff() -> None:
    # Two split tickets on the SAME fixture/direction must share the ¥10,000 cap.
    resp = concurrent_portfolio_kelly(
        bankroll=500_000.0,
        max_single_fraction=0.05,
        kelly_fraction=1.0,
        k_conservative=0.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="split-a",
                tax_group="2026-12-25",
                correlation_group="fx-101:hhad:-1:h",
                leg_odds=[2.42, 1.66],
                p_hat=0.30,
                sigma_p=0.01,
            ),
            PortfolioTicketInput(
                ticket_id="split-b",
                tax_group="2026-12-25",
                correlation_group="fx-101:hhad:-1:h",
                leg_odds=[2.42, 1.66],
                p_hat=0.30,
                sigma_p=0.01,
            ),
        ],
    )
    assert resp.method == "exact_state_tree"
    for alloc in resp.allocations:
        assert alloc.dead_zone_blocked is False
        assert alloc.recommended_stake % 2 == 0
        assert alloc.merged_group_gross_prize <= 10_000.0


def test_portfolio_kelly_shrinks_high_uncertainty_and_handles_neg_ev() -> None:
    low_sigma = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="sharp",
                tax_group="2026-12-25",
                correlation_group="fx-1",
                leg_odds=[2.50],
                p_hat=0.46,
                sigma_p=0.005,
            )
        ],
    )
    high_sigma = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="noisy",
                tax_group="2026-12-25",
                correlation_group="fx-1",
                leg_odds=[2.50],
                p_hat=0.46,
                sigma_p=0.04,
            )
        ],
    )
    neg_ev = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        tickets=[
            PortfolioTicketInput(
                ticket_id="bad",
                tax_group="2026-12-25",
                correlation_group="fx-2",
                leg_odds=[1.80],
                p_hat=0.50,
                sigma_p=0.01,
            )
        ],
    )
    # Single-haircut discipline (Ex-V4-8): no double Baker-McHale shrinkage cliff.
    assert high_sigma.allocations[0].baker_mchale_shrink == 1.0
    assert low_sigma.allocations[0].baker_mchale_shrink == 1.0
    assert (
        high_sigma.allocations[0].p_conservative
        < low_sigma.allocations[0].p_conservative
    )
    assert (
        high_sigma.allocations[0].recommended_stake
        < low_sigma.allocations[0].recommended_stake
    )
    assert neg_ev.allocations[0].recommended_stake == 0.0


# ---- API & append-only execution receipt tests ----


def test_tax_cliff_and_kelly_api_endpoints(tmp_path: Path) -> None:
    client, _ = _make_app_client(tmp_path)
    # Fresh read-only DB without bet_execution_receipts table must return [].
    assert client.get("/api/v1/bets/execution-receipts").status_code == 200
    assert client.get("/api/v1/bets/execution-receipts").json() == []

    cliff = client.post(
        "/api/v1/tax-cliff/evaluate",
        json={
            "leg_odds": [2.42, 1.66],
            "stake": 2600,
            "conservative_prob": 0.27,
        },
    )
    assert cliff.status_code == 200
    data = cliff.json()
    assert data["zone"] == "dead_zone"
    assert data["tax_free_stake_cap"] == 2488.0
    # In dead_zone (20% taxed), breakeven floor is ceil(1 / (0.27 * 0.8) * 100) / 100.
    assert data["walk_away_odds_floor"] == 4.63

    safe_api = client.post(
        "/api/v1/tax-cliff/evaluate",
        json={
            "leg_odds": [2.42, 1.66],
            "stake": 2488,
            "conservative_prob": 0.27,
        },
    )
    assert safe_api.status_code == 200
    assert safe_api.json()["zone"] == "tax_free"
    assert safe_api.json()["walk_away_odds_floor"] == 3.71

    bad_stake = client.post(
        "/api/v1/tax-cliff/evaluate",
        json={"leg_odds": [2.42], "stake": 101},
    )
    assert bad_stake.status_code == 422

    kelly = client.post(
        "/api/v1/portfolio-kelly/recommend",
        json={
            "bankroll": 50000,
            "tickets": [
                {
                    "ticket_id": "t1",
                    "tax_group": "2026-12-25",
                    "correlation_group": "f1",
                    "leg_odds": [2.42, 1.66],
                    "p_hat": 0.30,
                    "sigma_p": 0.01,
                },
                {
                    "ticket_id": "t2",
                    "tax_group": "2026-12-25",
                    "correlation_group": "f2",
                    "leg_odds": [2.10],
                    "p_hat": 0.52,
                    "sigma_p": 0.01,
                },
            ],
        },
    )
    # An anonymous numeric portfolio lacks a server-verifiable valuation.
    assert kelly.status_code == 422


def test_execution_receipt_live_paper_and_aborted_below_floor(tmp_path: Path) -> None:
    client, db_path = _make_app_client(tmp_path)
    _seed_fixtures(db_path, (101, 104))
    legs = [
        LegInput(
            fixture_id=101,
            market_code="hhad",
            selection_code="h",
            locked_odds=2.42,
            goal_line=-1.0,
        ),
        LegInput(
            fixture_id=104,
            market_code="had",
            selection_code="h",
            locked_odds=1.66,
        ),
    ]
    live_bet = _seed_bet(db_path, mode=BetMode.LIVE, stake=2488.0, legs=legs)
    paper_bet = _seed_bet(db_path, mode=BetMode.PAPER, stake=2488.0, legs=legs)
    abort_bet = _seed_bet(db_path, mode=BetMode.LIVE, stake=2488.0, legs=legs)

    # Seed bankroll deposit of ¥50,000.
    conn = db_mod.connect(db_path)
    try:
        bt_store.record_bankroll_event(conn, "deposit", 50_000.0, note="init")
        conn.commit()
    finally:
        conn.close()

    # 1. Live purchased receipt @3.92 (>= floor 3.71) debits bankroll once.
    r_live = client.post(
        f"/api/v1/bets/{live_bet}/execution-receipt",
        json={
            "outcome": "purchased",
            "terminal_odds": 3.92,
            "walk_away_floor": 3.71,
            "printed_stake": 2488,
            "printed_at": "2026-12-25T13:00:00+00:00",
        },
    )
    assert r_live.status_code == 201
    live_data = r_live.json()
    assert live_data["outcome"] == "purchased"
    assert live_data["decision_joint_odds"] == pytest.approx(4.0172, abs=1e-4)
    assert live_data["slippage_odds"] == pytest.approx(-0.0972, abs=1e-4)
    assert live_data["bankroll_delta"] == -2488.0
    assert live_data["slip_id"] is not None

    # Replay must 409 (append-only, no double bankroll debit).
    r_dup = client.post(
        f"/api/v1/bets/{live_bet}/execution-receipt",
        json={"outcome": "purchased", "terminal_odds": 3.92},
    )
    assert r_dup.status_code == 409

    # 2. Paper purchased receipt must NOT touch Bankroll.
    r_paper = client.post(
        f"/api/v1/bets/{paper_bet}/execution-receipt",
        json={
            "outcome": "purchased",
            "terminal_odds": 3.90,
            "walk_away_floor": 3.71,
        },
    )
    assert r_paper.status_code == 201
    assert r_paper.json()["bankroll_delta"] == 0.0

    # 3. Aborted below floor voids draft, clears pending queue, zero Bankroll impact.
    r_abort = client.post(
        f"/api/v1/bets/{abort_bet}/execution-receipt",
        json={
            "outcome": "aborted_below_floor",
            "terminal_odds": 3.65,
            "walk_away_floor": 3.71,
            "note": "终端机跌破红线 3.71，当场弃单",
        },
    )
    assert r_abort.status_code == 201
    assert r_abort.json()["outcome"] == "aborted_below_floor"
    assert r_abort.json()["bankroll_delta"] == 0.0
    assert r_abort.json()["slip_id"] is None

    # Verify Bankroll balance == 50000 - 2488 (ONLY live purchased debited).
    conn = db_mod.connect(db_path)
    try:
        assert bt_store.bankroll_balance(conn) == pytest.approx(47512.0, abs=1e-2)
        aborted_row = bt_store.get_bet(conn, abort_bet)
        assert aborted_row is not None
        assert aborted_row["status"] == "void"
        assert aborted_row["purchased"] == 0
        # Open pending bets should exclude aborted_bet (only paper_bet remains open).
        open_ids = [int(r["id"]) for r in bt_store.list_bets(conn, only_open=True)]
        assert abort_bet not in open_ids
        assert live_bet in open_ids
    finally:
        conn.close()

    # GET /api/v1/bets attaches execution_receipt; receipts endpoint lists 3.
    bets_resp = client.get("/api/v1/bets").json()
    by_id = {b["id"]: b for b in bets_resp}
    assert by_id[abort_bet]["execution_receipt"]["outcome"] == "aborted_below_floor"
    assert by_id[live_bet]["execution_receipt"]["slippage_odds"] == pytest.approx(
        -0.0972, abs=1e-4
    )
    receipts = client.get("/api/v1/bets/execution-receipts").json()
    assert len(receipts) == 3


def test_staking_cap_matches_base_ticket_rounding() -> None:
    from goalx_backend.betting.staking import tax_free_stake_cap

    # 1.998 * 2 = 3.996 -> ¥4.00 base payout; ¥5,004 would win ¥10,008 (dead zone!).
    assert tax_free_stake_cap(1.998) == 5000.0


def test_live_parlay_settlement_uses_receipt_terminal_odds(tmp_path: Path) -> None:
    from goalx_backend.betting import settle as bt_settle

    client, db_path = _make_app_client(tmp_path)
    _seed_fixtures(db_path, (201, 204))
    legs = [
        LegInput(
            fixture_id=201,
            market_code="hhad",
            selection_code="h",
            locked_odds=2.42,
            goal_line=-1.0,
        ),
        LegInput(
            fixture_id=204,
            market_code="had",
            selection_code="h",
            locked_odds=1.66,
        ),
    ]
    bet_id = _seed_bet(db_path, mode=BetMode.LIVE, stake=2488.0, legs=legs)
    conn = db_mod.connect(db_path)
    try:
        bt_store.record_bankroll_event(conn, "deposit", 50_000.0, note="init")
        # Both fixtures win (2-0).
        for fid in (201, 204):
            conn.execute(
                "INSERT INTO draw_results "
                "(fixture_id, home_goals, away_goals, void, source, created_at) "
                "VALUES (?, 2, 0, 0, 'manual', '2026-12-27T00:00:00Z')",
                (fid,),
            )
        conn.commit()
    finally:
        conn.close()

    r = client.post(
        f"/api/v1/bets/{bet_id}/execution-receipt",
        json={"outcome": "purchased", "terminal_odds": 3.92, "printed_stake": 2488},
    )
    assert r.status_code == 201

    conn = db_mod.connect(db_path)
    try:
        bet = bt_store.get_bet(conn, bet_id)
        assert bet is not None
        outcome = bt_settle.evaluate_bet(conn, bet)
        assert outcome.status == "won"
        # ¥2 * 3.92 = ¥7.84 * 1244 = ¥9,752.96 (NOT 4.0172 -> ¥9,989.32).
        assert outcome.payout == pytest.approx(9752.96, abs=0.01)
        assert any(n == "receipt_joint_odds:3.92" for n in outcome.notes)
    finally:
        conn.close()


def test_portfolio_kelly_includes_existing_prize_and_overflow_budget() -> None:
    resp = concurrent_portfolio_kelly(
        bankroll=100_000.0,
        max_single_fraction=0.05,
        kelly_fraction=0.5,
        tickets=[
            PortfolioTicketInput(
                ticket_id=f"g{i}",
                tax_group="2026-12-25",
                correlation_group=f"fx-{i}",
                leg_odds=[2.5],
                p_hat=0.45,
                sigma_p=0.01,
                existing_group_prize=6000.0 if i == 0 else 0.0,
            )
            for i in range(12)
        ],
    )
    # 12 independent binary tickets = 2^12 = 4096 exact state-tree states.
    assert resp.method == "exact_state_tree"
    assert resp.total_stake < resp.bankroll
    g0 = next(a for a in resp.allocations if a.ticket_id == "g0")
    assert g0.merged_group_gross_prize <= 10_000.0
    assert g0.dead_zone_blocked is False


def test_execution_receipt_missing_bet_returns_404(tmp_path: Path) -> None:
    client, _ = _make_app_client(tmp_path)
    assert (
        client.post(
            "/api/v1/bets/999999/execution-receipt",
            json={"outcome": "aborted_below_floor", "terminal_odds": 2.0},
        ).status_code
        == 404
    )
