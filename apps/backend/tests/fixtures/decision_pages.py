"""Shared synthetic price provider for lifecycle tests only."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from goalx_backend.betting import decision
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures, jc_menu


def receipt(_conn: sqlite3.Connection, at: datetime) -> supply.Official:
    """Whole synthetic menu at the test clock."""
    return supply.Official(oid=9, seen=at, ready=at, digest="b" * 64, listings={})


def face(
    conn: sqlite3.Connection, page: supply.Official, fid: int, at: datetime
) -> decision.OfficialFace:
    """Keep source prices from the test database for change detection."""
    ms = int(at.timestamp() * 1000)
    kickoff = (at + timedelta(days=1)).replace(hour=12)
    markets = {}
    plays = {}
    for code, grid in jc_menu.GRID_SELECTIONS.items():
        live = fixtures.latest_odds_by_selection_asof(
            conn, fid, code, "sporttery", at.isoformat()
        )
        prices = {k: v[0] for k, v in live.items()}
        defaults = {
            "had": {"h": 6.5, "d": 3.5, "a": 2.2},
            "ttg": {"2": 4.5},
            "hhad": {"h": 1.9},
        }
        prices = {**dict.fromkeys(grid, 2.0), **defaults.get(code, {}), **prices}
        plays[code] = supply.Play(
            change=at,
            closes=None,
            status="Selling",
            single=True,
            parlay=True,
            prices=prices,
            line="-1" if code == "hhad" else None,
        )
        markets[code] = jc_menu.MarketMenu(
            market_code=code,
            prices=prices,
            goal_line=-1 if code == "hhad" else None,
            sale_state="on_sale",
            single_eligible=True,
            parlay_eligible=True,
            last_seen_at=ms,
            published_at=ms,
            confirmations=1,
            confirmed_from=ms,
            content_hashes=(page.digest,),
            gone_seen_at=None,
            stopped_seen_at=None,
            locally_visible=True,
            pool_status="Selling",
        )
    menu = jc_menu.AnchorMenu(
        source="forward",
        anchor_ms=ms,
        match_id=str(fid),
        fixture_id=fid,
        kickoff_ms=int(kickoff.timestamp() * 1000),
        business_date=at.date().isoformat(),
        markets=markets,
        parlay_formulas={
            k: frozenset({"2x1", "3x1", "4x1"}) for k in (*markets, "mix")
        },
    )
    listing = supply.Listing(
        kickoff=kickoff,
        business_date=at.date().isoformat(),
        code=str(fid),
        on_sale=True,
        home=f"h{fid}",
        away=f"a{fid}",
        plays=plays,
    )
    detail = fixtures.fixture_detail(conn, fid)
    comp = str(detail["competition_name"] or "") if detail is not None else ""
    return decision.OfficialFace(page, listing, menu, "tier1", competition=comp)
