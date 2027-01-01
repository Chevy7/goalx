"""Ticket 06 tests: isolated APAC deep universe and PIT endogenous features."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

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


def _seed_monthly_bronze_fixture(store: CorpusStore) -> tuple[Path, Path]:
    dec_rows: list[dict[str, object]] = []
    for idx in range(1, 21):
        key = f"dec-{idx:02d}"
        ts = f"2026-12-{idx:02d}T10:00:00+00:00"
        body = json.dumps({"seq": idx, "month": "2026-12"}).encode("utf-8")
        ref = store.ingest_raw("testp", "testds", key, body, ext=".json")
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at = ? WHERE key = ?", (ts, key)
        )
        store._checkpoint().commit()
        dec_rows.append(
            {
                "provider": "testp",
                "dataset": "testds",
                "sid": key,
                "fetched_at": ts,
                "parser_version": "v1",
                "raw_sha": ref.sha256,
                "payload": {"seq": idx},
            }
        )
    store.append_bronze("testp", "testds", dec_rows, shard_monthly=True)

    jan_rows: list[dict[str, object]] = []
    for idx in range(1, 21):
        key = f"jan-{idx:02d}"
        ts = f"2027-01-{idx:02d}T10:00:00+00:00"
        body = json.dumps({"seq": idx, "month": "2027-01"}).encode("utf-8")
        ref = store.ingest_raw("testp", "testds", key, body, ext=".json")
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at = ? WHERE key = ?", (ts, key)
        )
        store._checkpoint().commit()
        if idx <= 15:
            jan_rows.append(
                {
                    "provider": "testp",
                    "dataset": "testds",
                    "sid": key,
                    "fetched_at": ts,
                    "parser_version": "v1",
                    "raw_sha": ref.sha256,
                    "payload": {"seq": idx},
                }
            )
    store.append_bronze("testp", "testds", jan_rows, shard_monthly=True)
    return (
        store.bronze_shard_path("testp", "testds", "2026-12"),
        store.bronze_shard_path("testp", "testds", "2027-01"),
    )


def test_ex_r5_monthly_bronze_shard_power_loss_heal_and_intact_noop(
    tmp_path: Path,
) -> None:
    import hashlib

    store = CorpusStore(tmp_path / "corpus")
    try:
        dec_shard, jan_shard = _seed_monthly_bronze_fixture(store)
        dec_stat_before = dec_shard.stat()
        # Simulate power-loss half-written corrupt gzip member on 2027-01 shard.
        with jan_shard.open("ab") as fh:
            fh.write(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03\xff\xaa\xbb")

        prefix_lines, err = store.scan_bronze_prefix("testp", "testds")
        assert len(prefix_lines) == 35
        assert err is not None

        def _replayer(
            key: str, body: bytes, ts: str, _prov: str
        ) -> dict[str, object] | None:
            parsed = json.loads(body.decode("utf-8"))
            return {
                "provider": "testp",
                "dataset": "testds",
                "sid": key,
                "fetched_at": ts,
                "parser_version": "v1",
                "raw_sha": hashlib.sha256(body).hexdigest(),
                "payload": {"seq": parsed["seq"]},
            }

        heal = store.heal_corrupt_bronze(
            "testp",
            "testds",
            raw_ext=".json",
            replay_fn=_replayer,
            expected_parser_version="v1",
        )
        assert heal.healed is True
        assert heal.intact_rows == 35
        assert heal.replayed_rows == 5
        # Healthy 2026-12 shard untouched and legacy single file NOT created!
        assert not store.bronze_path("testp", "testds").exists()
        assert dec_shard.stat().st_mtime_ns == dec_stat_before.st_mtime_ns

        q_rows = store.quarantine_records(layer="bronze")
        assert len(q_rows) == 1
        assert q_rows[0]["intact_rows"] == 15
        assert q_rows[0]["replayed_rows"] == 5
        assert int(q_rows[0]["byte_size"]) > 0

        lines = list(store.iter_bronze_lines("testp", "testds"))
        assert len(lines) == 40
        rows = store.read_bronze("testp", "testds")
        assert len(rows) == 40
        assert len({str(r["sid"]) for r in rows}) == 40

        # Adjacent boundary: all monthly shards intact -> healed=False, zero writes.
        jan_stat_healed = jan_shard.stat()
        noop = store.heal_corrupt_bronze(
            "testp",
            "testds",
            raw_ext=".json",
            replay_fn=_replayer,
            expected_parser_version="v1",
        )
        assert noop.healed is False
        assert noop.intact_rows == 40
        assert dec_shard.stat().st_mtime_ns == dec_stat_before.st_mtime_ns
        assert jan_shard.stat().st_mtime_ns == jan_stat_healed.st_mtime_ns
    finally:
        store.close()


def _seed_mini_gold_inputs(settings: Settings, store: CorpusStore) -> None:
    from goalx_backend import db
    from goalx_backend.data import silver
    from goalx_backend.data.ingest import (
        elo_silver,
        srct_market,
        srct_odds,
        srct_silver,
    )

    conn = db.connect(settings.db_path)
    db.migrate(conn)
    from apps.backend.tests.conftest import seed_retired_archive_tables

    from goalx_backend.data import results as rs_store

    seed_retired_archive_tables(conn, ("understat_matches",))
    rs_store.upsert_hist_matches(
        conn,
        [
            {
                **dict.fromkeys(rs_store._HIST_REQUIRED),
                "competition": "E0",
                "season": "2425",
                "match_date": "2024-08-17",
                "home_team": "Arsenal",
                "away_team": "Wolves",
                "fthg": 2,
                "ftag": 0,
                "ftr": "H",
                "psc_home": 1.25,
                "psc_draw": 6.10,
                "psc_away": 12.0,
            }
        ],
    )
    conn.execute(
        """
        INSERT INTO understat_matches (
            match_id, league, season, datetime_utc,
            home_team_id, home_team, away_team_id, away_team,
            is_result, goals_home, goals_away, xg_home, xg_away,
            first_seen_at, observed_at
        ) VALUES (
            'u101', 'epl', '2024', '2024-08-17 14:00:00',
            '83', 'Arsenal', '229', 'Wolverhampton Wanderers',
            1, 2, 0, 1.85, 0.45,
            '2025-01-01T00:00:00+00:00', '2025-01-01T00:00:00+00:00'
        )
        """
    )
    conn.commit()
    conn.close()

    body = _day_page_bytes(
        [_day_row("9101", "英超", "17日22:00", "阿森纳", "狼队", "2-0")]
    )
    ref = store.ingest_raw(
        srct.SRCT_PROVIDER, srct.DAY_DATASET, "2024-08-17", body, ext=".htm"
    )
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.DAY_DATASET,
        [
            srct._bronze_row(
                "2024-08-17",
                srct.DAY_DATASET,
                ref.sha256,
                "2024-08-18T01:00:00+00:00",
                srct._day_payload(body),
            )
        ],
    )
    srct_silver.build_fixture_universe(store)
    for ds_name, schema in (
        (srct_market.MARKET_DATASET, srct_market._QUOTE_SCHEMA),
        (srct_odds.ODDS_DATASET, srct_odds._ODDS_SCHEMA),
        (srct_silver.XG_DATASET, srct_silver._XG_SCHEMA),
    ):
        ds_root = store.silver_path(srct.SRCT_PROVIDER, ds_name)
        silver.write_partition(
            ds_root / "season=2024-25" / "competition=英超", [], schema
        )
        silver.write_dataset_meta(ds_root, {"silver_version": "v1", "rows": 0})
    elo_root = store.silver_path(elo_silver.PROVIDER, elo_silver.DATASET)
    silver.write_partition(
        elo_root / "all",
        [
            {
                "sid": "9101",
                "league": "英超",
                "season": "2024-25",
                "kickoff": datetime(2024, 8, 17, 22, 0),
                "home": "阿森纳",
                "away": "狼队",
                "elo_home_pre": 1820.0,
                "elo_away_pre": 1610.0,
                "elo_home_post": 1825.0,
                "elo_away_post": 1605.0,
            }
        ],
        elo_silver._SCHEMA,
    )
    silver.write_dataset_meta(elo_root, {"silver_version": "v1", "rows": 1})


def test_ex_r5_gold_rebuild_worker_zero_dual_libsqlite3_overlap(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import pytest

    from goalx_backend import db, tasks
    from goalx_backend.data import gold
    from goalx_backend.tasks import materialize as mat_mod

    mp = monkeypatch if isinstance(monkeypatch, pytest.MonkeyPatch) else None
    assert mp is not None
    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
    )
    store = CorpusStore(settings.corpus_root)
    try:
        _seed_mini_gold_inputs(settings, store)
        open_sqlite_count = [0]
        seen_attach_flags: list[tuple[bool, int]] = []
        orig_connect = db.connect
        orig_lockfree = corpus_duckdb.connect_lockfree

        def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
            raw_c = orig_connect(*args, **kwargs)  # type: ignore[arg-type]
            open_sqlite_count[0] += 1
            return raw_c

        def _spy_lockfree(s: Settings, *, attach_sqlite: bool = False) -> object:
            seen_attach_flags.append((attach_sqlite, open_sqlite_count[0]))
            assert attach_sqlite is False, "MUST NOT attach sqlite while face is open!"
            return orig_lockfree(s, attach_sqlite=attach_sqlite)

        mp.setattr(tasks, "connect", _spy_connect)
        mp.setattr(corpus_duckdb, "connect_lockfree", _spy_lockfree)
        report = mat_mod._gold_rebuild_gold_worker(settings)
        assert report.gold_version == gold.GOLD_VERSION
        assert report.rows == 1
        assert report.fd_paired == 1
        assert seen_attach_flags == [(False, 1)]

        check_face = orig_connect(settings.db_path, readonly=True)
        try:
            ver = gold.verify_inputs_unchanged(store, check_face)
            assert ver["consistent"] is True
        finally:
            check_face.close()
    finally:
        store.close()


def _analysis_html_bytes(referee: str) -> bytes:
    html = (
        "<html><head><title>甲VS乙-数据分析-新球体育</title></head><body>"
        f"<div>主裁判：{referee}</div>"
        "<script>var h_data =[['25-05-10',36,'日职',52,'川崎前锋',60,'浦和']];"
        "</script></body></html>"
    )
    return html.encode("utf-8")


def _seed_hundred_apac_days(store: CorpusStore) -> None:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    for idx in range(100):
        day_dt = start + timedelta(days=idx)
        day_str = day_dt.strftime("%Y-%m-%d")
        label = f"{day_dt.day}日18:00"
        sid = f"{70000 + idx}"
        body = _day_page_bytes(
            [_day_row(sid, "日职", label, "川崎前锋", "浦和红钻", "2-1")]
        )
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.DAY_DATASET, day_str, body, ext=".htm"
        )
        if idx < 5:
            ay = _analysis_html_bytes("J_Strict_Ref")
            store.ingest_raw(
                srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET, sid, ay, ext=".html"
            )
            store._checkpoint().execute(
                "UPDATE raw_artifacts SET fetched_at = ? WHERE dataset = ? AND key = ?",
                (f"{day_str}T07:00:00+00:00", srct.ANALYSIS_DATASET, sid),
            )
            store._checkpoint().commit()


def _assert_o1_isolated_endogenous_view(store: CorpusStore) -> None:
    import duckdb

    from goalx_backend.data import endogenous_features

    endo_pq = (
        store.silver_path(endogenous_features.PROVIDER, endogenous_features.DATASET)
        / "data.parquet"
    )
    assert endo_pq.is_file()
    isolated_duck = duckdb.connect(":memory:")
    try:
        isolated_duck.execute(
            f"CREATE VIEW endogenous_match_features AS "
            f"SELECT * FROM read_parquet('{endo_pq.as_posix()}')"
        )
        fast_feat = endogenous_features.query_endogenous_match_features(
            isolated_duck,
            sid="79901",
            competition="日职联",
            home_team="大阪钢巴",
            away_team="川崎前锋",
            target_kickoff_utc=datetime(2026, 7, 10, 10, 0, tzinfo=UTC),
        )
        assert fast_feat.referee_profile is not None
        assert fast_feat.referee_profile.referee_name == "J_Strict_Ref"
    finally:
        isolated_duck.close()


def test_ex_r5_apac_incremental_single_read_endogenous_pit_referee_and_o1_view(
    tmp_path: Path,
) -> None:
    from goalx_backend import db
    from goalx_backend.data import endogenous_features, gold, silver
    from goalx_backend.data.ingest import srct_silver
    from goalx_backend.tasks import materialize as mat_mod

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
    )
    with db.connect(settings.db_path) as c0:
        db.migrate(c0)
    store = CorpusStore(settings.corpus_root)
    store_full = CorpusStore(tmp_path / "corpus_full_oracle")
    try:
        _seed_hundred_apac_days(store)
        assert srct_silver.build_apac_fixture_universe(store, full=True).rows == 100

        new_day = "2026-07-10"
        new_body = _day_page_bytes(
            [
                _day_row("79901", "日职", "10日18:00", "大阪钢巴", "川崎前锋", "1-0"),
                _day_row("79902", "日职", "10日18:00", "鹿岛鹿角", "浦和红钻", "0-1"),
                _day_row("59901", "英超", "10日20:00", "阿森纳", "切尔西", "2-2"),
            ]
        )
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.DAY_DATASET, new_day, new_body, ext=".htm"
        )
        for sid, fetched in (
            ("79901", "2026-07-10T08:00:00+00:00"),
            ("79902", "2026-07-10T13:00:00+00:00"),
        ):
            store.ingest_raw(
                srct.SRCT_PROVIDER,
                srct.ANALYSIS_DATASET,
                sid,
                _analysis_html_bytes("J_Strict_Ref"),
                ext=".html",
            )
            store._checkpoint().execute(
                "UPDATE raw_artifacts SET fetched_at = ? WHERE dataset = ? AND key = ?",
                (fetched, srct.ANALYSIS_DATASET, sid),
            )
            store._checkpoint().commit()

        read_day_keys: list[str] = []
        orig_read_raw = store.read_raw

        def _counting_read_raw(
            provider: str, dataset: str, key: str, *, ext: str = ""
        ) -> bytes:
            if dataset == srct.DAY_DATASET:
                read_day_keys.append(key)
            return orig_read_raw(provider, dataset, key, ext=ext)

        store.read_raw = _counting_read_raw  # type: ignore[method-assign]
        inc_rep = srct_silver.build_apac_fixture_universe(store, full=False)
        store.read_raw = orig_read_raw  # type: ignore[method-assign]
        assert read_day_keys == [new_day]
        assert inc_rep.rows == 102

        _seed_hundred_apac_days(store_full)
        store_full.ingest_raw(
            srct.SRCT_PROVIDER, srct.DAY_DATASET, new_day, new_body, ext=".htm"
        )
        srct_silver.build_apac_fixture_universe(store_full, full=True)
        assert silver.dataset_digest(
            store.silver_path(srct.SRCT_PROVIDER, srct_silver.APAC_FIXTURE_DATASET)
        ) == silver.dataset_digest(
            store_full.silver_path(srct.SRCT_PROVIDER, srct_silver.APAC_FIXTURE_DATASET)
        )

        srct_deep.build_srct_deep_silver(store)
        corpus_duckdb.build_corpus_duckdb(store)
        assert mat_mod.player_impact_remat_run(settings=settings)["mode"] == "built"
        assert gold.GOLD_VERSION == "gold_features_v5"
        assert "referee_penalties_per_match" not in gold._SCHEMA.names

        with corpus_duckdb.reader(settings) as duck_con:
            assert duck_con is not None
            pre_feat = endogenous_features.query_endogenous_match_features(
                duck_con,
                sid="79901",
                competition="日职联",
                home_team="大阪钢巴",
                away_team="川崎前锋",
                target_kickoff_utc=datetime(2026, 7, 10, 10, 0, tzinfo=UTC),
            )
            assert pre_feat.referee_profile is not None
            assert pre_feat.referee_profile.referee_name == "J_Strict_Ref"
            assert pre_feat.travel_and_rest.away_travel_km is not None

            post_feat = endogenous_features.query_endogenous_match_features(
                duck_con,
                sid="79902",
                competition="日职联",
                home_team="鹿岛鹿角",
                away_team="浦和红钻",
                target_kickoff_utc=datetime(2026, 7, 10, 10, 0, tzinfo=UTC),
            )
            assert post_feat.referee_profile is None

        _assert_o1_isolated_endogenous_view(store)
    finally:
        store_full.close()
        store.close()


def _apac_stats_with_ratings_bytes(
    home_players: list[tuple[str, str, str]],
    away_players: list[tuple[str, str, str]],
    *,
    home_xg: float = 1.9,
    away_xg: float = 0.8,
) -> bytes:
    """Realistic match_stats HTML with confirmed starters, player ratings, and xG."""

    def _side(
        players: list[tuple[str, str, str]], team_id: int, *, star_pid: str
    ) -> dict[str, object]:
        return {
            "teamId": team_id,
            "starters": [
                {
                    "playerId": pid,
                    "playerName": name,
                    "position": pos,
                    "rating": "8.6" if pid == star_pid else "6.8",
                }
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
            "home": _side(home_players, 1001, star_pid=home_players[-1][0]),
            "away": _side(away_players, 1002, star_pid=away_players[-1][0]),
        },
        "events": {"eventList": []},
    }
    encoded = json.dumps(payload, ensure_ascii=False)
    return (
        f"<html><body><script>var jsonData = {encoded};</script></body></html>"
    ).encode()


def _srct_night_test_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
        srct_day_url="https://srct.test/over/{date}.htm",
        srct_odds_url="https://srct.test/odds/{sid}.js",
        srct_odds_referer="https://srct.test/oddslist/{sid}.htm",
        srct_asianodds_url="https://srct.test/asian/{sid}",
        srct_overdown_url="https://srct.test/overdown/{sid}",
        srct_detail_url="https://srct.test/detail/{sid}cn.htm",
        srct_fetch_legacy_detail=True,
        srct_analysis_url="https://srct.test/analysis/{sid}cn.htm",
        srct_stats_url="https://srct.test/shijian/{sid}.htm",
    )


def _euro_mock_payloads() -> dict[str, bytes]:
    return {
        "odds": (
            'var matchname_cn="英超";var ScheduleID=5001;'
            'game=Array("1129|1|Book|3.2|3.4|2.1|27|26|47|88|'
            '2.9|3.1|2.2|30|27|43|88|0.85|0.85|0.93|2026,09-1,18,10,28,00|");\n'
            "gameDetail=Array();\n"
        ).encode(),
        "asian": (
            "<html><head><title>甲VS乙-亚指指数-新球体育</title></head>"
            "<body><table></table></body></html>"
        ).encode(),
        "overdown": (
            "<html><head><title>甲VS乙-大小指数-新球体育</title></head>"
            "<body><table></table></body></html>"
        ).encode(),
        "detail": (
            "<html><head><title>甲VS乙-现场分析-新球体育</title></head>"
            "<body></body></html>"
        ).encode(),
    }


def _build_ex_r7_transport(
    seen: list[str],
    day_pages: dict[str, bytes],
    kawasaki: list[tuple[str, str, str]],
    urawa: list[tuple[str, str, str]],
) -> object:
    import httpx

    euro = _euro_mock_payloads()
    route_payloads: tuple[tuple[str, bytes], ...] = (
        ("/odds/", euro["odds"]),
        ("/asian/", euro["asian"]),
        ("/overdown/", euro["overdown"]),
        ("/detail/", euro["detail"]),
        ("/shijian/", _apac_stats_with_ratings_bytes(kawasaki, urawa)),
        ("/analysis/", _analysis_html_bytes("J_Ref_Sato")),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if path.startswith("/over/"):
            ymd = path.removeprefix("/over/").removesuffix(".htm")
            iso = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
            body = day_pages.get(iso)
            return (
                httpx.Response(200, content=body)
                if body is not None
                else httpx.Response(404, text="missing day")
            )
        for prefix, payload in route_payloads:
            if path.startswith(prefix):
                return httpx.Response(200, content=payload)
        return httpx.Response(500, text=f"unexpected route {path}")

    return httpx.Client(transport=httpx.MockTransport(handler))


def _assert_ex_r7_morning_player_impact_and_endogenous(
    settings: Settings,
    store: CorpusStore,
    kawasaki: list[tuple[str, str, str]],
    urawa: list[tuple[str, str, str]],
    apac_sids: set[str],
) -> None:
    from goalx_backend import db
    from goalx_backend.tasks import materialize as mat_mod

    remat_rep = srct_remat.run_remat(store, full=True)
    assert not remat_rep.degraded
    deep_rep = srct_deep.build_srct_deep_silver(store)
    assert deep_rep.lineups_rows >= 3 * 22
    corpus_duckdb.build_corpus_duckdb(store)
    pi_payload = mat_mod.player_impact_remat_run(settings=settings)
    assert pi_payload["mode"] == "built"

    target_ko = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
    salestop = target_ko - timedelta(minutes=30)
    cutoff = salestop - timedelta(minutes=10)
    cat_conn = db.connect(settings.db_path)
    try:
        full_sheet = _to_news_sheet(
            "川崎前锋",
            "浦和红钻",
            kawasaki,
            urawa,
            target_ko,
            received_utc=cutoff - timedelta(minutes=5),
        )
        full_delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            full_sheet,
            cutoff,
            effective_salestop_utc=salestop,
        )
        assert full_delta is not None
        assert full_delta.home_baseline_count == 11
        assert full_delta.away_baseline_count == 11
        assert full_delta.rookie_or_unknown_prior is False

        missing_star_xi = [*kawasaki[:-1], ("K_ROOKIE", "K_Rookie", "FW")]
        depleted_sheet = _to_news_sheet(
            "川崎前锋",
            "浦和红钻",
            missing_star_xi,
            urawa,
            target_ko,
            received_utc=cutoff - timedelta(minutes=5),
        )
        depleted_delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            depleted_sheet,
            cutoff,
            effective_salestop_utc=salestop,
        )
        assert depleted_delta is not None
        assert depleted_delta.home_baseline_count == 11
        assert depleted_delta.away_baseline_count == 11
        assert depleted_delta.home_delta != 0.0

        with corpus_duckdb.reader(settings) as duck_con:
            assert duck_con is not None
            endo_rows = {
                str(r[0])
                for r in duck_con.execute(
                    "SELECT sid FROM endogenous_match_features"
                ).fetchall()
            }
            assert apac_sids <= endo_rows
    finally:
        cat_conn.close()


def _seed_archived_euro_done_days(
    store: CorpusStore,
    day_pages: dict[str, bytes],
    archived_days: tuple[str, ...],
) -> None:
    for archived_day in archived_days:
        raw_ref = store.ingest_raw(
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            archived_day,
            day_pages[archived_day],
            ext=".htm",
        )
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            [
                srct._bronze_row(
                    archived_day,
                    srct.DAY_DATASET,
                    raw_ref.sha256,
                    f"{archived_day}T15:00:00+00:00",
                    srct._day_payload(day_pages[archived_day]),
                )
            ],
        )
        store.set_day_status(archived_day, "done")


def _assert_ex_r7_wire_and_bronze_isolation(
    store: CorpusStore,
    seen: list[str],
    *,
    e1_sid: str,
    apac_sids: tuple[str, ...],
    excluded_tokens: tuple[str, ...],
) -> None:
    for prefix in ("/odds/", "/asian/", "/overdown/", "/detail/"):
        assert any(p.startswith(f"{prefix}{e1_sid}") for p in seen), prefix
    day_bronze_rows = store.read_bronze(srct.SRCT_PROVIDER, srct.DAY_DATASET)
    euro_bronze_sids = {
        str(m["sid"])
        for r in day_bronze_rows
        for m in r["payload"]["matches"]  # type: ignore[index]
    }
    assert euro_bronze_sids == {e1_sid}
    assert len(leagues.CORPUS_SCOPE_LEAGUES) == 15
    assert len(leagues.LEAGUE_TO_FD) == 11

    for apac_sid in apac_sids:
        assert sorted(p for p in seen if apac_sid in p) == [
            f"/analysis/{apac_sid}cn.htm",
            f"/shijian/{apac_sid}.htm",
        ]
        assert store.has(srct.SRCT_PROVIDER, srct.STATS_DATASET, apac_sid)
        assert store.has(srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET, apac_sid)
    for ds in (srct.STATS_DATASET, srct.ANALYSIS_DATASET):
        bronze_sids = {str(r["sid"]) for r in store.read_bronze(srct.SRCT_PROVIDER, ds)}
        assert bronze_sids.isdisjoint(set(apac_sids))

    for tok in excluded_tokens:
        assert not [p for p in seen if tok in p], tok


def test_ex_r7_mixed_day_120d_apac_two_page_backfill_and_90d_player_impact(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Ex-R7 #1 + adjacent boundary + invariants: 120d two-page backfill -> 90d base."""
    from datetime import date as dt_date

    import httpx

    from goalx_backend import db
    from goalx_backend.data.ingest import srct_night
    from goalx_backend.rate_limit import (
        PRIORITY_BACKFILL,
        PriorityTokenBucket,
        RateSpec,
    )

    monkeypatch.setattr(srct, "_REQUEST_WINDOW", RateSpec.per_minute(10**6))  # type: ignore[attr-defined]
    settings = _srct_night_test_settings(tmp_path)
    with db.connect(settings.db_path) as conn0:
        db.migrate(conn0)

    run_today = dt_date(2026, 9, 24)
    # In-window days: 10d ago, 11d ago, and exact 120d boundary (2026-05-27).
    day_10d = (run_today - timedelta(days=10)).isoformat()  # 2026-09-14
    day_11d = (run_today - timedelta(days=11)).isoformat()  # 2026-09-13
    day_120d = (run_today - timedelta(days=120)).isoformat()  # 2026-05-27
    # Out-of-window adjacent boundaries: 121d ago (2026-05-26) and 3 years ago.
    day_121d = (run_today - timedelta(days=121)).isoformat()  # 2026-05-26
    day_3yr = "2023-09-24"

    e1_sid = "5101"
    a1_sid, a2_sid, a3_sid = "8201", "8202", "8203"
    x1_sid = "9201"
    a_121d_sid, a_3yr_sid = "8121", "8099"

    kawasaki = _squad("K")
    urawa = _squad("U")
    day_pages: dict[str, bytes] = {
        day_10d: _day_page_bytes(
            [
                _day_row(e1_sid, "英超", "14日20:00", "阿森纳", "切尔西", "2-1"),
                _day_row(a1_sid, "日职", "14日18:00", "川崎前锋", "浦和红钻", "3-0"),
                _day_row(x1_sid, "泰超", "14日19:00", "武里南联", "曼谷联", "1-1"),
            ]
        ),
        day_11d: _day_page_bytes(
            [
                _day_row(a2_sid, "日职", "13日18:00", "浦和红钻", "川崎前锋", "0-2"),
            ]
        ),
        day_120d: _day_page_bytes(
            [
                _day_row(a3_sid, "日职", "27日18:00", "川崎前锋", "浦和红钻", "2-1"),
            ]
        ),
        day_121d: _day_page_bytes(
            [
                _day_row(
                    a_121d_sid, "日职", "26日18:00", "川崎前锋", "浦和红钻", "1-0"
                ),
            ]
        ),
        day_3yr: _day_page_bytes(
            [
                _day_row(a_3yr_sid, "日职", "24日18:00", "川崎前锋", "浦和红钻", "2-2"),
            ]
        ),
    }

    store = CorpusStore(settings.corpus_root)
    seen: list[str] = []
    fake_now = [0.0]

    def _advancing_sleep(sec: float) -> None:
        fake_now[0] += max(sec, 0.0)

    bucket = PriorityTokenBucket(
        rate_per_minute=30.0,
        capacity=1.0,
        clock=lambda: fake_now[0],
        sleeper=_advancing_sleep,
    )
    try:
        # Seed archived historical days (120d, 121d, 3yr) as already done for Euro,
        # while day_11d and day_10d are pending inside the current season window.
        _seed_archived_euro_done_days(store, day_pages, (day_120d, day_121d, day_3yr))

        test_seasons = (
            srct_night.SeasonWindow("2026/27", day_11d, day_10d),
            srct_night.SeasonWindow("2025/26", day_121d, day_120d),
            srct_night.SeasonWindow("2023/24", day_3yr, day_3yr),
        )
        client = cast(
            "httpx.Client",
            _build_ex_r7_transport(seen, day_pages, kawasaki, urawa),
        )
        with client:
            summary = srct_night.run_night(
                store,
                settings,
                client,
                today=run_today,
                now_fn=lambda: datetime(2026, 9, 24, 2, 0, 0),
                sleeper=_advancing_sleep,
                jitter=(0.1, 0.2),
                seasons=test_seasons,
                jc_phase=False,
                apac_lookback_days=120,
                priority_bucket=bucket,
            )

        assert summary.stop_reason == "completed"
        assert summary.apac_sids_seen == 3
        assert summary.apac_raw_new == 6

        _assert_ex_r7_wire_and_bronze_isolation(
            store,
            seen,
            e1_sid=e1_sid,
            apac_sids=(a1_sid, a2_sid, a3_sid),
            excluded_tokens=(
                x1_sid,
                a_121d_sid,
                a_3yr_sid,
                day_121d.replace("-", ""),
                day_3yr.replace("-", ""),
            ),
        )

        # 4. Invariant: 100% of external HTTP requests passed through 30/min bucket!
        granted = bucket.stats()["granted"]
        assert isinstance(granted, dict)
        assert granted.get(PRIORITY_BACKFILL) == len(seen)

        # 5. Next-morning 08:05 pipeline materializes real 90d player-impact baseline!
        _assert_ex_r7_morning_player_impact_and_endogenous(
            settings, store, kawasaki, urawa, {a1_sid, a2_sid, a3_sid}
        )
    finally:
        store.close()


