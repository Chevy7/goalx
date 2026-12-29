"""The published official and external pages shared by pricing and fixed anchors."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures, jc_menu, sale_clock
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _valid_play(market: jc_menu.MarketMenu, play: supply.Play, digest: str) -> bool:
    try:
        line = None if play.line is None else float(play.line)
    except ValueError:
        return False
    return (
        market.content_hashes == (digest,)
        and market.prices == play.prices
        and market.goal_line == line
        and play.change is not None
        and _ms(play.change) == market.published_at
        and market.pool_status == play.status
        and market.single_eligible == play.single
        and market.parlay_eligible == play.parlay
    )


@dataclass(frozen=True)
class OfficialFace:
    """A concrete listing version and the reconstructed, verified whole-page menu."""

    page: supply.Official
    listing: supply.Listing
    menu: jc_menu.AnchorMenu
    tier: CompetitionLiquidityTier

    def stop(self, market: str) -> datetime:
        """An explicitly earlier market deadline always wins."""
        base = datetime.fromtimestamp(
            sale_clock.sale_stop_ms(_ms(self.listing.kickoff)) / 1000, UTC
        )
        closes = self.listing.plays[market].closes
        return min(base, closes) if closes else base


def official_face(
    conn: sqlite3.Connection, page: supply.Official, fid: int, cut: datetime
) -> OfficialFace | None:
    """Reconcile event, code, sides, date and original kickoff."""
    menu = jc_menu.confirmed_menu(conn, page.oid, fid)
    if not menu or not (listing := page.listings.get(menu.match_id)):
        return None
    rows = [
        r
        for r in fixtures.jingcai_codes_for_fixture(conn, fid)
        if r["source_match_id"] in page.listings
    ]
    detail = fixtures.fixture_detail(conn, fid)
    if (
        not detail
        or len(rows) != 1
        or rows[0]["source_match_id"] != menu.match_id
        or listing.code != rows[0]["code"]
        or listing.business_date != rows[0]["business_date"]
        or listing.business_date != menu.business_date
        or not listing.code
        or menu.kickoff_ms != _ms(listing.kickoff)
        or menu.anchor_ms != _ms(page.seen)
        or (listing.home, listing.away) != (detail["home_team"], detail["away_team"])
    ):
        return None
    statuses = fixtures.sale_statuses_asof(conn, [fid], cut.isoformat())
    markets: dict[str, jc_menu.MarketMenu] = {}
    for code, market in menu.markets.items():
        play = listing.plays.get(code)
        if not play or not _valid_play(market, play, page.digest):
            continue
        state = market.sale_state if listing.on_sale else "unknown"
        for status in (statuses.get((fid, code)), statuses.get((fid, None))):
            if status is not None and status["sale_state"] != "on_sale":
                state = str(status["sale_state"])
                if state == "stopped":
                    break
        markets[code] = replace(market, sale_state=state)
    return OfficialFace(
        page,
        listing,
        replace(menu, anchor_ms=_ms(cut), markets=markets),
        classify_competition_liquidity_tier(
            detail["competition_name"], detail["competition_tier"]
        ),
    )


@dataclass(frozen=True)
class DecisionWindow:
    """Independent source availability at exactly one cut."""

    pages: dict[int, dict[supply.Market, supply.Page]]
    faces: dict[int, OfficialFace]


def read_window(
    conn: sqlite3.Connection, fids: set[int], cut: datetime
) -> DecisionWindow | None:
    """Only pre-instrumentation history may use the older benchmark readers."""
    if not supply.instrumented(conn, cut):
        return None
    pages = supply.latest(conn, dict.fromkeys(fids, cut))
    official = supply.menu_receipt(conn, cut)
    faces = {}
    if official and official.listings:
        index = fixtures.jingcai_fixture_ids_by_match_id(conn)
        for mid in official.listings:
            fid = index.get(mid)
            if (
                fid in fids
                and fid is not None
                and (face := official_face(conn, official, fid, cut))
            ):
                faces[fid] = face
    return DecisionWindow(pages, faces)


def forward_grade_a_window_facts(
    conn: sqlite3.Connection, *, since_utc: str | None = None
) -> dict[str, object]:
    """Read forward ``sporttery-published`` cuts and ``DecisionWindow`` snapshots."""
    cuts, srct_decision_count = supply.forward_decision_cuts(conn, since_utc=since_utc)
    windows: list[tuple[datetime, DecisionWindow]] = []
    index = fixtures.jingcai_fixture_ids_by_match_id(conn)
    for cut in cuts:
        official = supply.menu_receipt(conn, cut)
        if official is None or not official.listings:
            continue
        fids = {fid for mid in official.listings if (fid := index.get(mid)) is not None}
        window = read_window(conn, fids, cut)
        if window is not None:
            windows.append((cut, window))
    return {
        "official_cuts": len(cuts),
        "srct_decision_observations": srct_decision_count,
        "windows": windows,
    }
