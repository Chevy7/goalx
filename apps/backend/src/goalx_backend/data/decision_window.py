"""The published official and external pages shared by pricing and fixed anchors."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures, jc_menu, sale_clock
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.db import table_exists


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
    competition: str = ""

    def stop(self, market: str) -> datetime:
        """An explicitly earlier market deadline always wins."""
        base = datetime.fromtimestamp(
            sale_clock.sale_stop_ms(_ms(self.listing.kickoff)) / 1000, UTC
        )
        play = self.listing.plays.get(market)
        closes = play.closes if play is not None else None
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
        competition=str(detail["competition_name"] or ""),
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


HIGHLIGHTED_APAC_COMPETITIONS: frozenset[str] = frozenset(
    {
        "日职",
        "日职联",
        "韩职",
        "韩K联",
        "澳超",
        "澳洲甲",
        "亚冠",
        "亚冠精英",
        "亚冠杯",
    }
)


@dataclass(frozen=True)
class SaleStopWindowInfo:
    """Classification of a fixture relative to the 22:00 CST overnight cutoff."""

    window_bucket: str
    effective_salestop_utc: datetime
    is_daytime_apac: bool
    is_highlighted_apac: bool


def classify_salestop_window(
    kickoff_utc: datetime, competition: str = ""
) -> SaleStopWindowInfo:
    """
    Split Daytime APAC / Pre-22:00 intraday SaleStop vs overnight 22:00-truncated EU.

    Daytime APAC iff ``effective_salestop == kickoff - 1h`` AND Beijing wall-clock
    time of ``effective_salestop`` is strictly before ``22:00 CST``.
    """
    ko_utc = (
        kickoff_utc.replace(tzinfo=sale_clock.BEIJING)
        if kickoff_utc.tzinfo is None
        else kickoff_utc
    ).astimezone(UTC)
    ko_ms = int(ko_utc.timestamp() * 1000)
    stop_ms = sale_clock.sale_stop_ms(ko_ms)
    stop_utc = datetime.fromtimestamp(stop_ms / 1000, UTC)
    stop_cst = stop_utc.astimezone(sale_clock.BEIJING)
    is_intraday = (
        stop_ms == ko_ms - sale_clock.INPLAY_LEAD_MS
        and stop_cst.time() < sale_clock.SALE_DAY_CLOSE
    )
    comp_clean = competition.strip()
    is_apac_comp = comp_clean in HIGHLIGHTED_APAC_COMPETITIONS
    return SaleStopWindowInfo(
        window_bucket="daytime_apac" if is_intraday else "overnight_european",
        effective_salestop_utc=stop_utc,
        is_daytime_apac=is_intraday,
        is_highlighted_apac=is_apac_comp,
    )


def _pct_1(numerator: int, denominator: int) -> float:
    return round((numerator / denominator) * 100.0, 1) if denominator > 0 else 0.0


def _bucket_supply_summary(
    records: list[dict[str, object]],
) -> dict[str, object]:
    n = len(records)
    raw_11 = sum(1 for r in records if r["raw_11v11_starters"])
    mapped_22 = sum(1 for r in records if r["mapped_22_22_confirmed"])
    impact_nn = sum(1 for r in records if r["player_impact_non_null"])
    hhad_sharp = sum(1 for r in records if r["hhad_int_line_and_sharp_ah"])
    return {
        "fixtures_n": n,
        "raw_11v11_starters_n": raw_11,
        "raw_11v11_starters_pct": _pct_1(raw_11, n),
        "mapped_22_22_lineup_confirmed_n": mapped_22,
        "mapped_22_22_lineup_confirmed_pct": _pct_1(mapped_22, n),
        "srct_player_impact_non_null_n": impact_nn,
        "srct_player_impact_non_null_pct": _pct_1(impact_nn, n),
        "hhad_integer_line_and_sharp_ah_joint_n": hhad_sharp,
        "hhad_integer_line_and_sharp_ah_joint_pct": _pct_1(hhad_sharp, n),
    }


def _player_impact_sids(
    catalog_conn: sqlite3.Connection | None, sids: set[str]
) -> set[str]:
    if (
        catalog_conn is None
        or not sids
        or not table_exists(catalog_conn, "srct_player_impact")
    ):
        return set()
    placeholders = ",".join("?" for _ in sids)
    rows = catalog_conn.execute(
        f"""
        SELECT DISTINCT sid FROM srct_player_impact
        WHERE sid IN ({placeholders}) AND impact_score IS NOT NULL
        """,  # noqa: S608 - literal table name, parameterized values
        tuple(sorted(sids)),
    ).fetchall()
    return {str(r[0]) for r in rows}


def pre_salestop_joint_supply_split(
    records: list[dict[str, object]],
) -> dict[str, object]:
    """
    Aggregate pre-SaleStop joint supply split across Daytime APAC vs Overnight EU.

    Each input record carries: ``kickoff_utc`` (datetime or ISO str), ``competition``,
    ``raw_11v11_starters``, ``mapped_22_22_confirmed``, ``player_impact_non_null``,
    ``hhad_int_line_and_sharp_ah``.
    """
    apac: list[dict[str, object]] = []
    overnight_eu: list[dict[str, object]] = []
    highlighted: dict[str, list[dict[str, object]]] = {}
    for rec in records:
        ko_raw = rec["kickoff_utc"]
        ko = (
            ko_raw
            if isinstance(ko_raw, datetime)
            else datetime.fromisoformat(str(ko_raw))
        )
        comp = str(rec.get("competition") or "")
        info = classify_salestop_window(ko, comp)
        if info.is_daytime_apac:
            apac.append(rec)
        else:
            overnight_eu.append(rec)
        if info.is_highlighted_apac:
            highlighted.setdefault(comp, []).append(rec)
    return {
        "daytime_apac": _bucket_supply_summary(apac),
        "overnight_european": _bucket_supply_summary(overnight_eu),
        "highlighted_apac_competitions": {
            comp: _bucket_supply_summary(items)
            for comp, items in sorted(highlighted.items())
        },
    }


def collect_pre_salestop_supply_split(
    conn: sqlite3.Connection,
    *,
    catalog_conn: sqlite3.Connection | None = None,
    since_utc: str | None = None,
) -> dict[str, object]:
    """
    Read pre-SaleStop T-60m lineup + Ticket-07 player impact + HHAD/sharp-AH split.

    All SQL stays inside ``goalx_backend.data`` (ADR-0008).
    """
    if not table_exists(conn, "quote_observations"):
        return pre_salestop_joint_supply_split([])
    facts = forward_grade_a_window_facts(conn, since_utc=since_utc)
    windows = facts["windows"]
    if not isinstance(windows, list) or not windows:
        return pre_salestop_joint_supply_split([])
    best_by_fid: dict[int, dict[str, object]] = {}
    sid_by_fid: dict[int, str] = {}
    for cut, window in windows:
        for fid, face in window.faces.items():
            ko = face.listing.kickoff
            stop = face.stop("hhad" if face.menu.market("hhad") is not None else "had")
            detail = fixtures.fixture_detail(conn, fid)
            comp = str(detail["competition_name"]) if detail else ""
            hhad_market = face.menu.market("hhad")
            hhad_int = (
                hhad_market is not None
                and hhad_market.goal_line is not None
                and float(hhad_market.goal_line).is_integer()
            )
            ah_page = window.pages.get(fid, {}).get("ah")
            has_sharp_ah = ah_page is not None and any(
                p.bookmaker == "srct:ah:47" for p in ah_page.prices
            )
            if ah_page is not None and ah_page.target.sid:
                sid_by_fid[fid] = ah_page.target.sid
            pre_stop_t60 = cut <= stop and (ko - cut) >= timedelta(minutes=55)
            rec = best_by_fid.setdefault(
                fid,
                {
                    "kickoff_utc": ko,
                    "competition": comp,
                    "raw_11v11_starters": False,
                    "mapped_22_22_confirmed": False,
                    "player_impact_non_null": False,
                    "hhad_int_line_and_sharp_ah": False,
                },
            )
            if pre_stop_t60 and hhad_int and has_sharp_ah:
                rec["hhad_int_line_and_sharp_ah"] = True
    impact_sids = _player_impact_sids(catalog_conn, set(sid_by_fid.values()))
    for fid, sid in sid_by_fid.items():
        if sid in impact_sids and fid in best_by_fid:
            best_by_fid[fid]["player_impact_non_null"] = True
    return pre_salestop_joint_supply_split(list(best_by_fid.values()))
