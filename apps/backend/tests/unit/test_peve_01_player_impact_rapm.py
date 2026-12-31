"""Tests for PEVE Ticket 01: opponent-adjusted stint-RAPM and positional priors."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from goalx_backend import db as db_mod
from goalx_backend import storage_schemas as schemas
from goalx_backend.data import news, player_impact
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


def _open_catalog(tmp_path: Path) -> sqlite3.Connection:
    layout = StorageLayout(state_root=tmp_path / "state")
    schemas.init_storage_v2(layout)
    return db_mod.connect_catalog(layout.catalog_db_path)


def _standard_xi(prefix: str) -> list[tuple[str, str]]:
    return [
        (f"{prefix}_gk1", "GK"),
        (f"{prefix}_d1", "DF"),
        (f"{prefix}_d2", "DF"),
        (f"{prefix}_d3", "DF"),
        (f"{prefix}_d4", "DF"),
        (f"{prefix}_m1", "MF"),
        (f"{prefix}_m2", "MF"),
        (f"{prefix}_m3", "MF"),
        (f"{prefix}_f1", "FW"),
        (f"{prefix}_f2", "FW"),
        (f"{prefix}_f3", "FW"),
    ]


def _seed_lineup(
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
            [sid, side, team_id, pos, pid, f"P_{pid}", BASE.isoformat()],
        )
    for pid, pos in subs:
        con.execute(
            "INSERT INTO srct_lineups_deep VALUES "
            "(?, ?, ?, '4-3-3', FALSE, ?, FALSE, ?, ?, 20, NULL, NULL, NULL, ?)",
            [sid, side, team_id, pos, pid, f"P_{pid}", BASE.isoformat()],
        )


def _seed_match(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    kickoff_bj: str,
    home: str,
    away: str,
    home_xi: Sequence[tuple[str, str]],
    away_xi: Sequence[tuple[str, str]],
    hg: int,
    ag: int,
    home_npxg: float,
    away_npxg: float,
    *,
    league: str = "J1",
    home_subs: Sequence[tuple[str, str]] = (),
    away_subs: Sequence[tuple[str, str]] = (),
    events: Sequence[tuple[int, str, str, str, dict[str, object]]] = (),
) -> None:
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, ?, ?::TIMESTAMP, ?, ?, ?, ?)",
        [sid, league, kickoff_bj, home, away, hg, ag],
    )
    con.execute(
        "INSERT INTO srct_half_stats VALUES (?, 'full', TRUE, ?, ?, ?, ?, 0, 0)",
        [sid, home_npxg, away_npxg, home_npxg, away_npxg],
    )
    _seed_lineup(con, sid, "home", home, home_xi, home_subs)
    _seed_lineup(con, sid, "away", away, away_xi, away_subs)
    for idx, (minute, side, kind, pid, detail) in enumerate(events):
        con.execute(
            "INSERT INTO srct_match_events VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
            [
                sid,
                idx,
                minute,
                side,
                kind,
                pid,
                f"P_{pid}",
                json.dumps(detail),
                BASE.isoformat(),
            ],
        )


def _make_sheet(
    sid: str,
    home_team: str,
    away_team: str,
    home_xi: Sequence[tuple[str, str]],
    away_xi: Sequence[tuple[str, str]],
    kickoff: datetime,
    received: datetime,
    readable_at: datetime,
) -> news.Sheet:
    players: list[news.Player] = []
    for side, team, xi in (
        ("home", home_team, home_xi),
        ("away", away_team, away_xi),
    ):
        for pid, role in xi:
            players.append(
                news.Player(
                    team=team,
                    name=f"P_{pid}",
                    side=side,
                    role=role,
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


def _insert_impact_row(
    cat_conn: sqlite3.Connection,
    *,
    sid: str,
    player_id: str,
    team_name: str,
    side: str,
    position: str,
    kickoff_utc: datetime,
    minutes_played: int = 90,
    started: int = 1,
    residual_npxg: float = 0.0,
    residual_goals: float = 0.0,
) -> None:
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
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 0.0, 0.45, 0, 0, ?, ?)
        """,
        (
            sid,
            player_id,
            team_name,
            side,
            position,
            kickoff_utc.isoformat(),
            minutes_played,
            started,
            residual_npxg,
            residual_goals,
            player_impact.SOURCE_VERSION,
            kickoff_utc.isoformat(),
        ),
    )


