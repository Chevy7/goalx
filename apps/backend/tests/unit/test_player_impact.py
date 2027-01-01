"""Tests for Ticket 07: srct_player_impact and M4 lineup delta (Ex-V4-6)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from goalx_backend import db as db_mod
from goalx_backend import storage_schemas as schemas
from goalx_backend.data import news, player_impact
from goalx_backend.data.ingest import team_news
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.evaluation.challenge import Key, Trial
from goalx_backend.evaluation.offset import attach_player_impact
from goalx_backend.evaluation.offset import sample as offset_sample
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.modelling.strength import (
    Club,
    Completed,
    Environment,
    Fixture,
    fit,
)
from goalx_backend.storage_layout import StorageLayout

BASE = datetime(2026, 8, 1, 10, 0, tzinfo=UTC)


def _create_deep_silver_duck() -> duckdb.DuckDBPyConnection:
    """Create an in-memory DuckDB with ONLY zero-odds Source T deep Silver views."""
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
            away_goals SMALLINT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_lineups_deep (
            sid VARCHAR,
            side VARCHAR,
            team_id VARCHAR,
            formation VARCHAR,
            is_starter BOOLEAN,
            position VARCHAR,
            is_predicted BOOLEAN,
            player_id VARCHAR,
            player_name VARCHAR,
            age SMALLINT,
            expected_value DOUBLE,
            site_x DOUBLE,
            site_y DOUBLE,
            fetched_at VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_match_events (
            sid VARCHAR,
            event_idx INTEGER,
            minute SMALLINT,
            injury_minute SMALLINT,
            side VARCHAR,
            kind VARCHAR,
            player_id VARCHAR,
            player_name VARCHAR,
            detail_json VARCHAR,
            fetched_at VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_player_ratings (
            sid VARCHAR,
            side VARCHAR,
            player_id VARCHAR,
            player_name VARCHAR,
            rating DOUBLE,
            minutes SMALLINT,
            metrics_json VARCHAR,
            fetched_at VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE srct_half_stats (
            sid VARCHAR,
            period VARCHAR,
            has_xg BOOLEAN,
            home_xg DOUBLE,
            away_xg DOUBLE,
            home_npxg DOUBLE,
            away_npxg DOUBLE,
            home_red_minutes SMALLINT,
            away_red_minutes SMALLINT
        )
        """
    )
    return con


def _seed_team_lineup(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    side: str,
    team_id: str,
    starters: Sequence[tuple[str, str]],
    subs: Sequence[tuple[str, str]] = (),
) -> None:
    for pid, pos in starters:
        con.execute(
            "INSERT INTO srct_lineups_deep VALUES "
            "(?, ?, ?, '4-3-3', TRUE, ?, FALSE, ?, ?, 25, NULL, NULL, NULL, ?)",
            [sid, side, team_id, pos, pid, f"P{pid}", BASE.isoformat()],
        )
    for pid, pos in subs:
        con.execute(
            "INSERT INTO srct_lineups_deep VALUES "
            "(?, ?, ?, '4-3-3', FALSE, ?, FALSE, ?, ?, 20, NULL, NULL, NULL, ?)",
            [sid, side, team_id, pos, pid, f"P{pid}", BASE.isoformat()],
        )


def _home_xi() -> list[tuple[str, str]]:
    return [("101", "GK")] + [
        (str(102 + i), "DF" if i < 4 else "MF" if i < 7 else "FW") for i in range(10)
    ]


def _away_xi() -> list[tuple[str, str]]:
    return [("201", "GK")] + [
        (str(202 + i), "DF" if i < 4 else "MF" if i < 7 else "FW") for i in range(10)
    ]


