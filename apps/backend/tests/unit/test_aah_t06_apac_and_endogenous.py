"""Ticket 06 tests: isolated APAC deep universe and PIT endogenous features."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from goalx_backend import storage_schemas as schemas
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, leagues, news, player_impact
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_deep, srct_remat


def _open_catalog(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / "catalog.sqlite"))
    conn.row_factory = sqlite3.Row
    schemas.migrate_catalog(conn)
    return conn


def _day_row(
    sid: str,
    league: str,
    label: str,
    home: str,
    away: str,
    score: str,
) -> str:
    h, a = score.split("-")
    return (
        "<tr height=18 align=center>"
        f"<td><span>{league}</span></td><td>{label}</td><td class=style1>完</td>"
        f"<td align=right>{home}</td>"
        f"<td class=style1><font color=blue>{h}</font>-<font color=red>{a}</font></td>"
        f"<td align=left>{away}</td>"
        "<td>1-0</td>"
        f"<td><a onclick='analysis({sid})'>析</a></td></tr>"
    )


def _day_page_bytes(rows: list[str]) -> bytes:
    html = f"<html><body><table>{''.join(rows)}</table></body></html>"
    return html.encode("gb18030")


def _stats_html_bytes(
    home_players: list[tuple[str, str, str]],
    away_players: list[tuple[str, str, str]],
    *,
    home_xg: float = 1.6,
    away_xg: float = 0.8,
) -> bytes:
    def _build_side(
        players: list[tuple[str, str, str]], team_id: int
    ) -> dict[str, object]:
        return {
            "teamId": team_id,
            "starters": [
                {"playerId": pid, "playerName": name, "position": pos}
                for pid, name, pos in players
            ],
            "substitutes": [],
        }

    payload = {
        "techStat": {
            "itemList": [
                {
                    "kind": "EXPECTED_GOALS",
                    "name": "预期进球",
                    "home": {"value": home_xg},
                    "away": {"value": away_xg},
                }
            ]
        },
        "lineup": {
            "confirmed": True,
            "isPredicted": False,
            "home": _build_side(home_players, 1001),
            "away": _build_side(away_players, 1002),
        },
        "events": {"eventList": []},
    }
    encoded = json.dumps(payload, ensure_ascii=False)
    return (
        f"<html><body><script>var jsonData = {encoded};</script></body></html>"
    ).encode()


def _squad(prefix: str) -> list[tuple[str, str, str]]:
    positions = ["GK", "DF", "DF", "DF", "DF", "MF", "MF", "MF", "FW", "FW", "FW"]
    return [
        (f"{prefix}{i}", f"{prefix}_P{i}", pos) for i, pos in enumerate(positions, 1)
    ]


def _to_news_sheet(
    home_team: str,
    away_team: str,
    home_players: list[tuple[str, str, str]],
    away_players: list[tuple[str, str, str]],
    kickoff_utc: datetime,
    received_utc: datetime,
) -> news.Sheet:
    players = tuple(
        news.Player(
            side="home",
            team=home_team,
            raw_id=pid,
            stable_id=f"srct:{pid}",
            name=name,
            role=pos,
        )
        for pid, name, pos in home_players
    ) + tuple(
        news.Player(
            side="away",
            team=away_team,
            raw_id=pid,
            stable_id=f"srct:{pid}",
            name=name,
            role=pos,
        )
        for pid, name, pos in away_players
    )
    return news.Sheet(
        sid="apac-live-1",
        official=True,
        source="srct",
        kickoff=kickoff_utc,
        received=received_utc,
        readable_at=received_utc,
        digest="a" * 64,
        players=players,
    )


def _seed_mixed_day_archive(
    store: CorpusStore,
    kawasaki: list[tuple[str, str, str]],
    urawa: list[tuple[str, str, str]],
    melbourne: list[tuple[str, str, str]],
    sydney: list[tuple[str, str, str]],
) -> None:
    """Seed 3 historical days with EPL + J1 (日职) + A-League (澳洲甲)."""
    day_specs = [
        ("2026-08-01", "1日18:00", "5001", "8001", "8101", "2-1", "3-1", "1-0"),
        ("2026-08-08", "8日18:00", "5002", "8002", "8102", "1-1", "2-0", "0-2"),
        ("2026-08-15", "15日18:00", "5003", "8003", "8103", "0-2", "4-0", "1-1"),
    ]
    for day_str, label, epl_sid, j1_sid, au_sid, epl_sc, j1_sc, au_sc in day_specs:
        fetched_at = f"{day_str}T13:00:00+00:00"
        body = _day_page_bytes(
            [
                _day_row(epl_sid, "英超", label, "阿森纳", "利物浦", epl_sc),
                _day_row(j1_sid, "日职", label, "川崎前锋", "浦和红钻", j1_sc),
                _day_row(au_sid, "澳洲甲", label, "墨尔本城", "悉尼FC", au_sc),
            ]
        )
        raw_ref = store.ingest_raw(
            srct.SRCT_PROVIDER, srct.DAY_DATASET, day_str, body, ext=".htm"
        )
        # Bronze day_page stays strictly Euro-core-15 (production behavior).
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            [
                srct._bronze_row(
                    day_str,
                    srct.DAY_DATASET,
                    raw_ref.sha256,
                    fetched_at,
                    srct._day_payload(body),
                )
            ],
        )
        j1_stats = _stats_html_bytes(kawasaki, urawa, home_xg=2.2, away_xg=0.7)
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.STATS_DATASET, j1_sid, j1_stats, ext=".html"
        )
        au_stats = _stats_html_bytes(melbourne, sydney, home_xg=1.4, away_xg=1.0)
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.STATS_DATASET, au_sid, au_stats, ext=".html"
        )


def test_apac_fixture_universe_is_denominator_isolated_and_feeds_player_impact(
    tmp_path: Path,
) -> None:
    """APAC matches enter apac_fixture_universe without altering Euro denominators."""
    assert len(leagues.CORPUS_SCOPE_LEAGUES) == 15
    assert len(leagues.LEAGUE_TO_FD) == 11

    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
    )
    store = CorpusStore(settings.corpus_root)
    cat_conn = _open_catalog(tmp_path)
    try:
        kawasaki = _squad("K")
        urawa = _squad("U")
        melbourne = _squad("M")
        sydney = _squad("S")
        _seed_mixed_day_archive(store, kawasaki, urawa, melbourne, sydney)

        # Materialize via srct_remat (zero network) + deep silver.
        remat_report = srct_remat.run_remat(store, full=True)
        assert not remat_report.degraded
        assert remat_report.fixture["rows"] == 3
        assert remat_report.apac_fixture["rows"] == 6

        srct_deep.build_srct_deep_silver(store)

        # Red line: Euro denominators completely unchanged.
        assert len(leagues.CORPUS_SCOPE_LEAGUES) == 15
        assert len(leagues.LEAGUE_TO_FD) == 11

        with corpus_duckdb.reader(settings) as duck_con:
            assert duck_con is not None
            euro_leagues = {
                str(r[0])
                for r in duck_con.execute(
                    "SELECT DISTINCT league FROM fixture_universe"
                ).fetchall()
            }
            assert euro_leagues == {"英超"}
            euro_count = duck_con.execute(
                "SELECT count(*) FROM fixture_universe"
            ).fetchone()
            assert euro_count is not None
            assert euro_count[0] == 3

            apac_rows = duck_con.execute(
                "SELECT sid, league, scope_tier FROM apac_fixture_universe ORDER BY sid"
            ).fetchall()
            assert apac_rows == [
                ("8001", "日职联", "apac_early5"),
                ("8002", "日职联", "apac_early5"),
                ("8003", "日职联", "apac_early5"),
                ("8101", "澳超", "apac_early5"),
                ("8102", "澳超", "apac_early5"),
                ("8103", "澳超", "apac_early5"),
            ]

            mat_res = player_impact.materialize_player_impact(duck_con, cat_conn)
            assert mat_res.matches_processed == 6
            assert mat_res.rows_written == 6 * 22

        # On-sale J1 match before SaleStop finds real 90d regulars (not 0-min rookies).
        target_kickoff = datetime(2026, 8, 22, 10, 0, tzinfo=UTC)
        salestop = target_kickoff - timedelta(minutes=30)
        cutoff = salestop - timedelta(minutes=10)
        sheet = _to_news_sheet(
            "川崎前锋",
            "浦和红钻",
            kawasaki,
            urawa,
            target_kickoff,
            received_utc=cutoff - timedelta(minutes=5),
        )
        delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet,
            cutoff,
            effective_salestop_utc=salestop,
        )
        assert delta is not None
        assert delta.home_baseline_count == 11
        assert delta.away_baseline_count == 11
        assert delta.rookie_or_unknown_prior is False
        assert delta.unknown_player_ids == ()
    finally:
        cat_conn.close()


def _seed_referee_duck() -> object:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR,
            league VARCHAR,
            kickoff TIMESTAMP,
            home VARCHAR,
            away VARCHAR,
            home_goals SMALLINT,
            away_goals SMALLINT,
            stage VARCHAR,
            day VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE apac_fixture_universe (
            sid VARCHAR,
            league VARCHAR,
            kickoff TIMESTAMP,
            home VARCHAR,
            away VARCHAR,
            home_goals SMALLINT,
            away_goals SMALLINT,
            stage VARCHAR,
            day VARCHAR,
            scope_tier VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_analysis_deep (
            sid VARCHAR,
            referee VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_half_stats (
            sid VARCHAR,
            period VARCHAR,
            home_penalties SMALLINT,
            away_penalties SMALLINT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_match_events (
            sid VARCHAR,
            minute SMALLINT,
            side VARCHAR,
            kind VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_day_halftime (
            sid VARCHAR,
            home_red_cards SMALLINT,
            away_red_cards SMALLINT
        )
        """
    )
    return con