def test_ex_e1_weak_team_gk_replaced_by_rookie_is_strongly_negative(
    tmp_path: Path,
) -> None:
    """Ex-E1: weak team (-0.95 raw net npxG) losing GK_1 to 0m rookie gives < -0.15."""
    assert player_impact.SOURCE_VERSION == "srct_player_impact_v2"
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    weak_xi = _standard_xi("w")
    opp_xi = _standard_xi("o")
    try:
        # 10 trailing matches where weak team averages -0.95 raw net npxG.
        for i in range(10):
            dt_bj = (datetime(2026, 6, 1, 18, 0) + timedelta(days=7 * i)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            if i % 2 == 0:
                _seed_match(
                    duck_con,
                    f"wk-{i}",
                    dt_bj,
                    "WeakFC",
                    "StrongFC",
                    weak_xi,
                    opp_xi,
                    1,
                    2,
                    0.80,
                    1.75,
                )
            else:
                _seed_match(
                    duck_con,
                    f"wk-{i}",
                    dt_bj,
                    "StrongFC",
                    "WeakFC",
                    opp_xi,
                    weak_xi,
                    2,
                    1,
                    1.75,
                    0.80,
                )
        res = player_impact.materialize_player_impact(duck_con, cat_conn)
        assert res.matches_processed == 10
        versions = {
            str(r[0])
            for r in cat_conn.execute(
                "SELECT DISTINCT source_version FROM srct_player_impact"
            ).fetchall()
        }
        assert versions == {"srct_player_impact_v2"}

        ko = datetime(2026, 8, 20, 10, 0, tzinfo=UTC)
        salestop = ko - timedelta(minutes=30)
        weak_with_rookie_gk = [("w_gk_rookie", "GK"), *weak_xi[1:]]
        sheet = _make_sheet(
            "target-e1",
            "WeakFC",
            "StrongFC",
            weak_with_rookie_gk,
            opp_xi,
            kickoff=ko,
            received=salestop - timedelta(minutes=45),
            readable_at=salestop - timedelta(minutes=44),
        )
        delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet,
            cutoff_utc=salestop - timedelta(minutes=40),
            effective_salestop_utc=salestop,
        )
        assert delta is not None
        assert delta.home_delta < -0.15
        assert delta.home_rookie_or_unknown is True
        assert delta.rookie_or_unknown_prior is True
        assert "w_gk_rookie" in delta.unknown_player_ids
        assert "w_gk1" in delta.home_missing_regular_ids
        assert delta.home_uncertainty > delta.away_uncertainty

        # Adjacent boundary: lineup received at SaleStop + 1min -> strictly None.
        sheet_late = _make_sheet(
            "target-e1",
            "WeakFC",
            "StrongFC",
            weak_with_rookie_gk,
            opp_xi,
            kickoff=ko,
            received=salestop + timedelta(minutes=1),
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
    finally:
        duck_con.close()
        cat_conn.close()


def test_ex_e1_540m_equal_residual_backup_gk_has_small_delta(tmp_path: Path) -> None:
    """Ex-E1 boundary: 540m backup GK with equal residual gives |delta| < 0.05."""
    cat_conn = _open_catalog(tmp_path)
    try:
        ko = datetime(2026, 8, 25, 10, 0, tzinfo=UTC)
        salestop = ko - timedelta(minutes=30)
        weak_xi = _standard_xi("w")
        opp_xi = _standard_xi("o")
        # 10 matches: w_gk1 plays 900m, w_gk_bak plays 540m (6 matches), both +0.08.
        for i in range(10):
            m_ko = ko - timedelta(days=7 * (i + 1))
            for pid, pos in weak_xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"h-{i}",
                    player_id=pid,
                    team_name="WeakFC",
                    side="home",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=0.08,
                    residual_goals=0.08,
                )
            if i < 6:
                _insert_impact_row(
                    cat_conn,
                    sid=f"h-{i}",
                    player_id="w_gk_bak",
                    team_name="WeakFC",
                    side="home",
                    position="GK",
                    kickoff_utc=m_ko,
                    minutes_played=90,
                    started=0,
                    residual_npxg=0.08,
                    residual_goals=0.08,
                )
            for pid, pos in opp_xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"h-{i}",
                    player_id=pid,
                    team_name="StrongFC",
                    side="away",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=-0.08,
                    residual_goals=-0.08,
                )
        cat_conn.commit()

        sheet = _make_sheet(
            "target-bak",
            "WeakFC",
            "StrongFC",
            [("w_gk_bak", "GK"), *weak_xi[1:]],
            opp_xi,
            kickoff=ko,
            received=salestop - timedelta(minutes=30),
            readable_at=salestop - timedelta(minutes=25),
        )
        delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet,
            cutoff_utc=salestop - timedelta(minutes=20),
            effective_salestop_utc=salestop,
        )
        assert delta is not None
        assert abs(delta.home_delta) < 0.05
        assert delta.home_rookie_or_unknown is False
    finally:
        cat_conn.close()