def _seed_match(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    kickoff_bj_str: str,
    home: str,
    away: str,
    hg: int,
    ag: int,
    home_npxg: float,
    away_npxg: float,
    *,
    home_red_min: int = 0,
    away_red_min: int = 0,
    home_subs: Sequence[tuple[str, str]] = (),
    events: Sequence[tuple[int, str, str, str, dict[str, object]]] = (),
) -> None:
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, '日职', ?::TIMESTAMP, ?, ?, ?, ?)",
        [sid, kickoff_bj_str, home, away, hg, ag],
    )
    con.execute(
        "INSERT INTO srct_half_stats VALUES (?, 'full', TRUE, ?, ?, ?, ?, ?, ?)",
        [sid, home_npxg, away_npxg, home_npxg, away_npxg, home_red_min, away_red_min],
    )
    _seed_team_lineup(con, sid, "home", "10", _home_xi(), home_subs)
    _seed_team_lineup(con, sid, "away", "20", _away_xi())
    for idx, (minute, side, kind, on_pid, detail) in enumerate(events):
        con.execute(
            "INSERT INTO srct_match_events VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
            [
                sid,
                idx,
                minute,
                side,
                kind,
                on_pid,
                f"P{on_pid}",
                json.dumps(detail),
                BASE.isoformat(),
            ],
        )


def _open_catalog(tmp_path: Path):
    layout = StorageLayout(state_root=tmp_path / "state")
    schemas.init_storage_v2(layout)
    return db_mod.connect_catalog(layout.catalog_db_path)


def _make_native_srct_sheet(
    sid: str,
    home_pids: list[str],
    away_pids: list[str],
    kickoff: datetime,
    received: datetime,
    readable_at: datetime,
    *,
    home_team: str = "川崎前锋",
    away_team: str = "大阪樱花",
) -> news.Sheet:
    players = []
    for side, team, pids in (
        ("home", home_team, home_pids),
        ("away", away_team, away_pids),
    ):
        for idx, pid in enumerate(pids):
            players.append(
                news.Player(
                    team=team,
                    name=f"P{pid}",
                    side=side,
                    role="GK" if idx == 0 else "FW",
                    raw_id=pid,
                    stable_id=f"srct:{pid}",
                )
            )
    return news.Sheet(
        sid=sid,
        source="srct",
        received=received,
        kickoff=kickoff,
        digest="a" * 64,
        official=True,
        players=tuple(players),
        readable_at=readable_at,
    )


def _native_payload() -> dict[str, object]:
    return {
        "official": True,
        "lineups": [
            {
                "team_id": "川崎前锋",
                "side": "home",
                "is_starter": True,
                "player_id": pid,
                "player_name": f"H{pid}",
                "position": "GK" if i == 0 else "MF",
            }
            for i, (pid, _) in enumerate(_home_xi())
        ]
        + [
            {
                "team_id": "大阪樱花",
                "side": "away",
                "is_starter": True,
                "player_id": pid,
                "player_name": f"A{pid}",
                "position": "GK" if i == 0 else "MF",
            }
            for i, (pid, _) in enumerate(_away_xi())
        ],
        "injuries": [],
    }