def test_referee_discipline_profile_pit_shrinkage_and_missingness() -> None:
    """Ref_X prior shrinks to comp mean, drops target/future, None if unknown."""
    from goalx_backend.data import endogenous_features

    con = _seed_referee_duck()
    base_ko = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
    target_ko = datetime(2026, 9, 1, 15, 0, tzinfo=UTC)
    try:
        # 25 prior matches for Ref_X: 11 penalties, 6 red cards.
        for i in range(25):
            sid = f"rx_{i}"
            ko = (
                (base_ko + timedelta(days=i * 3))
                .astimezone(endogenous_features.BEIJING)
                .replace(tzinfo=None)
            )
            con.execute(
                "INSERT INTO fixture_universe VALUES "
                "(?, '英超', ?, 'H', 'A', 1, 1, 'league', '2026-03-01')",
                [sid, ko],
            )
            con.execute("INSERT INTO srct_analysis_deep VALUES (?, 'Ref_X')", [sid])
            pens = 1 if i < 11 else 0
            con.execute(
                "INSERT INTO srct_half_stats VALUES (?, 'full', ?, 0)", [sid, pens]
            )
            if i < 6:
                con.execute(
                    "INSERT INTO srct_match_events VALUES (?, 70, 'away', 'red')",
                    [sid],
                )

        # 50 prior matches for league baseline referees: 0 penalties, 0 reds.
        for i in range(50):
            sid = f"rl_{i}"
            ko = (
                (base_ko + timedelta(days=i * 2))
                .astimezone(endogenous_features.BEIJING)
                .replace(tzinfo=None)
            )
            con.execute(
                "INSERT INTO fixture_universe VALUES "
                "(?, '英超', ?, 'H2', 'A2', 1, 0, 'league', '2026-03-01')",
                [sid, ko],
            )
            con.execute("INSERT INTO srct_analysis_deep VALUES (?, 'Ref_Calm')", [sid])
            con.execute("INSERT INTO srct_half_stats VALUES (?, 'full', 0, 0)", [sid])

        # Same-match row with extreme discipline events must be excluded.
        target_naive = target_ko.astimezone(endogenous_features.BEIJING).replace(
            tzinfo=None
        )
        con.execute(
            "INSERT INTO fixture_universe VALUES "
            "('target_1', '英超', ?, '阿森纳', '切尔西', 2, 2, 'league', '2026-09-01')",
            [target_naive],
        )
        con.execute("INSERT INTO srct_analysis_deep VALUES ('target_1', 'Ref_X')")
        con.execute("INSERT INTO srct_half_stats VALUES ('target_1', 'full', 5, 5)")
        con.execute(
            "INSERT INTO srct_match_events VALUES "
            "('target_1', 10, 'home', 'red'), ('target_1', 20, 'away', 'red')"
        )

        # Future match after target kickoff (and inside 120m buffer) must be excluded.
        within_buf_naive = (
            (target_ko - timedelta(minutes=60))
            .astimezone(endogenous_features.BEIJING)
            .replace(tzinfo=None)
        )
        future_naive = (
            (target_ko + timedelta(days=2))
            .astimezone(endogenous_features.BEIJING)
            .replace(tzinfo=None)
        )
        for sid, ko in (("buf_1", within_buf_naive), ("fut_1", future_naive)):
            con.execute(
                "INSERT INTO fixture_universe VALUES "
                "(?, '英超', ?, 'H', 'A', 0, 0, 'league', '2026-09-03')",
                [sid, ko],
            )
            con.execute("INSERT INTO srct_analysis_deep VALUES (?, 'Ref_X')", [sid])
            con.execute("INSERT INTO srct_half_stats VALUES (?, 'full', 9, 9)", [sid])
            con.execute(
                "INSERT INTO srct_match_events VALUES "
                "(?, 50, 'home', 'red'), (?, 60, 'away', 'second_yellow')",
                [sid, sid],
            )

        res = endogenous_features.query_endogenous_match_features(
            con,
            sid="target_1",
            competition="英超",
            home_team="阿森纳",
            away_team="切尔西",
            target_kickoff_utc=target_ko,
        )
        prof = res.referee_profile
        assert prof is not None
        assert prof.referee_name == "Ref_X"
        assert prof.prior_matches == 25
        # Expected competition prior: 11/75 penalties, 6/75 reds.
        expected_comp_pen = 11.0 / 75.0
        expected_comp_red = 6.0 / 75.0
        expected_shrunk_pen = (25 * (11.0 / 25.0) + 10.0 * expected_comp_pen) / 35.0
        expected_shrunk_red = (25 * (6.0 / 25.0) + 10.0 * expected_comp_red) / 35.0
        assert abs(prof.competition_prior_penalties - expected_comp_pen) < 1e-9
        assert abs(prof.competition_prior_reds - expected_comp_red) < 1e-9
        assert abs(prof.penalties_per_match - expected_shrunk_pen) < 1e-9
        assert abs(prof.red_cards_per_match - expected_shrunk_red) < 1e-9
        assert prof.penalties_per_match > prof.competition_prior_penalties
        assert prof.red_cards_per_match > prof.competition_prior_reds

        # Unknown / blank referee MUST return None (never 0.0).
        for missing_ref in (None, "", "   "):
            unknown_res = endogenous_features.query_endogenous_match_features(
                con,
                sid="unknown_ref_sid",
                competition="英超",
                home_team="阿森纳",
                away_team="切尔西",
                target_kickoff_utc=target_ko,
                referee_name=missing_ref,
            )
            assert unknown_res.referee_profile is None
    finally:
        con.close()


