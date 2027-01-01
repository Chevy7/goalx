"""Ticket 07 (G1 = Option A): 3-market AH/OU sentinel and outage grayscale."""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import observations, propline_proof
from goalx_backend.data.fixtures import Tier
from goalx_backend.data.ingest import propline


def _sample_ah_ou_event(
    *,
    event_id: str = "500101",
    sport_key: str = "soccer_epl",
    home_team: str = "Arsenal",
    away_team: str = "Chelsea",
    commence_time: str = "2026-11-08T15:00:00Z",
    last_update: str = "2026-11-08T14:00:00Z",
    home_point: float = -0.75,
    away_point: float = 0.75,
    home_price: int = -105,
    away_price: int = -115,
    total_point: float = 2.75,
    over_price: int = 102,
    under_price: int = -122,
    book_version: str | None = "bv-1",
    market_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    extra = market_extra or {}
    spread_outcomes: list[dict[str, Any]] = [
        {"name": home_team, "price": home_price, "point": home_point},
        {"name": away_team, "price": away_price, "point": away_point},
    ]
    total_outcomes: list[dict[str, Any]] = [
        {"name": "Over", "price": over_price, "point": total_point},
        {"name": "Under", "price": under_price, "point": total_point},
    ]
    if book_version is not None:
        for o in (*spread_outcomes, *total_outcomes):
            o["book_version"] = book_version
    return {
        "id": event_id,
        "sport_key": sport_key,
        "commence_time": commence_time,
        "home_team": home_team,
        "away_team": away_team,
        "last_update": last_update,
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": home_team, "price": -135},
                            {"name": "Draw", "price": 290},
                            {"name": away_team, "price": 360},
                        ],
                    },
                    {"key": "spreads", "outcomes": spread_outcomes, **extra},
                    {"key": "totals", "outcomes": total_outcomes, **extra},
                ],
            }
        ],
    }


def _seed_verified_epl_fixture(
    db: sqlite3.Connection,
    raw_root: Path,
    *,
    event: dict[str, Any],
    observed_at: str,
    verify: bool = True,
) -> tuple[int, int]:
    comp_id = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    db.execute(
        "UPDATE competitions SET odds_api_sport_key='soccer_epl' WHERE id=?",
        (comp_id,),
    )
    home_id = fx_store.upsert_team(db, event["home_team"])
    away_id = fx_store.upsert_team(db, event["away_team"])
    fid = fx_store.upsert_fixture(db, comp_id, event["commence_time"], home_id, away_id)
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
        " VALUES (?, 'jingcai', ?, ?)",
        (fid, event["commence_time"][:10], f"周日{fid:03d}"),
    )
    for tid, name in ((home_id, event["home_team"]), (away_id, event["away_team"])):
        db.execute(
            "INSERT OR IGNORE INTO team_aliases (team_id, source, alias)"
            " VALUES (?, 'manual', ?)",
            (tid, name),
        )
    sha, ref = observations.save_raw(raw_root, "propline", json.dumps([event]).encode())
    cur = db.execute(
        """
        INSERT INTO quote_observations (
            source, purpose, observed_at, parse_version, endpoint,
            raw_sha256, raw_ref, created_at
        ) VALUES ('propline', 'live', ?, 'propline_h2h_v2',
                  '/sports/soccer_epl/odds', ?, ?, ?)
        """,
        (observed_at, sha, ref, observed_at),
    )
    db.commit()
    assert cur.lastrowid is not None
    oid = int(cur.lastrowid)
    if verify:
        signed = propline.verify_event_pair(db, fid, event["id"], raw_root=raw_root)
        propline.bind_verified(
            db,
            fid,
            event["id"],
            "soccer_epl",
            signed,
            raw_root=raw_root,
            reviewer="t07",
            reference="test",
            now=observed_at,
        )
    return fid, oid


def test_spreads_and_totals_parse_and_sign_alignment() -> None:
    event = _sample_ah_ou_event(
        home_point=-0.75,
        away_point=0.75,
        home_price=-105,
        away_price=-115,
        total_point=2.75,
        over_price=102,
        under_price=-122,
    )
    parsed = propline_proof.line_quotes(event)
    assert "pinnacle" in parsed
    ah = parsed["pinnacle"]["ah"]
    assert ah.market == "ah"
    assert ah.line == pytest.approx(-0.75)
    assert ah.side_a_odds == pytest.approx(propline.american_to_decimal(-105))
    assert ah.side_b_odds == pytest.approx(propline.american_to_decimal(-115))

    ou = parsed["pinnacle"]["ou"]
    assert ou.market == "ou"
    assert ou.line == pytest.approx(2.75)
    assert ou.side_a_odds == pytest.approx(propline.american_to_decimal(102))
    assert ou.side_b_odds == pytest.approx(propline.american_to_decimal(-122))


