"""MD-02 / Ex-1: Same tax-group live open exposure & mutual-exclusion tests."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.betting import store as bt_store
from goalx_backend.betting.tax_cliff import (
    OpenLiveTaxBet,
    TaxLegRef,
    are_outcomes_compatible,
    compute_conditional_tax_group_prize,
    evaluate_tax_cliff,
)
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app
from goalx_backend.models import BetMode, LegInput, MarketKind, MatchCodeInput, Tier


def test_ex1_tax_group_dead_zone_and_boundaries() -> None:
    """Ex-1: main dead-zone block, same-fixture mutex, same-direction add, cross-day."""
    open_bets = [
        OpenLiveTaxBet(
            bet_id=1,
            tax_group="2026-12-27",
            stake=4000.0,
            gross_prize=8000.0,
            legs=(TaxLegRef(fixture_id=8, market_code="had", selection_code="h"),),
        )
    ]
    # Main case: 008 主胜 (8000) + 015 客胜 (1200 @ 2.20 = 2640) => 10640 dead zone
    existing_main = compute_conditional_tax_group_prize(
        open_bets,
        target_tax_group="2026-12-27",
        draft_legs=[TaxLegRef(fixture_id=15, market_code="had", selection_code="a")],
    )
    assert existing_main == 8000.0
    ev = evaluate_tax_cliff(
        [2.20], 1200.0, same_group_existing_prize=existing_main, conservative_prob=0.47
    )
    assert ev.combined_gross_prize == 10640.0
    assert ev.zone == "dead_zone"
    assert ev.blocked_by_default is True
    assert ev.estimated_tax == 2128.0
    assert ev.tax_free_stake_cap == 908.0
    assert ev.warning_message is not None
    assert "同计税组在途已占 ¥8,000" in ev.warning_message

    # Boundary 1: same fixture mutually exclusive (open H vs draft A => 0 existing)
    open_same_fx_h = [
        OpenLiveTaxBet(
            bet_id=2,
            tax_group="2026-12-27",
            stake=4000.0,
            gross_prize=8000.0,
            legs=(TaxLegRef(fixture_id=15, market_code="had", selection_code="h"),),
        )
    ]
    existing_mutex = compute_conditional_tax_group_prize(
        open_same_fx_h,
        target_tax_group="2026-12-27",
        draft_legs=[TaxLegRef(fixture_id=15, market_code="had", selection_code="a")],
    )
    assert existing_mutex == 0.0
    ev_mutex = evaluate_tax_cliff(
        [2.20], 1200.0, same_group_existing_prize=existing_mutex
    )
    assert ev_mutex.zone == "tax_free"
    assert ev_mutex.blocked_by_default is False

    # Same fixture same direction (open A vs draft A => compatible, adds up!)
    existing_same = compute_conditional_tax_group_prize(
        open_same_fx_h,
        target_tax_group="2026-12-27",
        draft_legs=[TaxLegRef(fixture_id=15, market_code="had", selection_code="h")],
    )
    assert existing_same == 8000.0

    # Cross-market 90m mutual exclusion: HAD H vs CRS 0:1 incompatible, vs 2:1 ok
    assert not are_outcomes_compatible(
        TaxLegRef(fixture_id=15, market_code="had", selection_code="h"),
        TaxLegRef(fixture_id=15, market_code="crs", selection_code="0:1"),
    )
    assert are_outcomes_compatible(
        TaxLegRef(fixture_id=15, market_code="had", selection_code="h"),
        TaxLegRef(fixture_id=15, market_code="crs", selection_code="2:1"),
    )
    # Boundary 2: cross-day parlay belongs to 2026-12-28 => 0 exposure from 2026-12-27
    existing_next_day = compute_conditional_tax_group_prize(
        open_bets,
        target_tax_group="2026-12-28",
        draft_legs=[
            TaxLegRef(fixture_id=15, market_code="had", selection_code="a"),
            TaxLegRef(fixture_id=30, market_code="had", selection_code="h"),
        ],
    )
    assert existing_next_day == 0.0


def test_tax_group_exposure_endpoint_isolates_paper_and_aggregates_live(
    tmp_path: Path,
) -> None:
    """API /bets/tax-group-exposure aggregates live bets, excludes paper/void."""
    db_path = tmp_path / "workstation.sqlite"
    db = connect(db_path)
    migrate(db)
    try:
        comp = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
        t1 = fx_store.upsert_team(db, "队A")
        t2 = fx_store.upsert_team(db, "队B")
        t3 = fx_store.upsert_team(db, "队C")
        t4 = fx_store.upsert_team(db, "队D")
        f1 = fx_store.upsert_fixture(db, comp, "2026-12-27T12:00:00+00:00", t1, t2)
        f2 = fx_store.upsert_fixture(db, comp, "2026-12-28T12:00:00+00:00", t3, t4)
        fx_store.upsert_match_code(
            db,
            MatchCodeInput(
                fixture_id=f1,
                kind="jingcai",
                business_date="2026-12-27",
                code="周六008",
            ),
        )
        fx_store.upsert_match_code(
            db,
            MatchCodeInput(
                fixture_id=f2,
                kind="jingcai",
                business_date="2026-12-28",
                code="周日003",
            ),
        )

        # Open live single in 2026-12-27: ¥4000 @ 2.00 => ¥8000
        b_live = bt_store.create_bet(db, BetMode.LIVE, MarketKind.FIXED, 4000.0)
        bt_store.add_leg(
            db,
            b_live,
            LegInput(
                fixture_id=f1, market_code="had", selection_code="h", locked_odds=2.00
            ),
        )
        # Cross-day live 2-leg parlay: 2026-12-27 x 2026-12-28 => belongs to 2026-12-28!
        b_parlay = bt_store.create_bet(db, BetMode.LIVE, MarketKind.FIXED, 100.0)
        bt_store.add_leg(
            db,
            b_parlay,
            LegInput(
                fixture_id=f1, market_code="had", selection_code="h", locked_odds=2.00
            ),
        )
        bt_store.add_leg(
            db,
            b_parlay,
            LegInput(
                fixture_id=f2, market_code="had", selection_code="a", locked_odds=2.50
            ),
        )
        # Paper bet in 2026-12-27 must be excluded
        b_paper = bt_store.create_bet(db, BetMode.PAPER, MarketKind.FIXED, 4000.0)
        bt_store.add_leg(
            db,
            b_paper,
            LegInput(
                fixture_id=f1, market_code="had", selection_code="h", locked_odds=2.00
            ),
        )
        db.commit()
    finally:
        db.close()

    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "research.sqlite",
        corpus_root=tmp_path / "corpus",
    )
    with TestClient(create_app(settings=settings)) as client:
        resp = client.get("/api/v1/bets/tax-group-exposure")
    assert resp.status_code == 200
    body = resp.json()
    assert body["open_tax_group_exposure"] == {
        "2026-12-27": 8000.0,
        "2026-12-28": 500.0,
    }
    g_27 = next(g for g in body["groups"] if g["tax_group"] == "2026-12-27")
    assert g_27["open_bets_n"] == 1
    assert g_27["remaining_tax_free_headroom"] == 2000.0
    assert len(body["open_bets"]) == 2