def test_away_travel_haversine_rest_diff_and_boundaries() -> None:
    """Travel uses prior venue; rest caps at 336h; missing coords return None."""
    from goalx_backend.data import endogenous_features

    target_ko = datetime(2026, 9, 10, 12, 0, tzinfo=UTC)
    # Home rested 7d (168h); away rested 3d (72h) ~2,422 km away (lat 35, dlon 26.6).
    coords = {
        "home_fc": (35.0, 139.0),
        "away_fc": (35.5, 139.5),
        "cup_host_fc": (35.0, 112.4),
    }
    direct_km = endogenous_features.haversine_km(35.0, 139.0, 35.0, 112.4)
    assert 2350.0 <= direct_km <= 2500.0

    completed = [
        # Home team played 7 days ago at home_fc.
        endogenous_features.CompletedMatchRecord(
            sid="h_prev",
            competition="日职联",
            kickoff_utc=target_ko - timedelta(days=7),
            home_team="home_fc",
            away_team="other_1",
        ),
        # Away team played 3 days ago AWAY at cup_host_fc (~2,422 km from home_fc).
        endogenous_features.CompletedMatchRecord(
            sid="a_prev",
            competition="亚冠精英",
            kickoff_utc=target_ko - timedelta(days=3),
            home_team="cup_host_fc",
            away_team="away_fc",
        ),
        # Future match after target kickoff must be ignored.
        endogenous_features.CompletedMatchRecord(
            sid="future_1",
            competition="日职联",
            kickoff_utc=target_ko + timedelta(hours=1),
            home_team="home_fc",
            away_team="away_fc",
        ),
    ]
    res = endogenous_features.compute_travel_and_rest(
        "home_fc",
        "away_fc",
        target_ko,
        completed,
        venue_coords=coords,
    )
    assert res.away_travel_km is not None
    assert abs(res.away_travel_km - direct_km) < 1e-6
    assert 2350.0 <= res.away_travel_km <= 2500.0
    assert res.home_rest_hours == 168.0
    assert res.away_rest_hours == 72.0
    assert res.rest_diff_hours == 96.0

    # Off-season cap: home 60d, away 30d -> both capped at 336.0h => diff 0.0.
    off_season = [
        endogenous_features.CompletedMatchRecord(
            sid="h_old",
            competition="日职联",
            kickoff_utc=target_ko - timedelta(days=60),
            home_team="home_fc",
            away_team="other_1",
        ),
        endogenous_features.CompletedMatchRecord(
            sid="a_old",
            competition="日职联",
            kickoff_utc=target_ko - timedelta(days=30),
            home_team="cup_host_fc",
            away_team="away_fc",
        ),
    ]
    capped = endogenous_features.compute_travel_and_rest(
        "home_fc",
        "away_fc",
        target_ko,
        off_season,
        venue_coords=coords,
    )
    assert capped.rest_diff_hours == 0.0

    # Asymmetric cap: home 60d (capped 336h), away 4d (96h) => +240.0h.
    asym = [
        off_season[0],
        endogenous_features.CompletedMatchRecord(
            sid="a_recent",
            competition="日职联",
            kickoff_utc=target_ko - timedelta(days=4),
            home_team="cup_host_fc",
            away_team="away_fc",
        ),
    ]
    asym_res = endogenous_features.compute_travel_and_rest(
        "home_fc",
        "away_fc",
        target_ko,
        asym,
        venue_coords=coords,
    )
    assert asym_res.rest_diff_hours == 336.0 - 96.0

    # Missing coordinates MUST return None (never 0.0).
    missing_coords_res = endogenous_features.compute_travel_and_rest(
        "home_fc",
        "away_fc",
        target_ko,
        completed,
        venue_coords={"home_fc": (35.0, 139.0)},
    )
    assert missing_coords_res.away_travel_km is None
    assert missing_coords_res.rest_diff_hours == 96.0

    # Missing prior match MUST return None for both rest_diff_hours and away_travel_km.
    no_prior_res = endogenous_features.compute_travel_and_rest(
        "home_fc",
        "unknown_away",
        target_ko,
        completed,
        venue_coords=coords,
    )
    assert no_prior_res.away_travel_km is None
    assert no_prior_res.rest_diff_hours is None