def test_monotonicity_invariant_and_heterogeneous_tier_guard(tmp_path: Path) -> None:
    """Replacing any regular with residual >= 0 by a 0m rookie gives delta <= 0."""
    cat_conn = _open_catalog(tmp_path)
    try:
        ko = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
        salestop = ko - timedelta(minutes=30)
        away_xi = _standard_xi("a")
        for team, raw_res in (("WeakFC", -0.85), ("StrongFC", 0.90)):
            xi = _standard_xi(team[:1].lower())
            for i in range(6):
                m_ko = ko - timedelta(days=7 * (i + 1))
                for pid, pos in xi:
                    # Star FW has +0.45, other replaced FW has 0.0, others raw_res.
                    if pid.endswith("_f1"):
                        res = 0.45
                    elif pid.endswith("_f2"):
                        res = 0.0
                    else:
                        res = max(0.0, raw_res)
                    _insert_impact_row(
                        cat_conn,
                        sid=f"{team}-{i}",
                        player_id=pid,
                        team_name=team,
                        side="home",
                        position=pos,
                        kickoff_utc=m_ko,
                        residual_npxg=res,
                        residual_goals=res,
                    )
                for pid, pos in away_xi:
                    _insert_impact_row(
                        cat_conn,
                        sid=f"{team}-{i}",
                        player_id=pid,
                        team_name="OppFC",
                        side="away",
                        position=pos,
                        kickoff_utc=m_ko,
                        residual_npxg=-raw_res,
                        residual_goals=-raw_res,
                    )
            cat_conn.commit()

            # Test replacing a regular in every position tier (including 0.0 f2
            # alongside +0.45 teammate f1!).
            for idx, role in (
                (0, "GK"),
                (1, "DF"),
                (5, "MF"),
                (9, "FW"),
            ):
                replaced_xi = list(xi)
                rookie_id = f"{team}_rookie_{role}"
                replaced_xi[idx] = (rookie_id, role)
                sheet = _make_sheet(
                    f"mono-{team}-{role}",
                    team,
                    "OppFC",
                    replaced_xi,
                    away_xi,
                    kickoff=ko,
                    received=salestop - timedelta(minutes=30),
                    readable_at=salestop - timedelta(minutes=25),
                )
                delta = player_impact.query_lineup_replacement_delta(
                    cat_conn,
                    sheet,
                    cutoff_utc=salestop - timedelta(minutes=20),
                    effective_salestop_utc=salestop,
                )
                assert delta is not None
                assert delta.home_delta <= 0.0, (
                    f"{team} {role} rookie delta must be <= 0, got {delta.home_delta}"
                )
                assert delta.home_rookie_or_unknown is True
                assert rookie_id in delta.unknown_player_ids
    finally:
        cat_conn.close()