def test_catalog_registers_strict_srct_player_impact_without_version_bump(
    tmp_path: Path,
) -> None:
    """Table is STRICT in catalog and matches v2 schema versions."""
    assert schemas.WORKSTATION_SCHEMA_VERSION == 2
    assert schemas.REFERENCE_SCHEMA_VERSION == 2
    assert schemas.CATALOG_SCHEMA_VERSION == 2
    assert "srct_player_impact" in schemas.DOMAIN_TABLES["catalog"]

    cat_conn = _open_catalog(tmp_path)
    try:
        cat_conn.execute("DROP TABLE srct_player_impact")
        cat_conn.execute("PRAGMA user_version = 1")
        cat_conn.commit()
        assert schemas.migrate_catalog(cat_conn) == 2
        assert schemas.verify_strict_tables(cat_conn) == []
        tbls = {
            str(r[0])
            for r in cat_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        idxs = {
            str(r[0])
            for r in cat_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "srct_player_impact" in tbls
        assert "idx_srct_player_impact_player_kickoff" in idxs
        assert "idx_srct_player_impact_team_kickoff" in idxs
    finally:
        cat_conn.close()


def test_sub_offplayer_minutes_pit_and_zero_odds_materialization(
    tmp_path: Path,
) -> None:
    """Sub events parse offPlayer.id; future matches never leak backward."""
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    try:
        sub_detail = {
            "kind": 1,
            "minute": 60,
            "changePlayer": {
                "onPlayer": {"id": 199, "name": "Youngster"},
                "offPlayer": {"id": 111, "name": "StarAttacker"},
            },
        }
        _seed_match(
            duck_con,
            "m1",
            "2026-08-01 18:00:00",
            "川崎前锋",
            "大阪樱花",
            3,
            0,
            2.8,
            0.6,
            home_subs=[("199", "FW")],
            events=[(60, "home", "sub", "199", sub_detail)],
        )
        res1 = player_impact.materialize_player_impact(duck_con, cat_conn)
        assert res1.matches_processed == 1
        assert res1.rows_written == 23

        m1_rows = {
            str(r["player_id"]): r
            for r in cat_conn.execute(
                "SELECT * FROM srct_player_impact WHERE sid = 'm1'"
            ).fetchall()
        }
        assert int(m1_rows["111"]["minutes_played"]) == 60
        assert int(m1_rows["111"]["started"]) == 1
        assert int(m1_rows["199"]["minutes_played"]) == 30
        assert int(m1_rows["199"]["started"]) == 0
        assert int(m1_rows["111"]["rookie_or_unknown_prior"]) == 1
        assert int(m1_rows["111"]["rolling_90d_minutes"]) == 0

        snap_m1 = [
            tuple(r)
            for r in cat_conn.execute(
                "SELECT sid, player_id, minutes_played, impact_score, "
                "rolling_90d_minutes, rookie_or_unknown_prior "
                "FROM srct_player_impact WHERE sid = 'm1' ORDER BY player_id"
            ).fetchall()
        ]
        _seed_match(
            duck_con,
            "m2",
            "2026-08-08 18:00:00",
            "川崎前锋",
            "大阪樱花",
            5,
            0,
            4.2,
            0.2,
        )
        player_impact.materialize_player_impact(duck_con, cat_conn)
        snap_m1_after = [
            tuple(r)
            for r in cat_conn.execute(
                "SELECT sid, player_id, minutes_played, impact_score, "
                "rolling_90d_minutes, rookie_or_unknown_prior "
                "FROM srct_player_impact WHERE sid = 'm1' ORDER BY player_id"
            ).fetchall()
        ]
        assert snap_m1_after == snap_m1

        m2_star = cat_conn.execute(
            "SELECT * FROM srct_player_impact WHERE sid = 'm2' AND player_id = '111'"
        ).fetchone()
        assert int(m2_star["rolling_90d_minutes"]) == 60
        assert float(m2_star["impact_score"]) > 0.0
    finally:
        duck_con.close()
        cat_conn.close()


def test_apac_native_srct_identity_opt_in() -> None:
    """Native srct:{pid} identity works for APAC leagues only when opted in."""
    ko = datetime(2026, 8, 29, 10, 0, tzinfo=UTC)
    ctx = team_news.Context(
        sid="m4",
        kickoff=ko,
        received=ko - timedelta(minutes=55),
        digest="b" * 64,
        source="srct",
    )
    payload = _native_payload()
    assert not team_news.normalize(ctx, payload, {}).confirmed
    native_sheet = team_news.normalize(ctx, payload, {}, allow_srct_native=True)
    assert native_sheet.confirmed
    assert all(
        p.stable_id and p.stable_id.startswith("srct:") for p in native_sheet.players
    )


def test_m4_replacement_delta_rookie_flag_and_salestop_mask(tmp_path: Path) -> None:
    """Ex-V4-6: star loss delta, rookie uncertainty flag, and SaleStop+1m mask."""
    ko = datetime(2026, 8, 29, 10, 0, tzinfo=UTC)
    salestop = ko - timedelta(minutes=30)
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    try:
        for idx, day in enumerate((1, 8, 15)):
            _seed_match(
                duck_con,
                f"hist-{idx}",
                f"2026-08-{day:02d} 18:00:00",
                "川崎前锋",
                "大阪樱花",
                3,
                0,
                3.0,
                0.4,
            )
        player_impact.materialize_player_impact(duck_con, cat_conn)

        home_pids_missing_star = [pid for pid, _ in _home_xi()[:-1]] + ["999"]
        away_pids = [pid for pid, _ in _away_xi()]
        sheet_ok = _make_native_srct_sheet(
            "m4",
            home_pids_missing_star,
            away_pids,
            ko,
            received=ko - timedelta(minutes=55),
            readable_at=ko - timedelta(minutes=50),
        )
        delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet_ok,
            cutoff_utc=ko - timedelta(minutes=45),
            effective_salestop_utc=salestop,
        )
        assert delta is not None
        assert delta.home_delta < 0.0
        assert delta.home_rookie_or_unknown is True
        assert delta.rookie_or_unknown_prior is True
        assert "999" in delta.unknown_player_ids
        assert "111" in delta.home_missing_regular_ids
        assert delta.home_uncertainty > delta.away_uncertainty

        sheet_late = _make_native_srct_sheet(
            "m4",
            home_pids_missing_star,
            away_pids,
            ko,
            received=salestop + timedelta(seconds=30),
            readable_at=salestop + timedelta(minutes=1),
        )
        assert (
            player_impact.query_lineup_replacement_delta(
                cat_conn,
                sheet_late,
                cutoff_utc=ko - timedelta(minutes=5),
                effective_salestop_utc=salestop,
            )
            is None
        )

        # Verify evaluation.offset.attach_player_impact wires delta and masks late XI.
        envs = {"J1": Environment(tempo=1.35, drift=0.01)}
        h_club = Club(team="川崎前锋", division="J1")
        a_club = Club(team="大阪樱花", division="J1")
        past = Fixture(
            sid="past",
            home=h_club,
            away=a_club,
            league="J1",
            season="2026",
            kickoff=ko - timedelta(days=7),
        )
        model = fit(
            [Completed(game=past, goals=(2, 1), released=ko - timedelta(days=6))],
            envs,
            ko - timedelta(days=5),
        )
        target = Fixture(
            sid="m4", home=h_club, away=a_club, league="J1", season="2026", kickoff=ko
        )
        cut_ok = ko - timedelta(minutes=45)
        k_ok = Key("m4", "v1", cut_ok, "had", None, "dc", "v", EvidenceGrade.STRICT)
        s_ok = attach_player_impact(
            offset_sample(
                Trial(k_ok, cut_ok, ko + timedelta(hours=3)),
                ScoreMatrix.from_lambdas(1.6, 1.1),
                model,
                target,
                0,
            ),
            sheet_ok,
            cat_conn,
            effective_salestop=salestop,
        )
        assert s_ok.lineup_delta is not None
        assert s_ok.news_delta is not None
        assert s_ok.news_delta[0] < 0.0

        cut_late = ko - timedelta(minutes=5)
        k_late = Key("m4", "v1", cut_late, "had", None, "dc", "v", EvidenceGrade.STRICT)
        s_late = attach_player_impact(
            offset_sample(
                Trial(k_late, cut_late, ko + timedelta(hours=3)),
                ScoreMatrix.from_lambdas(1.6, 1.1),
                model,
                target,
                0,
            ),
            sheet_late,
            cat_conn,
            effective_salestop=salestop,
        )
        assert s_late.lineup_delta is None
        assert s_late.news_delta is None
    finally:
        duck_con.close()
        cat_conn.close()


def test_query_lineup_replacement_delta_enforces_120m_completion_buffer(
    tmp_path: Path,
) -> None:
    """In-progress match kicking off at cut-30m must not leak into features."""
    ko = datetime(2026, 8, 29, 10, 0, tzinfo=UTC)
    cut = ko - timedelta(minutes=45)
    salestop = ko - timedelta(minutes=30)
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    try:
        for idx, day in enumerate((1, 8, 15)):
            _seed_match(
                duck_con,
                f"hist-{idx}",
                f"2026-08-{day:02d} 18:00:00",
                "川崎前锋",
                "大阪樱花",
                3,
                0,
                3.0,
                0.4,
            )
        player_impact.materialize_player_impact(duck_con, cat_conn)

        home_pids_missing_star = [pid for pid, _ in _home_xi()[:-1]] + ["999"]
        away_pids = [pid for pid, _ in _away_xi()]
        sheet = _make_native_srct_sheet(
            "m-buf",
            home_pids_missing_star,
            away_pids,
            ko,
            received=ko - timedelta(minutes=55),
            readable_at=ko - timedelta(minutes=50),
        )
        baseline = player_impact.query_lineup_replacement_delta(
            cat_conn, sheet, cutoff_utc=cut, effective_salestop_utc=salestop
        )
        assert baseline is not None

        # Sentinel match kicked off at cut - 30m (still in progress at cut!)
        sentinel_ko = cut - timedelta(minutes=30)
        cat_conn.execute(
            """
            INSERT INTO srct_player_impact (
                sid, player_id, team_name, side, position, kickoff_utc,
                minutes_played, started, on_pitch_net_npxg_per90,
                on_pitch_net_goals_per90, rolling_90d_matches,
                rolling_90d_minutes, rolling_90d_starter_minutes,
                rolling_90d_starter_share, impact_score, impact_uncertainty,
                rookie_or_unknown_prior, red_minutes_exposed,
                source_version, materialized_at
            ) VALUES (
                'sentinel-30m', '999', '川崎前锋', 'home', 'FW', ?,
                90, 1, 99.0, 99.0, 0, 0, 0, 0.0, 0.0, 0.45, 1, 0,
                'srct_player_impact_v1', ?
            )
            """,
            (sentinel_ko.isoformat(), cut.isoformat()),
        )
        cat_conn.commit()

        after_sentinel = player_impact.query_lineup_replacement_delta(
            cat_conn, sheet, cutoff_utc=cut, effective_salestop_utc=salestop
        )
        assert after_sentinel == baseline

        # Completed match kicking off at cut - 121m IS visible.
        completed_ko = cut - timedelta(minutes=121)
        cat_conn.execute(
            """
            INSERT INTO srct_player_impact (
                sid, player_id, team_name, side, position, kickoff_utc,
                minutes_played, started, on_pitch_net_npxg_per90,
                on_pitch_net_goals_per90, rolling_90d_matches,
                rolling_90d_minutes, rolling_90d_starter_minutes,
                rolling_90d_starter_share, impact_score, impact_uncertainty,
                rookie_or_unknown_prior, red_minutes_exposed,
                source_version, materialized_at
            ) VALUES (
                'completed-121m', '999', '川崎前锋', 'home', 'FW', ?,
                90, 1, 5.0, 5.0, 0, 0, 0, 0.0, 0.0, 0.45, 1, 0,
                'srct_player_impact_v1', ?
            )
            """,
            (completed_ko.isoformat(), cut.isoformat()),
        )
        cat_conn.commit()

        after_completed = player_impact.query_lineup_replacement_delta(
            cat_conn, sheet, cutoff_utc=cut, effective_salestop_utc=salestop
        )
        assert after_completed is not None
        assert after_completed.home_delta > baseline.home_delta
    finally:
        duck_con.close()
        cat_conn.close()