@pytest.mark.parametrize(
    "case",
    [
        "asymmetric_spread_points",
        "non_positive_total_point",
        "mismatched_total_points",
        "suspended_market",
        "missing_book_version",
        "mismatched_book_version",
        "duplicate_side",
        "suspended_outcome",
    ],
)
def test_spreads_and_totals_reject_invalid_payloads(case: str) -> None:
    event = _sample_ah_ou_event()
    spreads = event["bookmakers"][0]["markets"][1]
    totals = event["bookmakers"][0]["markets"][2]
    if case == "asymmetric_spread_points":
        spreads["outcomes"][1]["point"] = 0.5
        totals["outcomes"][0]["point"] = -2.5
    elif case == "non_positive_total_point":
        spreads["outcomes"][1]["point"] = 1.0
        totals["outcomes"][0]["point"] = 0.0
        totals["outcomes"][1]["point"] = 0.0
    elif case == "mismatched_total_points":
        spreads["outcomes"][0]["point"] = -1.0
        totals["outcomes"][1]["point"] = 2.5
    elif case == "suspended_market":
        spreads["suspended"] = True
        totals["suspended_at"] = "2026-11-08T13:55:00Z"
    elif case == "missing_book_version":
        del spreads["outcomes"][0]["book_version"]
        del spreads["outcomes"][1]["book_version"]
        del totals["outcomes"][0]["book_version"]
        del totals["outcomes"][1]["book_version"]
    elif case == "mismatched_book_version":
        spreads["outcomes"][1]["book_version"] = "bv-2"
        totals["outcomes"][1]["book_version"] = "bv-2"
    elif case == "duplicate_side":
        spreads["outcomes"][1]["name"] = "Arsenal"
        totals["outcomes"][1]["name"] = "Over"
    elif case == "suspended_outcome":
        spreads["outcomes"][0]["active"] = False
        totals["outcomes"][0]["active"] = False
    parsed = propline_proof.line_quotes(event)
    assert "pinnacle" not in parsed or not parsed["pinnacle"]