def test_four_tier_positional_penalty_ordering_and_mean_fallback(
    tmp_path: Path,
) -> None:
    """Penalty magnitudes satisfy gk > striker_core > creative_mid > rotation_def."""
    cat_conn = _open_catalog(tmp_path)
    try:
        ko = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
        salestop = ko - timedelta(minutes=30)
        xi = _standard_xi("t")
        away_xi = _standard_xi("a")
        for i in range(6):
            m_ko = ko - timedelta(days=7 * (i + 1))
            for pid, pos in xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"tier-{i}",
                    player_id=pid,
                    team_name="EvenFC",
                    side="home",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=0.05,
                    residual_goals=0.05,
                )
            for pid, pos in away_xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"tier-{i}",
                    player_id=pid,
                    team_name="OppFC",
                    side="away",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=-0.05,
                    residual_goals=-0.05,
                )
        cat_conn.commit()

        deltas: dict[str, float] = {}
        for idx, role in ((0, "GK"), (8, "FW"), (5, "MF"), (1, "DF")):
            replaced_xi = list(xi)
            replaced_xi[idx] = (f"r_{role}", role)
            sheet = _make_sheet(
                f"tier-{role}",
                "EvenFC",
                "OppFC",
                replaced_xi,
                away_xi,
                kickoff=ko,
                received=salestop - timedelta(minutes=30),
                readable_at=salestop - timedelta(minutes=25),
            )
            delta = player_impact.query_lineup_replacement_delta(
                cat_conn,
                sheet,
                cutoff_utc=salestop - timedelta(minutes=20),
                effective_salestop_utc=salestop,
            )
            assert delta is not None
            deltas[role] = delta.home_delta

        assert deltas["GK"] < deltas["FW"] < deltas["MF"] < deltas["DF"] < 0.0

        # Fallback when no regular exists in the rookie's position tier (e.g.
        # baseline team has no GK rows at all, replacing defender with 0m GK).
        cat_conn.execute("DELETE FROM srct_player_impact WHERE position = 'GK'")
        cat_conn.commit()
        no_gk_xi = list(xi[1:])
        no_gk_xi.append(("fallback_rookie_gk", "GK"))
        sheet_fb = _make_sheet(
            "tier-fallback",
            "EvenFC",
            "OppFC",
            no_gk_xi,
            away_xi,
            kickoff=ko,
            received=salestop - timedelta(minutes=30),
            readable_at=salestop - timedelta(minutes=25),
        )
        delta_fb = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet_fb,
            cutoff_utc=salestop - timedelta(minutes=20),
            effective_salestop_utc=salestop,
        )
        assert delta_fb is not None
        assert delta_fb.home_delta < -0.15
        assert delta_fb.home_rookie_or_unknown is True
    finally:
        cat_conn.close()