def test_ex_r7_night_budget_ceiling_graceful_stop_and_idempotent_resume(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Ex-R7 #2: budget allowing exact 2 wire requests stops at A1; night 2 resumes."""
    from datetime import date as dt_date

    import httpx

    from goalx_backend.data.ingest import srct_night
    from goalx_backend.rate_limit import RateSpec

    monkeypatch.setattr(srct, "_REQUEST_WINDOW", RateSpec.per_minute(10**6))  # type: ignore[attr-defined]
    settings = _srct_night_test_settings(tmp_path)
    run_today = dt_date(2026, 9, 24)
    day_str = "2026-09-14"
    kawasaki = _squad("K")
    urawa = _squad("U")
    day_body = _day_page_bytes(
        [
            _day_row("8301", "日职", "14日18:00", "川崎前锋", "浦和红钻", "2-0"),
            _day_row("8302", "日职", "14日18:30", "大阪钢巴", "鹿岛鹿角", "1-1"),
            _day_row("8303", "日职", "14日19:00", "横滨水手", "神户胜利船", "3-2"),
        ]
    )

    store = CorpusStore(settings.corpus_root)
    seen: list[str] = []
    try:
        raw_ref = store.ingest_raw(
            srct.SRCT_PROVIDER, srct.DAY_DATASET, day_str, day_body, ext=".htm"
        )
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            [
                srct._bronze_row(
                    day_str,
                    srct.DAY_DATASET,
                    raw_ref.sha256,
                    f"{day_str}T15:00:00+00:00",
                    srct._day_payload(day_body),
                )
            ],
        )
        store.set_day_status(day_str, "done")
        seasons = (srct_night.SeasonWindow("2026/27", day_str, day_str),)

        # Night 1: request_cap=3 permits exact 2 wire requests (8301 stats + analysis),
        # stopping cleanly on the 3rd charge without sending any 3rd HTTP request!
        client1 = cast(
            "httpx.Client",
            _build_ex_r7_transport(seen, {day_str: day_body}, kawasaki, urawa),
        )
        with client1:
            night1 = srct_night.run_night(
                store,
                settings,
                client1,
                today=run_today,
                now_fn=lambda: datetime(2026, 9, 24, 2, 0, 0),
                sleeper=lambda _s: None,
                jitter=None,
                request_cap=3,
                seasons=seasons,
                jc_phase=False,
                apac_lookback_days=120,
            )
        assert night1.stop_reason == "budget"
        assert night1.apac_raw_new == 2
        assert seen == ["/shijian/8301.htm", "/analysis/8301cn.htm"]
        assert not store.has(srct.SRCT_PROVIDER, srct.STATS_DATASET, "8302")

        a1_stats_path = store.raw_path(
            srct.SRCT_PROVIDER, srct.STATS_DATASET, "8301", ext=".html"
        )
        a1_analysis_path = store.raw_path(
            srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET, "8301", ext=".html"
        )
        a1_mtimes_before = (
            a1_stats_path.stat().st_mtime_ns,
            a1_analysis_path.stat().st_mtime_ns,
        )

        # Night 2: restored budget -> 0 duplicate requests or overwrites for 8301,
        # fetches only 8302..8303 remaining 4 pages.
        seen.clear()
        client2 = cast(
            "httpx.Client",
            _build_ex_r7_transport(seen, {day_str: day_body}, kawasaki, urawa),
        )
        with client2:
            night2 = srct_night.run_night(
                store,
                settings,
                client2,
                today=run_today,
                now_fn=lambda: datetime(2026, 9, 24, 2, 0, 0),
                sleeper=lambda _s: None,
                jitter=None,
                request_cap=100,
                seasons=seasons,
                jc_phase=False,
                apac_lookback_days=120,
            )
        assert night2.stop_reason == "completed"
        assert night2.apac_raw_new == 4
        assert seen == [
            "/shijian/8302.htm",
            "/analysis/8302cn.htm",
            "/shijian/8303.htm",
            "/analysis/8303cn.htm",
        ]
        assert (
            a1_stats_path.stat().st_mtime_ns,
            a1_analysis_path.stat().st_mtime_ns,
        ) == a1_mtimes_before

        # Night 3: all A1..A3 cached -> 0 wire requests!
        seen.clear()
        client3 = cast(
            "httpx.Client",
            _build_ex_r7_transport(seen, {day_str: day_body}, kawasaki, urawa),
        )
        with client3:
            night3 = srct_night.run_night(
                store,
                settings,
                client3,
                today=run_today,
                now_fn=lambda: datetime(2026, 9, 24, 2, 0, 0),
                sleeper=lambda _s: None,
                jitter=None,
                request_cap=100,
                seasons=seasons,
                jc_phase=False,
                apac_lookback_days=120,
            )
        assert night3.stop_reason == "completed"
        assert night3.requests == 0
        assert seen == []
    finally:
        store.close()