def test_single_request_fetches_all_three_markets_and_stops_at_remaining_20(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    assert propline.ALLOWED_MARKETS == ("h2h", "spreads", "totals")
    event = _sample_ah_ou_event()
    _seed_verified_epl_fixture(
        db, tmp_path, event=event, observed_at="2026-11-08T14:05:00+00:00"
    )
    db.execute(
        "INSERT INTO competitions (name, tier, odds_api_sport_key, created_at)"
        " VALUES ('西甲', 'tier1', 'soccer_spain_la_liga', '2026-11-08T00:00:00+00:00')"
    )
    db.commit()

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        # Exactly 20 remaining triggers immediate stop guard (<= 20).
        return httpx.Response(200, json=[event], headers={"X-Daily-Remaining": "20"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = propline.fetch_and_store_odds(
        db,
        Settings(propline_api_key="k", propline_daily_request_budget=900),
        client,
        raw_root=tmp_path,
        now=datetime(2026, 11, 8, 14, 10, tzinfo=UTC),
        sport_keys=["soccer_epl", "soccer_spain_la_liga"],
    )
    assert len(seen_urls) == 1
    assert "h2h" in seen_urls[0]
    assert "spreads" in seen_urls[0]
    assert "totals" in seen_urls[0]
    assert stats.requests_used == 1
    assert stats.daily_remaining == 20

    # Verify AH and OU snapshots stored alongside HAD.
    markets = {
        r["market_code"]: r["cnt"]
        for r in db.execute(
            "SELECT market_code, COUNT(*) AS cnt FROM odds_snapshots"
            " WHERE source='propline:pinnacle' GROUP BY market_code"
        )
    }
    assert markets == {"had": 3, "ah": 2, "ou": 2}


def test_budget_guard_stops_strictly_at_900(db: sqlite3.Connection) -> None:
    settings = Settings(propline_api_key="k", propline_daily_request_budget=900)
    today = datetime.now(UTC).isoformat()
    db.execute(
        "INSERT INTO cost_ledger (category, units, occurred_at, note)"
        " VALUES ('propline_request', 900, ?, 'bulk')",
        (today,),
    )
    db.commit()
    with pytest.raises(propline.ProplineBudgetExceeded):
        propline.check_request_budget(db, settings)


def test_unverified_and_excluded_events_blocked_from_closing_line(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    event = _sample_ah_ou_event()
    obs_at = "2026-11-08T14:05:00+00:00"
    fid, oid = _seed_verified_epl_fixture(
        db, tmp_path, event=event, observed_at=obs_at, verify=False
    )
    events = propline.parse_events(
        "soccer_epl", [event], observed_at=obs_at, observation_id=oid
    )
    propline.store_events(db, events, raw_root=tmp_path)
    assert (
        propline_proof.closing_line(db, fid, event["commence_time"], "ah", tmp_path)
        is None
    )
    assert (
        db.execute(
            "SELECT COUNT(*) FROM odds_snapshots WHERE fixture_id=?", (fid,)
        ).fetchone()[0]
        == 0
    )

    # Now verify, store, and then exclude via identity_exclusions -> must return None.
    ev2 = deepcopy(event)
    ev2["id"] = "500102"
    ev2["commence_time"] = (
        datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
        + timedelta(days=1)
    ).isoformat()
    ev2["last_update"] = (
        datetime.fromisoformat(event["last_update"].replace("Z", "+00:00"))
        + timedelta(days=1)
    ).isoformat()
    obs2 = (datetime.fromisoformat(obs_at) + timedelta(days=1)).isoformat()
    fid2, oid2 = _seed_verified_epl_fixture(
        db, tmp_path, event=ev2, observed_at=obs2, verify=True
    )
    propline.store_events(
        db,
        propline.parse_events(
            "soccer_epl", [ev2], observed_at=obs2, observation_id=oid2
        ),
        raw_root=tmp_path,
    )
    ah_line = propline_proof.closing_line(
        db, fid2, ev2["commence_time"], "ah", tmp_path
    )
    assert ah_line is not None
    assert ah_line.line == pytest.approx(-0.75)
    ou_line = propline_proof.closing_line(
        db, fid2, ev2["commence_time"], "ou", tmp_path
    )
    assert ou_line is not None
    assert ou_line.line == pytest.approx(2.75)

    # Exclude propline binding -> closing_line must immediately return None.
    db.execute(
        """
        INSERT INTO identity_exclusions (
            kind, fixture_id, event_id, reason, evidence_ref, created_at
        ) VALUES ('propline_binding', ?, ?, 'wrong_event', 't07', ?)
        """,
        (fid2, ev2["id"], obs2),
    )
    db.commit()
    assert (
        propline_proof.closing_line(db, fid2, ev2["commence_time"], "ah", tmp_path)
        is None
    )
    assert (
        propline_proof.closing_line(db, fid2, ev2["commence_time"], "ou", tmp_path)
        is None
    )


def test_quote_evidence_srct_pinnacle_line_closing_negates_ah_and_respects_kickoff(
    tmp_path: Path,
) -> None:
    import duckdb

    from goalx_backend.data import quote_evidence

    kickoff = datetime(2026, 11, 8, 15, 0, tzinfo=UTC)
    pre = kickoff - timedelta(minutes=30)
    post = kickoff + timedelta(minutes=5)
    dcon = duckdb.connect(str(tmp_path / "srct_lines.duckdb"))
    try:
        dcon.execute(
            """
            CREATE TABLE odds_change_event (
                sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
                published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,
                kickoff TIMESTAMPTZ, source_order INT,
                odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,
                line DOUBLE, home_water DOUBLE, away_water DOUBLE
            );
            """
        )
        # Source T +0.75 (home gives 0.75) -> GoalX/PropLine -0.75.
        # Post-kickoff row (+1.25) MUST be ignored!
        dcon.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('s1', 'srct:ah:47', 'ah', ?, ?, ?, 1, NULL, NULL, NULL, 0.75, 0.95, 0.87),
            ('s1', 'srct:ah:47', 'ah', ?, ?, ?, 2, NULL, NULL, NULL, 1.25, 0.90, 0.90),
            ('s1', 'srct:ou:47', 'ou', ?, ?, ?, 1, NULL, NULL, NULL, 2.75, 1.02, 0.82),
            ('s1', 'srct:ou:47', 'ou', ?, ?, ?, 2, NULL, NULL, NULL, 3.25, 0.90, 0.90)
            """,
            [
                pre,
                pre,
                kickoff,
                post,
                post,
                kickoff,
                pre,
                pre,
                kickoff,
                post,
                post,
                kickoff,
            ],
        )
        ah = quote_evidence.srct_pinnacle_line_closing(
            dcon, "Arsenal", "Chelsea", kickoff.isoformat(), market="ah", sid="s1"
        )
        assert ah is not None
        assert ah.market == "ah"
        assert ah.line == pytest.approx(-0.75)
        assert ah.side_a_odds == pytest.approx(1.95)
        assert ah.side_b_odds == pytest.approx(1.87)

        ou = quote_evidence.srct_pinnacle_line_closing(
            dcon, "Arsenal", "Chelsea", kickoff.isoformat(), market="ou", sid="s1"
        )
        assert ou is not None
        assert ou.market == "ou"
        assert ou.line == pytest.approx(2.75)
        assert ou.side_a_odds == pytest.approx(2.02)
        assert ou.side_b_odds == pytest.approx(1.82)

        # Missing sid without allow_fallback must return None.
        assert (
            quote_evidence.srct_pinnacle_line_closing(
                dcon, "Arsenal", "Chelsea", kickoff.isoformat(), market="ah", sid=None
            )
            is None
        )
    finally:
        dcon.close()


def _seed_verified_line_week(
    db: sqlite3.Connection,
    raw_root: Path,
    *,
    n: int,
    iso_week: tuple[int, int] = (2026, 45),
) -> list[int]:
    from datetime import date

    monday = date.fromisocalendar(*iso_week, 1)
    fids: list[int] = []
    for i in range(n):
        day = monday + timedelta(days=i % 6)
        kickoff = datetime(day.year, day.month, day.day, 15, 0, tzinfo=UTC)
        obs_at = (kickoff - timedelta(minutes=30)).isoformat()
        ev = _sample_ah_ou_event(
            event_id=str(600000 + i),
            home_team=f"Home{i}",
            away_team=f"Away{i}",
            commence_time=kickoff.isoformat(),
            last_update=(kickoff - timedelta(minutes=45)).isoformat(),
            home_point=-0.75,
            away_point=0.75,
            # ~51.5% home implied vs ~48.5% away implied after power de-vig
            home_price=-112,
            away_price=100,
            total_point=2.75,
            # ~49.1% over implied vs ~50.9% under implied after power de-vig
            over_price=-102,
            under_price=-110,
        )
        fid, oid = _seed_verified_epl_fixture(
            db, raw_root, event=ev, observed_at=obs_at, verify=True
        )
        propline.store_events(
            db,
            propline.parse_events(
                "soccer_epl", [ev], observed_at=obs_at, observation_id=oid
            ),
            raw_root=raw_root,
        )
        fids.append(fid)
    return fids


def test_weekly_sentinel_ah_ou_ok_and_sign_flip_alert(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    from goalx_backend.evaluation import anchor_sentinel
    from goalx_backend.morning_check import check_anchor_sentinel

    fids = _seed_verified_line_week(db, tmp_path, n=12, iso_week=(2026, 45))
    now = datetime(2026, 11, 9, 1, 0, tzinfo=UTC)

    # Matching lines: AH -0.75 (~51.2% vs ~51.5%) and OU 2.75 (~49.5% vs ~49.1%).
    def ok_line_reader(
        row: sqlite3.Row, market: propline_proof.LineMarket
    ) -> propline_proof.LineQuote:
        if market == "ah":
            return propline_proof.LineQuote("ah", -0.75, 1.90, 1.99)
        return propline_proof.LineQuote("ou", 2.75, 1.97, 1.93)

    anchor_sentinel.compute_week(
        db,
        2026,
        45,
        srct_reader=lambda _r: (1.74, 3.90, 4.60),
        srct_line_reader=ok_line_reader,
        raw_root=tmp_path,
        now=now,
    )
    face = anchor_sentinel.latest_week_face(db)
    for axis in (
        anchor_sentinel.AXIS_COVERAGE_SECOND_AH,
        anchor_sentinel.AXIS_COVERAGE_SECOND_OU,
        anchor_sentinel.AXIS_DEV_PROB_AH,
        anchor_sentinel.AXIS_DEV_PROB_OU,
    ):
        assert axis in face
        assert face[axis]["status"] == "ok", (axis, face[axis])
    assert face[anchor_sentinel.AXIS_DEV_PROB_AH]["metrics"]["mean"] < 0.005
    assert face[anchor_sentinel.AXIS_DEV_PROB_OU]["metrics"]["mean"] < 0.005
    green = check_anchor_sentinel(db, now=now)
    assert green.status == "ok"

    # Inject sign-flipped AH line (+0.75 instead of -0.75) on one fixture -> RED alert!
    flipped_fid = fids[0]

    def flipped_line_reader(
        row: sqlite3.Row, market: propline_proof.LineMarket
    ) -> propline_proof.LineQuote:
        if market == "ah" and int(row["id"]) == flipped_fid:
            return propline_proof.LineQuote("ah", 0.75, 1.90, 1.99)
        return ok_line_reader(row, market)

    anchor_sentinel.compute_week(
        db,
        2026,
        45,
        srct_reader=lambda _r: (1.74, 3.90, 4.60),
        srct_line_reader=flipped_line_reader,
        raw_root=tmp_path,
        now=now + timedelta(minutes=1),
    )
    face_red = anchor_sentinel.latest_week_face(db)
    assert face_red[anchor_sentinel.AXIS_DEV_PROB_AH]["status"] == "alert"
    assert (
        face_red[anchor_sentinel.AXIS_DEV_PROB_AH]["metrics"]["line_mismatch_count"]
        == 1
    )
    assert face_red[anchor_sentinel.AXIS_DEV_PROB_OU]["status"] == "ok"
    red = check_anchor_sentinel(db, now=now + timedelta(minutes=2))
    assert red.is_fail
    assert "dev_prob_ah=alert" in red.detail
    assert "line_mismatch=1" in red.detail


def test_g1_option_a_outage_stays_unpriced_with_grayscale_propline_reference(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    from goalx_backend.data.selection import (
        CanonicalSelectionValuation,
        Unpriced,
    )
    from goalx_backend.data.today import (
        HadQuoteStatus,
        SelectionTriple,
        TodayFixtureView,
    )
    from goalx_backend.evaluation import live_pricing

    ev = _sample_ah_ou_event(
        event_id="700001",
        commence_time="2026-11-08T15:00:00Z",
        last_update="2026-11-08T13:55:00Z",
    )
    obs_at = "2026-11-08T14:00:00+00:00"
    fid, oid = _seed_verified_epl_fixture(
        db, tmp_path, event=ev, observed_at=obs_at, verify=True
    )
    propline.store_events(
        db,
        propline.parse_events(
            "soccer_epl", [ev], observed_at=obs_at, observation_id=oid
        ),
        raw_root=tmp_path,
    )
    as_of = datetime(2026, 11, 8, 14, 10, tzinfo=UTC)
    row = TodayFixtureView(
        fixture_id=fid,
        match_code="周日001",
        business_date="2026-11-08",
        competition="英超",
        tier="tier1",
        home_team=ev["home_team"],
        away_team=ev["away_team"],
        kickoff_utc=ev["commence_time"],
        is_single=True,
        joined=True,
        had_quote=HadQuoteStatus(
            as_of=as_of.isoformat(), status="unknown", sale_state="on_sale"
        ),
        jc_odds=SelectionTriple(h=1.75, d=3.80, a=4.50),
    )
    # Source T completely absent (duck_con=None) while verified PropLine is fresh.
    live_pricing.enrich_today_fixtures_with_kernel(
        db, None, [row], as_of=as_of, raw_root=tmp_path
    )

    assert row.ev is None
    assert row.ev_interval is None
    assert row.valuations
    assert all(isinstance(v, Unpriced) for v in row.valuations)
    assert not any(isinstance(v, CanonicalSelectionValuation) for v in row.valuations)
    had_h = next(
        v for v in row.valuations if v.market_code == "had" and v.selection_code == "h"
    )
    assert isinstance(had_h, Unpriced)
    diag = had_h.diagnostic_reference
    assert diag is not None
    assert diag.scope == "diagnostic_only_never_actionable"
    assert diag.reference_source == "propline:pinnacle"
    assert diag.outage_alert is True
    assert diag.blocking_reason_code == "srct_outage_propline_reference"
    assert diag.consensus_prob_point is not None
    assert 0.0 < diag.consensus_prob_point < 1.0

    # Unverified event must NOT receive a PropLine grayscale outage reference.
    ev_u = _sample_ah_ou_event(
        event_id="700002",
        home_team="Everton",
        away_team="Fulham",
        commence_time="2026-11-08T15:00:00Z",
        last_update="2026-11-08T13:55:00Z",
    )
    fid_u, _ = _seed_verified_epl_fixture(
        db, tmp_path, event=ev_u, observed_at=obs_at, verify=False
    )
    row_u = TodayFixtureView(
        fixture_id=fid_u,
        match_code="周日002",
        business_date="2026-11-08",
        competition="英超",
        tier="tier1",
        home_team=ev_u["home_team"],
        away_team=ev_u["away_team"],
        kickoff_utc=ev_u["commence_time"],
        is_single=True,
        joined=True,
        had_quote=HadQuoteStatus(
            as_of=as_of.isoformat(), status="unknown", sale_state="on_sale"
        ),
        jc_odds=SelectionTriple(h=2.10, d=3.30, a=3.50),
    )
    assert (
        live_pricing.attach_propline_outage_diagnostic(
            db, row_u, as_of_utc=as_of, raw_root=tmp_path
        )
        is False
    )
    assert not row_u.valuations


def _seed_srct_oce_duckdb(
    duck_path: Path,
    *,
    sid: str,
    quote_at: datetime,
) -> Any:
    import duckdb

    dcon = duckdb.connect(str(duck_path))
    dcon.execute(
        """
        CREATE TABLE odds_change_event (
            sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
            published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,
            kickoff TIMESTAMPTZ, source_order INT,
            odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,
            line DOUBLE, home_water DOUBLE, away_water DOUBLE, status VARCHAR,
            first_materialized_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
        );
        CREATE TABLE market_quote (
            sid VARCHAR, market VARCHAR, cid VARCHAR, bookmaker_id VARCHAR,
            observed_at TIMESTAMPTZ, open_at TIMESTAMPTZ, latest_phase VARCHAR,
            open_line DOUBLE, open_home_water DOUBLE, open_away_water DOUBLE,
            latest_line DOUBLE, latest_home_water DOUBLE, latest_away_water DOUBLE,
            close_line DOUBLE, close_home_water DOUBLE, close_away_water DOUBLE,
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
        );
        """
    )
    dcon.execute(
        """
        INSERT INTO odds_change_event VALUES
        (?, 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
         1.80, 3.60, 4.40, NULL, NULL, NULL, '即'),
        (?, 'srct:1x2:545', '1x2', ?, ?, NULL, 1,
         1.82, 3.55, 4.35, NULL, NULL, NULL, '即')
        """,
        [sid, quote_at, quote_at, sid, quote_at, quote_at],
    )
    return dcon


def _publish_srct_1x2_receipt(
    conn: sqlite3.Connection,
    *,
    fid: int,
    sid: str,
    home_team: str,
    away_team: str,
    confirmed_at: datetime,
    kickoff: datetime,
    salestop: datetime,
    received_at: datetime,
) -> None:
    from goalx_backend.data import decision_supply as supply

    target = supply.Target(
        fid=fid,
        sid=sid,
        confirmed_at=confirmed_at,
        kickoff=kickoff,
        cutoff=salestop,
        teams=(home_team, away_team, "英超"),
    )
    page = supply.Page(
        target=target,
        market="1x2",
        requested=received_at - timedelta(seconds=1),
        received=received_at,
        published=received_at,
        digest="a" * 64,
        ref=f"srct/odds_1x2d/{sid}@decision.js",
        prices=(
            supply.Price(
                bookmaker="srct:1x2:177",
                values=(1.80, 3.60, 4.40),
                moved=received_at - timedelta(minutes=1),
            ),
            supply.Price(
                bookmaker="srct:1x2:545",
                values=(1.82, 3.55, 4.35),
                moved=received_at - timedelta(minutes=1),
            ),
        ),
    )
    assert supply.publish(conn, page, lambda: received_at) is True


def _seed_ex_r4_board(
    conn: sqlite3.Connection,
    obs_dir: Path,
    *,
    kickoff: datetime,
    salestop: datetime,
    confirmed_at: datetime,
    early_srct_at: datetime,
    propline_obs_at: datetime,
) -> tuple[int, int, dict[str, Any]]:
    from goalx_backend.data import mapping
    from goalx_backend.models import SaleStatusInput

    ev = _sample_ah_ou_event(
        event_id="700901",
        commence_time=kickoff.isoformat(),
        last_update=(propline_obs_at - timedelta(minutes=2)).isoformat(),
    )
    fid, oid = _seed_verified_epl_fixture(
        conn, obs_dir, event=ev, observed_at=propline_obs_at.isoformat(), verify=True
    )
    propline.store_events(
        conn,
        propline.parse_events(
            "soccer_epl",
            [ev],
            observed_at=propline_obs_at.isoformat(),
            observation_id=oid,
        ),
        raw_root=obs_dir,
    )
    fx_store.append_sale_status(
        conn,
        SaleStatusInput(
            fixture_id=fid,
            market_code=None,
            sale_state="on_sale",
            observed_at=propline_obs_at.isoformat(),
        ),
    )
    ko_bj_naive = kickoff.astimezone(fx_store.CST).replace(tzinfo=None).isoformat()
    mapping.link_fixture_sid(
        conn,
        fid,
        "880901",
        method="primary_key",
        meta={
            mapping.CONFIRMED_FACTS: [
                ev["home_team"],
                ev["away_team"],
                ko_bj_naive,
                ev["home_team"],
                ev["away_team"],
                "英超",
                "英超",
            ]
        },
        now=confirmed_at.isoformat(),
    )
    for sel, odd in (("h", 1.75), ("d", 3.80), ("a", 4.50)):
        conn.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at, meta
            ) VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?, ?)
            """,
            (
                fid,
                sel,
                odd,
                propline_obs_at.isoformat(),
                propline_obs_at.isoformat(),
                propline_obs_at.isoformat(),
                json.dumps({"single": 1, "sale_state": "on_sale"}),
            ),
        )
    conn.commit()
    _publish_srct_1x2_receipt(
        conn,
        fid=fid,
        sid="880901",
        home_team=ev["home_team"],
        away_team=ev["away_team"],
        confirmed_at=confirmed_at,
        kickoff=kickoff,
        salestop=salestop,
        received_at=early_srct_at,
    )
    return fid, oid, ev


def _make_ex_r4_row(
    fid: int, ev: dict[str, Any], kickoff: datetime, as_of: datetime
) -> Any:
    from goalx_backend.data.today import (
        HadQuoteStatus,
        SelectionTriple,
        TodayFixtureView,
    )

    return TodayFixtureView(
        fixture_id=fid,
        match_code=f"周日{fid:03d}",
        business_date="2026-11-08",
        competition="英超",
        tier="tier1",
        home_team=ev["home_team"],
        away_team=ev["away_team"],
        kickoff_utc=kickoff.isoformat(),
        is_single=True,
        joined=True,
        had_quote=HadQuoteStatus(
            as_of=as_of.isoformat(), status="on_sale", sale_state="on_sale"
        ),
        jc_odds=SelectionTriple(h=1.75, d=3.80, a=4.50),
    )


def _assert_http_today_outage_reference(
    tmp_path: Path, db_path: Path, obs_dir: Path, fid: int, as_of: datetime
) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend.main import create_app

    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=tmp_path / "res.db",
        corpus_root=tmp_path / "corpus",
        observations_dir=obs_dir,
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings)) as client:
        resp = client.get(
            "/api/v1/fixtures/today",
            params={"date": "2026-11-08", "as_of": as_of.isoformat()},
        )
        assert resp.status_code == 200
        fx_json = next(item for item in resp.json() if item["fixture_id"] == fid)
        had_h_json = next(
            v
            for v in fx_json["valuations"]
            if v["market_code"] == "had" and v["selection_code"] == "h"
        )
        assert had_h_json["status"] == "unpriced"
        assert (
            had_h_json["diagnostic_reference"]["reference_source"]
            == "propline:pinnacle"
        )
        assert had_h_json["diagnostic_reference"]["outage_alert"] is True


def _assert_had_outage_diag(row: Any, *, expected_propline: bool) -> None:
    from goalx_backend.data.selection import CanonicalSelectionValuation, Unpriced

    assert row.ev is None
    assert row.ev_interval is None
    assert all(isinstance(v, Unpriced) for v in row.valuations)
    assert not any(isinstance(v, CanonicalSelectionValuation) for v in row.valuations)
    had_h = next(
        v for v in row.valuations if v.market_code == "had" and v.selection_code == "h"
    )
    assert isinstance(had_h, Unpriced)
    assert had_h.diagnostic_reference is not None
    if expected_propline:
        assert had_h.diagnostic_reference.reference_source == "propline:pinnacle"
        assert had_h.diagnostic_reference.outage_alert is True
        assert (
            had_h.diagnostic_reference.blocking_reason_code
            == "srct_outage_propline_reference"
        )
    else:
        assert had_h.diagnostic_reference.reference_source != "propline:pinnacle"
        assert had_h.diagnostic_reference.outage_alert is False


def test_ex_r4_intraday_stale_srct_failover_raw_verify_and_fresh_invariant(
    tmp_path: Path,
) -> None:
    import gzip

    from goalx_backend.db import connect, migrate
    from goalx_backend.evaluation import live_pricing

    db_path = tmp_path / "ex_r4.db"
    obs_dir = tmp_path / "observations"
    obs_dir.mkdir()
    conn = connect(db_path)
    migrate(conn)

    kickoff = datetime(2026, 11, 8, 19, 0, tzinfo=UTC)
    salestop = datetime(2026, 11, 8, 14, 0, tzinfo=UTC)
    confirmed_at = datetime(2026, 11, 8, 5, 0, tzinfo=UTC)
    early_srct_at = datetime(2026, 11, 8, 7, 0, tzinfo=UTC)
    propline_obs_at = datetime(2026, 11, 8, 13, 10, tzinfo=UTC)
    as_of = datetime(2026, 11, 8, 13, 15, tzinfo=UTC)

    fid, oid, ev = _seed_ex_r4_board(
        conn,
        obs_dir,
        kickoff=kickoff,
        salestop=salestop,
        confirmed_at=confirmed_at,
        early_srct_at=early_srct_at,
        propline_obs_at=propline_obs_at,
    )
    dcon = _seed_srct_oce_duckdb(
        tmp_path / "ex_r4.duckdb", sid="880901", quote_at=early_srct_at
    )
    try:
        row = _make_ex_r4_row(fid, ev, kickoff, as_of)
        live_pricing.enrich_today_fixtures_with_kernel(
            conn, dcon, [row], as_of=as_of, raw_root=obs_dir
        )
        _assert_had_outage_diag(row, expected_propline=True)

        _assert_http_today_outage_reference(tmp_path, db_path, obs_dir, fid, as_of)
        alert_cnt = conn.execute(
            "SELECT COUNT(*) FROM ops_alert_events WHERE fingerprint = ?",
            (f"srct_outage_propline:2026-11-08:{fid}",),
        ).fetchone()[0]
        assert alert_cnt == 1

        # Adjacent boundary: tamper archived .json.gz file on disk -> rejected!
        raw_rel = str(
            conn.execute(
                "SELECT raw_ref FROM quote_observations WHERE id = ?", (oid,)
            ).fetchone()[0]
        )
        raw_file = obs_dir / raw_rel
        original_bytes = raw_file.read_bytes()
        tampered_event = deepcopy(ev)
        tampered_event["bookmakers"][0]["markets"][0]["outcomes"][0]["price"] = -150
        raw_file.write_bytes(gzip.compress(json.dumps([tampered_event]).encode()))

        row_tampered = _make_ex_r4_row(fid, ev, kickoff, as_of)
        live_pricing.enrich_today_fixtures_with_kernel(
            conn, dcon, [row_tampered], as_of=as_of, raw_root=obs_dir
        )
        _assert_had_outage_diag(row_tampered, expected_propline=False)

        # Invariant: fresh Source T sharp quote -> PropLine MUST NOT override!
        raw_file.write_bytes(original_bytes)
        _publish_srct_1x2_receipt(
            conn,
            fid=fid,
            sid="880901",
            home_team=ev["home_team"],
            away_team=ev["away_team"],
            confirmed_at=confirmed_at,
            kickoff=kickoff,
            salestop=salestop,
            received_at=as_of - timedelta(minutes=3),
        )
        row_fresh = _make_ex_r4_row(fid, ev, kickoff, as_of)
        live_pricing.enrich_today_fixtures_with_kernel(
            conn, dcon, [row_fresh], as_of=as_of, raw_root=obs_dir
        )
        _assert_had_outage_diag(row_fresh, expected_propline=False)
    finally:
        dcon.close()
        conn.close()


def _assert_historical_replay_outage_pure(
    tmp_path: Path,
    *,
    kickoff: datetime,
    salestop: datetime,
    confirmed_at: datetime,
    early_srct_at: datetime,
) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend.config import Settings
    from goalx_backend.data import corpus_duckdb, today
    from goalx_backend.db import connect, migrate
    from goalx_backend.main import create_app

    db_path2 = tmp_path / "f2_replay.db"
    obs_dir2 = tmp_path / "observations2"
    obs_dir2.mkdir()
    conn2 = connect(db_path2)
    migrate(conn2)
    try:
        fid2, _oid2, _ev2 = _seed_ex_r4_board(
            conn2,
            obs_dir2,
            kickoff=kickoff,
            salestop=salestop,
            confirmed_at=confirmed_at,
            early_srct_at=early_srct_at,
            propline_obs_at=datetime(2026, 11, 8, 13, 10, tzinfo=UTC),
        )
        settings2 = Settings(
            db_path=db_path2,
            research_db_path=tmp_path / "rs2.db",
            corpus_root=tmp_path / "corpus2",
            observations_dir=obs_dir2,
            enable_embedded_scheduler=False,
        )
        today.reset_live_today_cache()
        corpus_duckdb.reset_reader_pool()
        with TestClient(create_app(settings2)) as client:
            resp = client.get(
                "/api/v1/fixtures/today",
                params={
                    "date": "2026-11-08",
                    "as_of": "2026-11-08T13:15:00+00:00",
                    "include_all_markets": "true",
                },
            )
            assert resp.status_code == 200
            item = next(r for r in resp.json() if r["fixture_id"] == fid2)
            had_h = next(
                v
                for v in item["valuations"]
                if v["market_code"] == "had" and v["selection_code"] == "h"
            )
            assert (
                had_h["diagnostic_reference"]["reference_source"] == "propline:pinnacle"
            )
        replay_alerts = conn2.execute(
            "SELECT COUNT(*) FROM ops_alert_events"
        ).fetchone()[0]
        assert replay_alerts == 0
    finally:
        conn2.close()


def test_propline_outage_diagnostic_enforces_salestop_cutoff_and_replay_isolation(
    tmp_path: Path,
) -> None:
    """F-2 regression: post-SaleStop PropLine quotes never leak; ?as_of= GET is pure."""
    from goalx_backend.db import connect, migrate
    from goalx_backend.evaluation import live_pricing

    db_path = tmp_path / "f2_salestop.db"
    obs_dir = tmp_path / "observations"
    obs_dir.mkdir()
    conn = connect(db_path)
    migrate(conn)

    kickoff = datetime(2026, 11, 8, 19, 0, tzinfo=UTC)
    salestop = datetime(2026, 11, 8, 14, 0, tzinfo=UTC)  # 22:00 CST
    confirmed_at = datetime(2026, 11, 8, 5, 0, tzinfo=UTC)
    early_srct_at = datetime(2026, 11, 8, 7, 0, tzinfo=UTC)
    post_stop_propline_at = datetime(2026, 11, 8, 14, 30, tzinfo=UTC)
    post_stop_as_of = datetime(2026, 11, 8, 14, 35, tzinfo=UTC)

    fid, _oid, ev = _seed_ex_r4_board(
        conn,
        obs_dir,
        kickoff=kickoff,
        salestop=salestop,
        confirmed_at=confirmed_at,
        early_srct_at=early_srct_at,
        propline_obs_at=post_stop_propline_at,
    )
    dcon = _seed_srct_oce_duckdb(
        tmp_path / "f2.duckdb", sid="880901", quote_at=early_srct_at
    )
    try:
        row_post = _make_ex_r4_row(fid, ev, kickoff, post_stop_as_of)
        live_pricing.enrich_today_fixtures_with_kernel(
            conn, dcon, [row_post], as_of=post_stop_as_of, raw_root=obs_dir
        )
        _assert_had_outage_diag(row_post, expected_propline=False)
        alerts_after_post = conn.execute(
            "SELECT COUNT(*) FROM ops_alert_events"
        ).fetchone()[0]
        assert alerts_after_post == 0

        _assert_historical_replay_outage_pure(
            tmp_path,
            kickoff=kickoff,
            salestop=salestop,
            confirmed_at=confirmed_at,
            early_srct_at=early_srct_at,
        )
    finally:
        dcon.close()
        conn.close()