def test_opponent_venue_adjustment_and_simultaneous_kickoff_isolation(
    tmp_path: Path,
) -> None:
    """Underdog upset yields larger excess residual than favorite routine win."""
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    try:
        top_xi = _standard_xi("top")
        mid_xi = _standard_xi("mid")
        weak_xi = _standard_xi("wk")
        # Build clear strength separation over 6 rounds (top beats weak 3-0).
        for i in range(6):
            dt_bj = (datetime(2026, 6, 1, 18, 0) + timedelta(days=7 * i)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            _seed_match(
                duck_con,
                f"sep-{i}",
                dt_bj,
                "TopFC",
                "WeakFC",
                top_xi,
                weak_xi,
                3,
                0,
                2.8,
                0.5,
            )
        # Same kickoff time: TopFC beats WeakFC 2-0 (expected!) and
        # MidFC upsets TopFC 2-0? Use staggered days to compare cleanly.
        ko_same = "2026-07-20 18:00:00"
        _seed_match(
            duck_con,
            "fav-win",
            ko_same,
            "TopFC",
            "WeakFC",
            top_xi,
            weak_xi,
            2,
            0,
            2.0,
            0.5,
        )
        _seed_match(
            duck_con,
            "upset-win",
            ko_same,
            "WeakFC",
            "MidFC",
            weak_xi,
            mid_xi,
            2,
            0,
            2.0,
            0.5,
        )
        player_impact.materialize_player_impact(duck_con, cat_conn)

        fav_row = cat_conn.execute(
            "SELECT on_pitch_net_goals_per90 FROM srct_player_impact "
            "WHERE sid = 'fav-win' AND player_id = 'top_gk1'"
        ).fetchone()
        upset_row = cat_conn.execute(
            "SELECT on_pitch_net_goals_per90 FROM srct_player_impact "
            "WHERE sid = 'upset-win' AND player_id = 'wk_gk1'"
        ).fetchone()
        assert fav_row is not None
        assert upset_row is not None
        assert float(upset_row[0]) > float(fav_row[0])

        # Verify simultaneous kickoff match 'fav-win' did not leak into 'upset-win'
        # rolling minutes for players sharing no prior history at that kickoff.
        snap_before = [
            tuple(r)
            for r in cat_conn.execute(
                "SELECT sid, player_id, on_pitch_net_goals_per90, "
                "on_pitch_net_npxg_per90, impact_score "
                "FROM srct_player_impact ORDER BY sid, player_id"
            ).fetchall()
        ]
        # Append a future match and re-materialize: earlier rows stay identical.
        _seed_match(
            duck_con,
            "future-1",
            "2026-08-01 18:00:00",
            "TopFC",
            "WeakFC",
            top_xi,
            weak_xi,
            6,
            0,
            5.0,
            0.1,
        )
        player_impact.materialize_player_impact(duck_con, cat_conn)
        snap_after = [
            tuple(r)
            for r in cat_conn.execute(
                "SELECT sid, player_id, on_pitch_net_goals_per90, "
                "on_pitch_net_npxg_per90, impact_score "
                "FROM srct_player_impact WHERE sid <> 'future-1' "
                "ORDER BY sid, player_id"
            ).fetchall()
        ]
        assert snap_after == snap_before
    finally:
        duck_con.close()
        cat_conn.close()


def test_stint_partitioning_credits_goals_only_to_on_pitch_stint(
    tmp_path: Path,
) -> None:
    """Goals at 15/30/45 before 60m sub credit starter, not 60-90m substitute."""
    cat_conn = _open_catalog(tmp_path)
    duck_con = _create_deep_silver_duck()
    try:
        h_xi = _standard_xi("h")
        a_xi = _standard_xi("a")
        sub_detail = {
            "changePlayer": {
                "onPlayer": {"id": "h_sub1", "name": "Sub"},
                "offPlayer": {"id": "h_f3", "name": "Star"},
            }
        }
        _seed_match(
            duck_con,
            "stint-1",
            "2026-08-01 18:00:00",
            "HomeFC",
            "AwayFC",
            h_xi,
            a_xi,
            3,
            0,
            2.6,
            0.4,
            home_subs=[("h_sub1", "FW")],
            events=[
                (15, "home", "goal", "h_f3", {}),
                (30, "home", "penalty_goal", "h_f3", {}),
                (45, "away", "own_goal", "a_d1", {}),
                (60, "home", "sub", "h_sub1", sub_detail),
            ],
        )
        # Red card at minute 30 shifts effective weight in [30, 90).
        _seed_match(
            duck_con,
            "stint-red",
            "2026-08-10 18:00:00",
            "HomeFC",
            "AwayFC",
            h_xi,
            a_xi,
            1,
            0,
            1.2,
            0.5,
            events=[
                (20, "home", "goal", "h_f1", {}),
                (30, "home", "red", "h_d4", {}),
            ],
        )
        player_impact.materialize_player_impact(duck_con, cat_conn)

        star = cat_conn.execute(
            "SELECT minutes_played, on_pitch_net_goals_per90 FROM srct_player_impact "
            "WHERE sid = 'stint-1' AND player_id = 'h_f3'"
        ).fetchone()
        sub = cat_conn.execute(
            "SELECT minutes_played, on_pitch_net_goals_per90 FROM srct_player_impact "
            "WHERE sid = 'stint-1' AND player_id = 'h_sub1'"
        ).fetchone()
        red_player = cat_conn.execute(
            "SELECT minutes_played, on_pitch_net_goals_per90 FROM srct_player_impact "
            "WHERE sid = 'stint-red' AND player_id = 'h_d4'"
        ).fetchone()
        assert star is not None
        assert sub is not None
        assert red_player is not None
        assert int(star[0]) == 60
        assert int(sub[0]) == 30
        assert float(star[1]) > 3.5
        assert float(sub[1]) < 0.0
        # Player sent off at 30' was on pitch for the 20' goal (minutes = 30).
        assert int(red_player[0]) == 30
        assert float(red_player[1]) > 0.0
    finally:
        duck_con.close()
        cat_conn.close()


def test_partial_rookie_shrinks_toward_positional_prior_not_zero(
    tmp_path: Path,
) -> None:
    """Rookie with 45m < 180m stays flagged and shrinks toward team pos baseline."""
    cat_conn = _open_catalog(tmp_path)
    try:
        ko = datetime(2026, 9, 10, 10, 0, tzinfo=UTC)
        salestop = ko - timedelta(minutes=30)
        xi = _standard_xi("w")
        away_xi = _standard_xi("a")
        for i in range(6):
            m_ko = ko - timedelta(days=7 * (i + 1))
            for pid, pos in xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"p-{i}",
                    player_id=pid,
                    team_name="WeakFC",
                    side="home",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=-0.20,
                    residual_goals=-0.20,
                )
            for pid, pos in away_xi:
                _insert_impact_row(
                    cat_conn,
                    sid=f"p-{i}",
                    player_id=pid,
                    team_name="OppFC",
                    side="away",
                    position=pos,
                    kickoff_utc=m_ko,
                    residual_npxg=0.20,
                    residual_goals=0.20,
                )
        # Rookie GK has only 45m with 0.0 residual (would be > -0.20 if shrunk to 0).
        _insert_impact_row(
            cat_conn,
            sid="p-rookie",
            player_id="w_gk_45m",
            team_name="WeakFC",
            side="home",
            position="GK",
            kickoff_utc=ko - timedelta(days=3),
            minutes_played=45,
            started=0,
            residual_npxg=0.0,
            residual_goals=0.0,
        )
        cat_conn.commit()

        sheet = _make_sheet(
            "partial-rookie",
            "WeakFC",
            "OppFC",
            [("w_gk_45m", "GK"), *xi[1:]],
            away_xi,
            kickoff=ko,
            received=salestop - timedelta(minutes=30),
            readable_at=salestop - timedelta(minutes=25),
        )
        delta = player_impact.query_lineup_replacement_delta(
            cat_conn,
            sheet,
            cutoff_utc=salestop - timedelta(minutes=20),
            effective_salestop_utc=salestop,
        )
        assert delta is not None
        assert delta.home_delta < -0.15
        assert delta.home_rookie_or_unknown is True
        assert "w_gk_45m" in delta.unknown_player_ids
        assert delta.home_uncertainty > delta.away_uncertainty
    finally:
        cat_conn.close()