def test_build_endogenous_features_unions_apac_and_day_halftime_fallback() -> None:
    """Batch builder unions APAC universe and falls back to day_halftime reds."""
    from goalx_backend.data import endogenous_features

    con = _seed_referee_duck()
    try:
        t1 = datetime(2026, 8, 1, 18, 0)
        t2 = datetime(2026, 8, 8, 18, 0)
        con.execute(
            "INSERT INTO apac_fixture_universe VALUES "
            "('ap1', '日职联', ?, '川崎前锋', '浦和红钻', "
            "2, 1, 'league', '2026-08-01', 'apac_early5'),"
            "('ap2', '日职联', ?, '大阪钢巴', '川崎前锋', "
            "1, 0, 'league', '2026-08-08', 'apac_early5')",
            [t1, t2],
        )
        con.execute(
            "INSERT INTO srct_analysis_deep VALUES ('ap1', 'J_Ref'), ('ap2', 'J_Ref')"
        )
        # No srct_match_events row for ap1 -> fall back to srct_day_halftime reds.
        con.execute("INSERT INTO srct_day_halftime VALUES ('ap1', 1, 1)")
        con.execute("INSERT INTO srct_half_stats VALUES ('ap1', 'full', 1, 0)")

        features = endogenous_features.build_endogenous_features(con)
        assert set(features) == {"ap1", "ap2"}

        # First match has no prior history.
        assert features["ap1"].referee_profile is None
        assert features["ap1"].travel_and_rest.away_travel_km is None
        assert features["ap1"].travel_and_rest.rest_diff_hours is None

        # Second match sees ap1 (1 pen, 2 reds) and travel Kawasaki -> Gamba Osaka.
        prof2 = features["ap2"].referee_profile
        assert prof2 is not None
        assert prof2.prior_matches == 1
        assert prof2.penalties_per_match == 1.0
        assert prof2.red_cards_per_match == 2.0
        travel2 = features["ap2"].travel_and_rest.away_travel_km
        assert travel2 is not None
        # Kawasaki (35.5858, 139.6527) -> Gamba Osaka (34.8026, 135.5382) ≈ 382 km
        assert 350.0 <= travel2 <= 420.0
    finally:
        con.close()
