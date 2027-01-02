"""Regression tests for data sentinel recovery and daytime quote freshness."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import httpx
import pytest

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import (
    decision_supply,
    fixtures,
    mapping,
    ops_sentinel,
    propline_proof,
    quote_evidence,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import sporttery, srct, srct_decision, srct_shift
from goalx_backend.rate_limit import default_limiter

_CST = ZoneInfo("Asia/Shanghai")


def test_expost_closing_readers_accept_night_harvest_and_asof_blocks_lookahead() -> (
    None
):
    """
    Night-harvested Silver rows carry pre-kickoff ``published_at`` and post-match
    ``observed_at``. Ex-post closing readers (weekly sentinel & CLV) must resolve
    the final ``published_at <= kickoff`` quote while rejecting in-play moves,
    whereas strict PIT ``srct_pinnacle_asof_triplet`` blocks ``observed_at > as_of``.
    """
    kickoff = datetime(2026, 12, 20, 16, 30, tzinfo=UTC)
    pre_move = kickoff - timedelta(minutes=8)
    in_play_move = kickoff + timedelta(minutes=5)
    night_harvest = kickoff + timedelta(hours=24, minutes=35)

    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TABLE odds_change_event (
                sid VARCHAR,
                bookmaker_id VARCHAR,
                market VARCHAR,
                published_at TIMESTAMPTZ,
                observed_at TIMESTAMPTZ,
                kickoff TIMESTAMPTZ,
                source_order INTEGER,
                odds_home DOUBLE,
                odds_draw DOUBLE,
                odds_away DOUBLE,
                line DOUBLE,
                home_water DOUBLE,
                away_water DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('3004000', 'srct:1x2:177', '1x2', ?, ?, ?, 1,
             1.40, 5.60, 7.30, NULL, NULL, NULL),
            ('3004000', 'srct:1x2:177', '1x2', ?, ?, ?, 2,
             1.15, 8.50, 19.0, NULL, NULL, NULL),
            ('3004000', 'srct:ah:47', 'ah', ?, ?, ?, 1,
             NULL, NULL, NULL, 1.25, 0.92, 0.96),
            ('3004000', 'srct:ah:47', 'ah', ?, ?, ?, 2,
             NULL, NULL, NULL, 2.00, 0.85, 1.03),
            ('3004000', 'srct:ou:47', 'ou', ?, ?, ?, 1,
             NULL, NULL, NULL, 3.00, 0.98, 0.88),
            ('3004000', 'srct:ou:47', 'ou', ?, ?, ?, 2,
             NULL, NULL, NULL, 3.50, 0.90, 0.96)
            """,
            [
                pre_move,
                night_harvest,
                kickoff,
                in_play_move,
                night_harvest,
                kickoff,
                pre_move,
                night_harvest,
                kickoff,
                in_play_move,
                night_harvest,
                kickoff,
                pre_move,
                night_harvest,
                kickoff,
                in_play_move,
                night_harvest,
                kickoff,
            ],
        )

        kickoff_iso = kickoff.isoformat()
        closing_1x2 = quote_evidence.srct_pinnacle_closing_triplet(
            con, "阿森纳", "曼联", kickoff_iso, sid="3004000"
        )
        assert closing_1x2 == pytest.approx((1.40, 5.60, 7.30))

        closing_ah = quote_evidence.srct_pinnacle_line_closing(
            con, "阿森纳", "曼联", kickoff_iso, market="ah", sid="3004000"
        )
        assert closing_ah is not None
        assert closing_ah.line == pytest.approx(-1.25)
        assert closing_ah.side_a_odds == pytest.approx(1.92)
        assert closing_ah.side_b_odds == pytest.approx(1.96)

        closing_ou = quote_evidence.srct_pinnacle_line_closing(
            con, "阿森纳", "曼联", kickoff_iso, market="ou", sid="3004000"
        )
        assert closing_ou is not None
        assert closing_ou.line == pytest.approx(3.00)
        assert closing_ou.side_a_odds == pytest.approx(1.98)
        assert closing_ou.side_b_odds == pytest.approx(1.88)

        # Strict PIT pre-match as-of MUST still reject post-cutoff night harvest.
        assert (
            quote_evidence.srct_pinnacle_asof_triplet(
                con,
                "阿森纳",
                "曼联",
                kickoff_iso,
                as_of=kickoff_iso,
                sid="3004000",
            )
            is None
        )
    finally:
        con.close()


def test_propline_line_quotes_extracts_unique_main_lines_from_live_payload() -> None:
    """
    Real live PropLine responses include ``line_type='alternate'`` spreads/totals,
    per-team ``line_type='main'`` totals (``team != None``), ``book_version: None``
    when both sides share an unversioned snapshot, and ``side: None`` on totals.
    ``line_quotes`` must extract the unique full-game main AH & OU lines while still
    rejecting duplicate full-game main lines, torn ``book_version``, or wrong ``side``.
    """
    live_event = {
        "id": 991001,
        "sport_key": "soccer_spain_la_liga",
        "commence_time": "2027-01-02T13:00:00Z",
        "home_team": "Rayo Vallecano",
        "away_team": "Atlético Madrid",
        "last_update": "2027-01-02T06:28:37.907086Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "line_type": "main",
                        "period": None,
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Rayo Vallecano",
                                "price": 413,
                                "point": None,
                                "side": "home",
                                "book_version": None,
                            },
                            {
                                "name": "Atletico Madrid",
                                "price": -147,
                                "point": None,
                                "side": "away",
                                "book_version": None,
                            },
                            {
                                "name": "Draw",
                                "price": 309,
                                "point": None,
                                "side": "draw",
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "main",
                        "period": None,
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Rayo Vallecano",
                                "price": 104,
                                "point": 0.75,
                                "side": "home",
                                "book_version": None,
                            },
                            {
                                "name": "Atletico Madrid",
                                "price": -115,
                                "point": -0.75,
                                "side": "away",
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "alternate",
                        "period": None,
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Rayo Vallecano",
                                "price": 140,
                                "point": 0.5,
                                "side": "home",
                                "book_version": None,
                            },
                            {
                                "name": "Atletico Madrid",
                                "price": -165,
                                "point": -0.5,
                                "side": "away",
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "totals",
                        "line_type": "main",
                        "period": None,
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Over",
                                "price": -105,
                                "point": 2.75,
                                "side": None,
                                "book_version": None,
                            },
                            {
                                "name": "Under",
                                "price": -107,
                                "point": 2.75,
                                "side": None,
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "totals",
                        "line_type": "main",
                        "period": None,
                        "team": "Atlético Madrid",
                        "outcomes": [
                            {
                                "name": "Over",
                                "price": -145,
                                "point": 1.5,
                                "side": None,
                                "book_version": None,
                            },
                            {
                                "name": "Under",
                                "price": 120,
                                "point": 1.5,
                                "side": None,
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "totals",
                        "line_type": "alternate",
                        "period": None,
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Over",
                                "price": 137,
                                "point": 3.5,
                                "side": None,
                                "book_version": None,
                            },
                            {
                                "name": "Under",
                                "price": -163,
                                "point": 3.5,
                                "side": None,
                                "book_version": None,
                            },
                        ],
                    },
                ],
            }
        ],
    }

    h2h = propline_proof.outcome_prices(live_event)
    assert h2h == {"pinnacle": {"h": 5.13, "a": 1.6803, "d": 4.09}}

    lines = propline_proof.line_quotes(live_event)
    assert "pinnacle" in lines
    assert lines["pinnacle"]["ah"] == propline_proof.LineQuote(
        market="ah", line=0.75, side_a_odds=2.04, side_b_odds=1.8696
    )
    assert lines["pinnacle"]["ou"] == propline_proof.LineQuote(
        market="ou", line=2.75, side_a_odds=1.9524, side_b_odds=1.9346
    )

    # Torn mid-update (one int book_version, one None) must still be rejected.
    torn = {
        **live_event,
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        **live_event["bookmakers"][0]["markets"][1],
                        "outcomes": [
                            {
                                **live_event["bookmakers"][0]["markets"][1]["outcomes"][
                                    0
                                ],
                                "book_version": 3842076506,
                            },
                            live_event["bookmakers"][0]["markets"][1]["outcomes"][1],
                        ],
                    }
                ],
            }
        ],
    }
    assert propline_proof.line_quotes(torn) == {}

    # Explicit contradicted side ("Over" tagged side="under") must be rejected.
    wrong_side = {
        **live_event,
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        **live_event["bookmakers"][0]["markets"][3],
                        "outcomes": [
                            {
                                **live_event["bookmakers"][0]["markets"][3]["outcomes"][
                                    0
                                ],
                                "side": "under",
                            },
                            live_event["bookmakers"][0]["markets"][3]["outcomes"][1],
                        ],
                    }
                ],
            }
        ],
    }
    assert propline_proof.line_quotes(wrong_side) == {}


def test_anchor_matrix_treats_post_salestop_closed_receipts_as_fresh_at_close(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """
    A match whose final pre-SaleStop ``srct-decision`` receipt arrived 5m before
    ``SaleStop`` (21:55 CST before 22:00 CST) is permanently closed for pre-match
    polling. At 14:45 CST the next afternoon (within the ``[-1d, +3d]`` sentinel
    window), ``anchor_coverage_matrix_detailed`` must measure its receipt age
    against ``min(now, close)`` (300s <= 1800s -> fresh, status='ok') rather than
    reporting a false ``cid177_quotes_stale`` alarm 17 hours after SaleStop.
    """
    kickoff = datetime(2027, 1, 1, 20, 0, tzinfo=UTC)  # 04:00+1 CST -> SaleStop 14:00Z
    pre_stop_poll = datetime(2027, 1, 1, 13, 48, tzinfo=UTC)  # 21:48 CST (12m pre-stop)
    next_afternoon = datetime(2027, 1, 2, 6, 45, tzinfo=UTC)  # 14:45 CST (+17h)

    comp = fixtures.upsert_competition(db, "英超")
    home = fixtures.upsert_team(db, "主队A")
    away = fixtures.upsert_team(db, "客队B")
    fid = fixtures.upsert_fixture(db, comp, kickoff.isoformat(), home, away)
    db.execute(
        "INSERT INTO match_codes"
        " (fixture_id, kind, business_date, code, source_match_id)"
        " VALUES (?, 'jingcai', '2027-01-01', '周五001', '9001')",
        (fid,),
    )
    mapping.link_fixture_sid(
        db,
        fid,
        "3004034",
        method="primary_key",
        meta={
            mapping.CONFIRMED_FACTS: [
                "主队A",
                "客队B",
                "2027-01-02T04:00:00",
                "主队A",
                "客队B",
                "英超",
                "英超",
            ]
        },
        now=(pre_stop_poll - timedelta(hours=2)).isoformat(),
    )
    db.commit()

    body = (
        'var ScheduleID=3004034;var MatchTime="2027,01-1,01,20,00,00";'
        'var hometeam_cn="主队A";var guestteam_cn="客队B";var matchname_cn="英超";'
        'game=Array("177|100|book|2.1|3.3|3.5|x|x|x|x|2.15|3.35|3.45|x|x|x|x|x|x|x|2027,01-1,01,13,30,00|");'
        'gameDetail=Array("100^2.15|3.35|3.45|01-01 21:30|1|1|1|2027;");'
    ).encode()
    line_html = (
        "亚指指数<tr><td>x</td><td>source</td><td>盘1</td>"
        "<td>0.8</td><td>半球</td><td>0.8</td>"
        "<td>0.90</td><td>半球</td><td>0.86</td>"
        "<td>0.7</td><td>半球</td><td>0.7</td>"
        "<td><a href=/changeDetail/test.aspx?id=3004034&companyID=47>x</a></td></tr>"
    ).encode()
    ou_html = line_html.replace("亚指指数".encode(), "大小指数".encode()).replace(
        "半球".encode(), b"2.5"
    )
    store = CorpusStore(tmp_path / "corpus")
    try:
        collector = srct_decision.Collector(
            db,
            store,
            {
                srct.ODDS_DATASET: lambda _: body,
                srct.ASIANODDS_DATASET: lambda _: line_html,
                srct.OVERDOWN_DATASET: lambda _: ou_html,
            },
            default_limiter(),
            None,
            srct.NightBudget(request_cap=50),
            lambda _: None,
            lambda: pre_stop_poll,
            srct_shift.parse_match_time,
        )
        plans = decision_supply.calendar(db, pre_stop_poll)
        assert len(plans) == 1
        assert collector.run(plans)["published"] == 3
    finally:
        store.close()

    detail = ops_sentinel.anchor_coverage_matrix_detailed(
        db, weekly_axes=[], now=next_afternoon
    )
    assert detail["status"] == "ok"
    assert detail["degraded_reason"] is None
    assert detail["cid177_fresh_n"] == 1
    assert detail["cid177_stale_n"] == 0


def test_daytime_rolling_cuts_and_even_minute_dense_poll_keep_quotes_fresh(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    1. ``decision_supply.cuts`` schedules 30-minute daytime rolling cuts across
       ``12:30..17:30 CST`` (closing the 4h ``12:30->16:30`` blind window).
    2. ``decision_supply.due_official`` matches even ``*/2`` cron ticks (e.g.
       ``14:24`` / ``14:26`` around ``14:30``) in addition to ``+-5m``.
    3. ``odds_anchor_dense`` & ``probe_sale_stops`` refresh linked ``on_sale``
       Sporttery fixtures every 4 minutes during daytime sale hours so
       ``menu_receipt`` (5m window) and ``jc_observed_age_seconds`` never expire.
    """
    kickoff = datetime(2027, 1, 2, 19, 45, tzinfo=UTC)  # 03:45+1 CST
    cut_hours_cst = [
        (t.astimezone(_CST).hour, t.astimezone(_CST).minute)
        for t in decision_supply.cuts(kickoff)
    ]
    for expected_hm in ((12, 30), (13, 0), (14, 30), (15, 0), (16, 30), (17, 30)):
        assert expected_hm in cut_hours_cst

    # Even */2 ticks around 14:30 CST (14:24 and 14:36 CST) hit due_official.
    assert decision_supply.due_official(
        datetime(2027, 1, 2, 14, 24, tzinfo=_CST).astimezone(UTC)
    )
    assert decision_supply.due_official(
        datetime(2027, 1, 2, 14, 36, tzinfo=_CST).astimezone(UTC)
    )

    # Seed a linked on-sale evening match first captured at 14:00 CST.
    t_initial = datetime(2027, 1, 2, 14, 0, tzinfo=_CST).astimezone(UTC)
    payload = {
        "errorCode": "0",
        "value": {
            "matchInfoList": [
                {
                    "businessDate": "2027-01-02",
                    "subMatchList": [
                        {
                            "matchId": 8801,
                            "sellStatus": "1",
                            "matchNumStr": "周六008",
                            "leagueAbbName": "意甲",
                            "leagueAllName": "意甲",
                            "homeTeamAllName": "国际米兰",
                            "awayTeamAllName": "那不勒斯",
                            "matchDate": "2027-01-03",
                            "matchTime": "03:45:00",
                            "bettingSingle": 1,
                            "had": {
                                "h": "1.85",
                                "d": "3.35",
                                "a": "3.65",
                                "updateDate": "2027-01-02",
                                "updateTime": "12:10:00",
                            },
                            "poolList": [
                                {
                                    "poolCode": "HAD",
                                    "single": 1,
                                    "allUp": 1,
                                    "bettingAllup": 1,
                                    "poolStatus": "Selling",
                                }
                            ],
                        }
                    ],
                }
            ]
        },
    }
    calls: list[str] = []
    mock_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: (calls.append(str(req.url)), httpx.Response(200, json=payload))[
                1
            ]
        )
    )
    settings = Settings(db_path=tmp_path / "unused.db", observations_dir=tmp_path)
    sporttery.capture_jingcai(
        db, settings, mock_client, raw_root=tmp_path, now=t_initial
    )
    fx_row = fixtures.find_fixture_by_source_match(db, "jingcai", "8801")
    assert fx_row is not None
    fid = int(fx_row["id"])
    mapping.link_fixture_sid(db, fid, "3019999", method=mapping.METHOD_MANUAL)
    db.commit()
    calls.clear()

    # At 14:04 CST (minute % 4 == 0, 240s after initial capture), odds_anchor_dense
    # must NOT skip as off_peak_beat and probe_sale_stops must refresh menu_receipt.
    t_4m = datetime(2027, 1, 2, 14, 4, tzinfo=_CST).astimezone(UTC)
    from contextlib import contextmanager

    @contextmanager
    def _borrow_db(_s: Settings | None = None):
        yield db

    @contextmanager
    def _borrow_client():
        yield mock_client

    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "task_conn", _borrow_db)
    monkeypatch.setattr(tasks, "polite_client", _borrow_client)

    res = tasks.odds_anchor_dense(now=t_4m)
    assert "skipped" not in res
    assert len(calls) == 1
    confirmed_at = fixtures.latest_had_confirmation_asof(db, fid, t_4m.isoformat())
    assert confirmed_at == t_4m.isoformat()


def test_daytime_confirmation_absorbs_latency_covers_unlinked_and_sleeps_at_night(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Regression for correctness review Findings 2 & 3:
    - Live HTTP latency stamps ``observed_at = 14:00:03 CST`` while the ``+4m``
      cron tick fires at ``14:04:00 CST`` (``237s < 240s``); ``odds_anchor_dense``
      must still refresh at ``14:04:00`` (keeping receipt age ``< 300s``), and
      likewise at ``14:40:00`` after a ``14:36:02`` ``due_official`` poll.
    - An unlinked future ``on_sale`` Jingcai fixture refreshes ``menu_receipt``
      during daytime sale hours (``13:12 CST``), while an unlinked past ``on_sale``
      fixture does NOT wake ``odds_anchor_dense`` overnight (``03:04 CST``).
    """
    payload = {
        "errorCode": "0",
        "value": {
            "matchInfoList": [
                {
                    "businessDate": "2027-01-02",
                    "subMatchList": [
                        {
                            "matchId": 8802,
                            "sellStatus": "1",
                            "matchNumStr": "周六009",
                            "leagueAbbName": "杯赛",
                            "leagueAllName": "杯赛",
                            "homeTeamAllName": "甲队",
                            "awayTeamAllName": "乙队",
                            "matchDate": "2027-01-06",
                            "matchTime": "03:00:00",
                            "bettingSingle": 1,
                            "had": {
                                "h": "2.05",
                                "d": "3.25",
                                "a": "3.30",
                                "updateDate": "2027-01-02",
                                "updateTime": "12:00:00",
                            },
                            "poolList": [
                                {
                                    "poolCode": "HAD",
                                    "single": 1,
                                    "allUp": 1,
                                    "bettingAllup": 1,
                                    "poolStatus": "Selling",
                                }
                            ],
                        }
                    ],
                }
            ]
        },
    }
    calls: list[str] = []
    mock_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: (calls.append(str(req.url)), httpx.Response(200, json=payload))[
                1
            ]
        )
    )
    settings = Settings(db_path=tmp_path / "unused2.db", observations_dir=tmp_path)

    # Capture with +3s simulated post-HTTP timestamp (14:00:03 CST), NO srct link,
    # and kickoff >72h away (2027-01-06 03:00 CST).
    t_initial_after_http = datetime(2027, 1, 2, 14, 0, 3, tzinfo=_CST).astimezone(UTC)
    sporttery.capture_jingcai(
        db, settings, mock_client, raw_root=tmp_path, now=t_initial_after_http
    )
    calls.clear()

    from contextlib import contextmanager

    @contextmanager
    def _borrow_db(_s: Settings | None = None):
        yield db

    @contextmanager
    def _borrow_client():
        yield mock_client

    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "task_conn", _borrow_db)
    monkeypatch.setattr(tasks, "polite_client", _borrow_client)

    # +2m tick (14:02:00 CST, 117s) skips; +4m tick (14:04:00 CST, 237s) refreshes.
    t_2m = datetime(2027, 1, 2, 14, 2, 0, tzinfo=_CST).astimezone(UTC)
    assert tasks.odds_anchor_dense(now=t_2m)["skipped"] == "off_peak_beat"
    assert len(calls) == 0

    t_4m = datetime(2027, 1, 2, 14, 4, 0, tzinfo=_CST).astimezone(UTC)
    res_4m = tasks.odds_anchor_dense(now=t_4m)
    assert "skipped" not in res_4m
    assert len(calls) == 1

    # After a :36 due_official beat at 14:36:02 CST, 14:40:00 CST (238s) must fire.
    calls.clear()
    t_36 = datetime(2027, 1, 2, 14, 36, 2, tzinfo=_CST).astimezone(UTC)
    sporttery.capture_jingcai(db, settings, mock_client, raw_root=tmp_path, now=t_36)
    calls.clear()
    t_40 = datetime(2027, 1, 2, 14, 40, 0, tzinfo=_CST).astimezone(UTC)
    res_40 = tasks.odds_anchor_dense(now=t_40)
    assert "skipped" not in res_40
    assert len(calls) == 1

    # Overnight at 03:04 CST on 2027-01-07 (after the unlinked fixture kicked off),
    # odds_anchor_dense must sleep with 0 HTTP calls.
    calls.clear()
    t_overnight = datetime(2027, 1, 7, 3, 4, 0, tzinfo=_CST).astimezone(UTC)
    res_night = tasks.odds_anchor_dense(now=t_overnight)
    assert res_night["skipped"] == "off_peak_beat"
    assert len(calls) == 0


def test_backfill_verified_binds_publishes_certified_ah_and_ou_main_lines(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """
    Post-hoc ``propline-verify-bind`` + ``propline-backfill-verified`` must replay
    not only H2H 1X2 quotes, but also certified AH/OU main-line quotes into
    ``odds_snapshots`` so weekly ``coverage_second_ah`` / ``coverage_second_ou``
    and ``propline_pinnacle_closing_line`` see backfilled lines.
    """
    import json

    from goalx_backend.data import observations
    from goalx_backend.data.fixtures import Tier
    from goalx_backend.data.ingest import propline

    event = {
        "id": "1029439",
        "sport_key": "soccer_portugal_primeira_liga",
        "commence_time": "2026-12-21T20:45:00Z",
        "home_team": "FC Famalicão",
        "away_team": "FC Porto",
        "last_update": "2026-12-21T20:30:00Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "line_type": "main",
                        "outcomes": [
                            {"name": "FC Famalicão", "price": 812, "side": "home"},
                            {"name": "Draw", "price": 429, "side": "draw"},
                            {"name": "FC Porto", "price": -279, "side": "away"},
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "main",
                        "outcomes": [
                            {
                                "name": "FC Famalicão",
                                "price": -108,
                                "point": 1.25,
                                "book_version": None,
                            },
                            {
                                "name": "FC Porto",
                                "price": -106,
                                "point": -1.25,
                                "book_version": None,
                            },
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "alternate",
                        "outcomes": [
                            {"name": "FC Famalicão", "price": -150, "point": 1.5},
                            {"name": "FC Porto", "price": 130, "point": -1.5},
                        ],
                    },
                    {
                        "key": "totals",
                        "line_type": "main",
                        "team": None,
                        "outcomes": [
                            {
                                "name": "Over",
                                "price": -110,
                                "point": 2.75,
                                "side": None,
                                "book_version": None,
                            },
                            {
                                "name": "Under",
                                "price": -104,
                                "point": 2.75,
                                "side": None,
                                "book_version": None,
                            },
                        ],
                    },
                ],
            }
        ],
    }
    comp_id = fixtures.upsert_competition(db, "葡超", tier=Tier.TIER2)
    db.execute(
        "UPDATE competitions SET odds_api_sport_key='soccer_portugal_primeira_liga' "
        "WHERE id=?",
        (comp_id,),
    )
    home_id = fixtures.upsert_team(db, "法马利康")
    away_id = fixtures.upsert_team(db, "波尔图")
    fid = fixtures.upsert_fixture(db, comp_id, event["commence_time"], home_id, away_id)
    for tid, alias in ((home_id, "Famalicão"), (away_id, "Porto")):
        db.execute(
            "INSERT OR IGNORE INTO team_aliases (team_id, source, alias) "
            "VALUES (?, 'manual', ?)",
            (tid, alias),
        )
    obs_at = "2026-12-21T20:32:00+00:00"
    sha, ref = observations.save_raw(tmp_path, "propline", json.dumps([event]).encode())
    db.execute(
        """
        INSERT INTO quote_observations (
            source, purpose, observed_at, created_at, parse_version, endpoint,
            raw_sha256, raw_ref
        ) VALUES ('propline', 'live', ?, ?, 'propline_h2h_v2',
                  '/sports/soccer_portugal_primeira_liga/odds', ?, ?)
        """,
        (obs_at, obs_at, sha, ref),
    )
    db.commit()

    ev = propline.verify_event_pair(db, fid, "1029439", raw_root=tmp_path)
    assert ev["passed"] is True
    propline.bind_verified(
        db,
        fid,
        "1029439",
        "soccer_portugal_primeira_liga",
        ev,
        raw_root=tmp_path,
        reviewer="chevy",
        reference="test-backfill-lines",
    )

    rep = propline.backfill_verified_binds(db, raw_root=tmp_path, apply=True)
    # 3 H2H + 2 AH + 2 OU = 7 snapshots
    assert rep["snapshots"] == 7
    assert (
        quote_evidence.propline_pinnacle_closing_triplet(
            db, fid, event["commence_time"], raw_root=tmp_path
        )
        is not None
    )
    ah_q = quote_evidence.propline_pinnacle_closing_line(
        db, fid, event["commence_time"], market="ah", raw_root=tmp_path
    )
    ou_q = quote_evidence.propline_pinnacle_closing_line(
        db, fid, event["commence_time"], market="ou", raw_root=tmp_path
    )
    assert ah_q is not None
    assert ah_q.line == pytest.approx(1.25)
    assert ou_q is not None
    assert ou_q.line == pytest.approx(2.75)

    again = propline.backfill_verified_binds(db, raw_root=tmp_path, apply=True)
    assert again["snapshots"] == 0
    assert again["duplicate_snapshots"] == 7


def test_official_face_stop_falls_back_to_base_salestop_when_play_absent() -> None:
    """OfficialFace.stop must not raise KeyError when HAD/HHAD play is suspended."""
    from goalx_backend.data import decision_window, jc_menu, sale_clock

    ko = datetime(2027, 1, 2, 19, 0, tzinfo=UTC)
    obs = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)
    listing = decision_supply.Listing(
        kickoff=ko,
        business_date="2027-01-02",
        code="周六009",
        on_sale=True,
        home="主队",
        away="客队",
        plays={},
    )
    face = decision_window.OfficialFace(
        page=decision_supply.Official(
            oid=1, seen=obs, ready=obs, digest="d" * 64, listings={"m9": listing}
        ),
        listing=listing,
        menu=jc_menu.AnchorMenu(
            source="forward",
            anchor_ms=int(obs.timestamp() * 1000),
            match_id="m9",
            fixture_id=9,
            kickoff_ms=int(ko.timestamp() * 1000),
            business_date="2027-01-02",
            markets={},
        ),
        tier="tier1",
        competition="英超",
    )
    expected = datetime.fromtimestamp(
        sale_clock.sale_stop_ms(int(ko.timestamp() * 1000)) / 1000, UTC
    )
    assert face.stop("had") == expected
    assert face.stop("hhad") == expected


def test_adjudication_queue_exempts_unruled_pending_source_horizon_league_day_empty(
    tmp_path: Path,
) -> None:
    """
    Unruled ``status='miss', cause='league_day_empty'`` rows within
    ``PENDING_SOURCE_DAYS`` lie inside Source T's post-match ``day_page`` harvest
    lag and must not inflate ``pending_adjudications`` or appear as actionable
    items, while expired ``league_day_empty`` rows (``<= today - 3d``), fresh
    ``name_unresolved`` rows, and sentinel date rollover must surface immediately.
    """
    from datetime import date

    from goalx_backend.data import jc_srct_identity
    from goalx_backend.db import connect, connect_research, migrate

    db_path = tmp_path / "workstation.sqlite"
    research_db_path = tmp_path / "reference.sqlite"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    migrate(conn)
    rconn = connect_research(research_db_path)
    store = CorpusStore(corpus_root)
    settings = Settings(
        db_path=db_path,
        research_db_path=research_db_path,
        corpus_root=corpus_root,
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
        alert_min_free_disk_gib=0.1,
    )
    ops_sentinel.reset_sentinel_cache()

    try:
        rows = [
            # Inside PENDING_SOURCE_DAYS (today & D-1) + league_day_empty -> exempt
            ("jc-fresh-today", "2027-01-02", "2027-01-02", "miss", "league_day_empty"),
            ("jc-fresh-d1", "2027-01-01", None, "miss", "league_day_empty"),
            # Exact boundary D-3 (2026-12-30 <= 2027-01-02 - 3d) -> actionable!
            ("jc-expired-d3", "2026-12-30", "2026-12-30", "miss", "league_day_empty"),
            # Fresh today with candidates present (name_unresolved) -> actionable!
            ("jc-fresh-name", "2027-01-02", "2027-01-02", "miss", "name_unresolved"),
        ]
        for jc_id, last_change, kickoff_day, status, cause in rows:
            rconn.execute(
                """
                INSERT INTO jc_srct_catalog (
                    jc_match_id, sid, league_jc, league_srct, season,
                    home_jc, away_jc, home_srct, away_srct,
                    last_change_date, kickoff_date, method, tier, status, cause,
                    score_check, strict, meta, built_at, confirmed_at
                ) VALUES (?, NULL, '英超', '英超', '2026-27',
                          '主队', '客队', NULL, NULL,
                          ?, ?, 'direct', 't1', ?, ?,
                          NULL, 0, '{}', '2027-01-02T09:00:00+00:00', NULL)
                """,
                (jc_id, last_change, kickoff_day, status, cause),
            )
        rconn.commit()

        items, present, total_rows, total_unruled = (
            jc_srct_identity.list_adjudication_queue(rconn, today=date(2027, 1, 2))
        )
        assert present is True
        assert total_rows == 4
        assert total_unruled == 2
        assert {it["jc_match_id"] for it in items} == {
            "jc-expired-d3",
            "jc-fresh-name",
        }

        snap_day0 = ops_sentinel.ops_sentinel_snapshot(
            conn,
            rconn,
            store,
            settings,
            now=datetime(2027, 1, 2, 10, 0, tzinfo=UTC),
        )
        assert snap_day0["pending_adjudications"] == 2

        # 4 days later with zero DB mutations, cache watermark rolls over and
        # the two previously pending league_day_empty rows become overdue (4).
        snap_day4 = ops_sentinel.ops_sentinel_snapshot(
            conn,
            rconn,
            store,
            settings,
            now=datetime(2027, 1, 6, 10, 0, tzinfo=UTC),
        )
        assert snap_day4["pending_adjudications"] == 4
    finally:
        store.close()
        rconn.close()
        conn.close()


def test_propline_outcome_role_variants_and_derby_ambiguity_rejection() -> None:
    """
    PropLine Pinnacle outcomes using affix/punctuation variants
    (``Man.United`` <-> ``Manchester United``, ``Académico Viseu`` <->
    ``Academico de Viseu``) must resolve cleanly in ``outcome_prices`` and
    ``line_quotes``, while rejecting ambiguous city-only names (``Manchester``
    in a Manchester derby).
    """
    variant_event = {
        "id": 989500,
        "sport_key": "soccer_epl",
        "commence_time": "2026-12-20T16:30:00Z",
        "home_team": "Académico Viseu",
        "away_team": "Man.United",
        "last_update": "2026-12-20T15:00:00Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {
                                "name": "Academico de Viseu",
                                "price": 320,
                                "side": "home",
                                "book_version": 77,
                            },
                            {
                                "name": "Draw",
                                "price": 250,
                                "side": "draw",
                                "book_version": 77,
                            },
                            {
                                "name": "Manchester United",
                                "price": -125,
                                "side": "away",
                                "book_version": 77,
                            },
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "main",
                        "outcomes": [
                            {
                                "name": "Academico de Viseu",
                                "price": -105,
                                "point": 0.75,
                                "side": "home",
                                "book_version": 77,
                            },
                            {
                                "name": "Manchester United",
                                "price": -107,
                                "point": -0.75,
                                "side": "away",
                                "book_version": 77,
                            },
                        ],
                    },
                ],
            }
        ],
    }
    assert propline_proof.outcome_prices(variant_event) == {
        "pinnacle": {"h": 4.2, "d": 3.5, "a": 1.8}
    }
    assert propline_proof.line_quotes(variant_event)["pinnacle"]["ah"] == (
        propline_proof.LineQuote("ah", 0.75, 1.9524, 1.9346)
    )

    # Ambiguous city-only outcome in derby ("Manchester" vs Man City/United) -> reject
    derby_ambiguous = {
        **variant_event,
        "home_team": "Manchester City",
        "away_team": "Manchester United",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": "Manchester", "price": 110, "book_version": 1},
                            {"name": "Draw", "price": 240, "book_version": 1},
                            {
                                "name": "Manchester United",
                                "price": 230,
                                "book_version": 1,
                            },
                        ],
                    }
                ],
            }
        ],
    }
    assert propline_proof.outcome_prices(derby_ambiguous) == {}


def _save_propline_obs(
    db: sqlite3.Connection,
    raw_root: Path,
    *,
    obs_at: str,
    sport: str,
    payload: list[dict[str, object]],
) -> int:
    import json

    from goalx_backend.data import observations

    sha, ref = observations.save_raw(raw_root, "propline", json.dumps(payload).encode())
    cur = db.execute(
        """
        INSERT INTO quote_observations (
            source, purpose, observed_at, created_at, parse_version, endpoint,
            raw_sha256, raw_ref
        ) VALUES ('propline', 'live', ?, ?, 'propline_h2h_v2', ?, ?, ?)
        """,
        (obs_at, obs_at, f"/sports/{sport}/odds", sha, ref),
    )
    oid = int(cur.lastrowid)
    db.commit()
    return oid


def test_propline_monotonic_alias_scope_approval_and_collision_guard(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """
    Adding a disjoint ``manual`` alias (e.g. ``Santa Clara Azores`` or ``Estoril``)
    keeps existing ``propline_verified_binds`` approvals & snapshots valid across
    archive backfill and live ``store_events``, while competing events on the same
    raw page or removal of a signed alias immediately fail closed.
    """
    from goalx_backend.data.ingest import propline

    sport = "soccer_portugal_primeira_liga"
    comp_id = fixtures.upsert_competition(db, "葡超")
    db.execute(
        "UPDATE competitions SET odds_api_sport_key = ? WHERE id = ?",
        (sport, comp_id),
    )
    sporting_id = fixtures.upsert_team(db, "里斯本竞技")
    estoril_id = fixtures.upsert_team(db, "埃斯托里尔")
    santa_id = fixtures.upsert_team(db, "圣克拉拉")

    ko1 = "2026-12-22T20:45:00+00:00"
    ko2 = "2026-12-27T15:30:00+00:00"
    fid1 = fixtures.upsert_fixture(db, comp_id, ko1, sporting_id, estoril_id)
    fid2 = fixtures.upsert_fixture(db, comp_id, ko2, santa_id, estoril_id)
    db.executemany(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'manual', ?)",
        [
            (sporting_id, "Sporting CP"),
            (estoril_id, "Estoril Praia"),
            (santa_id, "Santa Clara"),
        ],
    )

    ev1: dict[str, object] = {
        "id": 1029441,
        "sport_key": sport,
        "commence_time": "2026-12-22T20:45:00Z",
        "home_team": "Sporting CP",
        "away_team": "Estoril Praia",
        "last_update": "2026-12-22T18:00:00Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {
                                "name": "Sporting CP",
                                "price": -500,
                                "side": "home",
                                "book_version": 9,
                            },
                            {
                                "name": "Draw",
                                "price": 550,
                                "side": "draw",
                                "book_version": 9,
                            },
                            {
                                "name": "Estoril",
                                "price": 1100,
                                "side": "away",
                                "book_version": 9,
                            },
                        ],
                    }
                ],
            }
        ],
    }
    ev2: dict[str, object] = {
        "id": 1098784,
        "sport_key": sport,
        "commence_time": "2026-12-27T15:30:00Z",
        "home_team": "Santa Clara Azores",
        "away_team": "Estoril Praia",
        "last_update": "2026-12-27T14:00:00Z",
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {
                                "name": "Santa Clara",
                                "price": 120,
                                "side": "home",
                                "book_version": 12,
                            },
                            {
                                "name": "Draw",
                                "price": 220,
                                "side": "draw",
                                "book_version": 12,
                            },
                            {
                                "name": "Estoril",
                                "price": 240,
                                "side": "away",
                                "book_version": 12,
                            },
                        ],
                    }
                ],
            }
        ],
    }
    _save_propline_obs(
        db, tmp_path, obs_at="2026-12-22T18:30:00+00:00", sport=sport, payload=[ev1]
    )
    _save_propline_obs(
        db, tmp_path, obs_at="2026-12-27T14:30:00+00:00", sport=sport, payload=[ev2]
    )

    v1 = propline.verify_event_pair(db, fid1, "1029441", raw_root=tmp_path)
    assert v1["passed"] is True
    propline.bind_verified(
        db,
        fid1,
        "1029441",
        sport,
        v1,
        raw_root=tmp_path,
        reviewer="chevy",
        reference="test-monotonic-1",
    )

    db.executemany(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'manual', ?)",
        [(estoril_id, "Estoril"), (santa_id, "Santa Clara Azores")],
    )
    db.commit()

    v2 = propline.verify_event_pair(db, fid2, "1098784", raw_root=tmp_path)
    assert v2["passed"] is True
    propline.bind_verified(
        db,
        fid2,
        "1098784",
        sport,
        v2,
        raw_root=tmp_path,
        reviewer="chevy",
        reference="test-monotonic-2",
    )

    rep = propline.backfill_verified_binds(db, raw_root=tmp_path, apply=True)
    assert rep["snapshots"] == 6
    assert quote_evidence.propline_pinnacle_closing_triplet(
        db, fid1, ko1, raw_root=tmp_path
    ) == pytest.approx((1.2, 6.5, 12.0))
    assert quote_evidence.propline_pinnacle_closing_triplet(
        db, fid2, ko2, raw_root=tmp_path
    ) == pytest.approx((2.2, 3.2, 3.4))

    # Live store_events certifies replayed archive prices even when raw parse_events
    # without DB aliases yielded books={}.
    live_obs_at = "2026-12-22T19:00:00+00:00"
    ev1_live = {**ev1, "last_update": "2026-12-22T18:55:00Z"}
    live_oid = _save_propline_obs(
        db, tmp_path, obs_at=live_obs_at, sport=sport, payload=[ev1_live]
    )
    raw_parsed = propline.parse_events(
        sport, [ev1_live], observed_at=live_obs_at, observation_id=live_oid
    )
    assert raw_parsed[0].books == {}
    assert propline.store_events(db, raw_parsed, raw_root=tmp_path).snapshots == 3

    # Competing event on the same archived raw page unlocked by the added alias
    # must fail closed via proof.unique(page, effective_scope, event_id).
    ev1_competing = {**ev1_live, "id": 9999999, "away_team": "Estoril"}
    collide_obs_at = "2026-12-22T19:15:00+00:00"
    col_oid = _save_propline_obs(
        db,
        tmp_path,
        obs_at=collide_obs_at,
        sport=sport,
        payload=[ev1_live, ev1_competing],
    )
    col_parsed = propline.parse_events(
        sport,
        [ev1_live, ev1_competing],
        observed_at=collide_obs_at,
        observation_id=col_oid,
    )
    assert propline.store_events(db, col_parsed, raw_root=tmp_path).snapshots == 0

    # Removing a signed alias ("Estoril Praia") MUST still invalidate fid1!
    db.execute(
        "DELETE FROM team_aliases WHERE team_id = ? AND alias = 'Estoril Praia'",
        (estoril_id,),
    )
    db.commit()
    assert (
        quote_evidence.propline_pinnacle_closing_triplet(
            db, fid1, ko1, raw_root=tmp_path
        )
        is None
    )


def _seed_verified_epl_line_fixture(
    db: sqlite3.Connection,
    raw_root: Path,
    *,
    epl_comp: int,
    idx: int,
    ko: datetime,
) -> int:
    import json

    from goalx_backend.data import observations
    from goalx_backend.data.ingest import propline

    ko_iso = ko.isoformat()
    obs_iso = (ko - timedelta(hours=1)).isoformat()
    upd_iso = (ko - timedelta(hours=1, minutes=5)).isoformat()
    h_name, a_name = f"EplHome{idx}", f"EplAway{idx}"
    h_id = fixtures.upsert_team(db, f"英超主{idx}")
    a_id = fixtures.upsert_team(db, f"英超客{idx}")
    fid = fixtures.upsert_fixture(db, epl_comp, ko_iso, h_id, a_id)
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
        " VALUES (?, 'jingcai', ?, ?)",
        (fid, ko_iso[:10], f"周六{idx + 1:03d}"),
    )
    db.executemany(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'manual', ?)",
        [(h_id, h_name), (a_id, a_name)],
    )
    ev = {
        "id": 900000 + idx,
        "sport_key": "soccer_epl",
        "commence_time": ko_iso.replace("+00:00", "Z"),
        "home_team": h_name,
        "away_team": a_name,
        "last_update": upd_iso.replace("+00:00", "Z"),
        "bookmakers": [
            {
                "key": "pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "line_type": "main",
                        "outcomes": [
                            {
                                "name": h_name,
                                "price": 100,
                                "side": "home",
                                "book_version": 1,
                            },
                            {
                                "name": "Draw",
                                "price": 230,
                                "side": "draw",
                                "book_version": 1,
                            },
                            {
                                "name": a_name,
                                "price": 280,
                                "side": "away",
                                "book_version": 1,
                            },
                        ],
                    },
                    {
                        "key": "spreads",
                        "line_type": "main",
                        "outcomes": [
                            {
                                "name": h_name,
                                "price": -105,
                                "point": -0.5,
                                "side": "home",
                                "book_version": 1,
                            },
                            {
                                "name": a_name,
                                "price": -105,
                                "point": 0.5,
                                "side": "away",
                                "book_version": 1,
                            },
                        ],
                    },
                    {
                        "key": "totals",
                        "line_type": "main",
                        "outcomes": [
                            {
                                "name": "Over",
                                "price": -105,
                                "point": 2.5,
                                "book_version": 1,
                            },
                            {
                                "name": "Under",
                                "price": -105,
                                "point": 2.5,
                                "book_version": 1,
                            },
                        ],
                    },
                ],
            }
        ],
    }
    sha, ref = observations.save_raw(raw_root, "propline", json.dumps([ev]).encode())
    cur = db.execute(
        """
        INSERT INTO quote_observations (
            source, purpose, observed_at, created_at, parse_version, endpoint,
            raw_sha256, raw_ref
        ) VALUES ('propline', 'live', ?, ?, 'propline_h2h_v2',
                  '/sports/soccer_epl/odds', ?, ?)
        """,
        (obs_iso, obs_iso, sha, ref),
    )
    oid = int(cur.lastrowid)
    db.commit()
    eid = str(900000 + idx)
    verified = propline.verify_event_pair(db, fid, eid, raw_root=raw_root)
    assert verified["passed"] is True
    propline.bind_verified(
        db,
        fid,
        eid,
        "soccer_epl",
        verified,
        raw_root=raw_root,
        reviewer="chevy",
        reference="test-scope",
        now=obs_iso,
    )
    propline.store_events(
        db,
        propline.parse_events(
            "soccer_epl", [ev], observed_at=obs_iso, observation_id=oid
        ),
        raw_root=raw_root,
    )
    return fid


def test_anchor_sentinel_second_coverage_excludes_unsupported_fd_leagues(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """
    ``coverage_anchor`` (1b, Source T ``cid177``) covers all 11 ``LEAGUE_TO_FD``
    leagues (including ``英冠``), whereas ``coverage_second`` (1a) and
    ``coverage_second_ah`` / ``coverage_second_ou`` (4a/4b) must scope their
    denominator to ``PROPLINE_FD_LEAGUES`` (excluding ``英冠``, where PropLine
    permanently returns ``404 unknown_sport``) while still alerting when PropLine
    misses supported top-flight fixtures.
    """
    from datetime import date

    from goalx_backend.evaluation import anchor_sentinel

    epl_comp = fixtures.upsert_competition(db, "英超", tier=fixtures.Tier.TIER1)
    efl_comp = fixtures.upsert_competition(db, "英冠", tier=fixtures.Tier.TIER2)
    db.execute(
        "UPDATE competitions SET odds_api_sport_key = 'soccer_epl' WHERE id = ?",
        (epl_comp,),
    )
    db.execute(
        "UPDATE competitions SET odds_api_sport_key = 'soccer_efl_champ' WHERE id = ?",
        (efl_comp,),
    )

    monday = date.fromisocalendar(2026, 52, 1)
    epl_fids = [
        _seed_verified_epl_line_fixture(
            db,
            tmp_path,
            epl_comp=epl_comp,
            idx=idx,
            ko=datetime(monday.year, monday.month, monday.day, 15, 0, tzinfo=UTC)
            + timedelta(hours=idx * 6),
        )
        for idx in range(11)
    ]

    # Seed 10 英冠 (FD11, unsupported by PropLine) JC fixtures in the same ISO week
    for idx in range(10):
        ko = datetime(
            monday.year, monday.month, monday.day, 16, 0, tzinfo=UTC
        ) + timedelta(hours=idx * 6)
        ko_iso = ko.isoformat()
        h_id = fixtures.upsert_team(db, f"英冠主{idx}")
        a_id = fixtures.upsert_team(db, f"英冠客{idx}")
        fid = fixtures.upsert_fixture(db, efl_comp, ko_iso, h_id, a_id)
        db.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
            " VALUES (?, 'jingcai', ?, ?)",
            (fid, ko_iso[:10], f"周日{idx + 1:03d}"),
        )
    db.commit()

    def srct_line(
        _row: sqlite3.Row, market: quote_evidence.LineMarket
    ) -> quote_evidence.LineQuote:
        if market == "ah":
            return quote_evidence.LineQuote("ah", -0.5, 1.95, 1.95)
        return quote_evidence.LineQuote("ou", 2.5, 1.95, 1.95)

    rep = anchor_sentinel.compute_week(
        db,
        2026,
        52,
        srct_reader=lambda _row: (2.0, 3.3, 3.8),
        srct_line_reader=srct_line,
        raw_root=tmp_path,
        now=datetime(2026, 12, 28, 1, 0, tzinfo=UTC),
    )
    assert rep["n_fixtures"] == 21
    axes = rep["axes"]
    assert axes[anchor_sentinel.AXIS_COVERAGE_ANCHOR] == {
        "status": "ok",
        "n_fixtures": 21,
        "metrics": {"rate": 1.0, "numerator": 21},
    }
    for second_axis in (
        anchor_sentinel.AXIS_COVERAGE_SECOND,
        anchor_sentinel.AXIS_COVERAGE_SECOND_AH,
        anchor_sentinel.AXIS_COVERAGE_SECOND_OU,
    ):
        assert axes[second_axis] == {
            "status": "ok",
            "n_fixtures": 11,
            "metrics": {"rate": 1.0, "numerator": 11},
        }

    # If PropLine misses 2 of 11 supported 英超 fixtures (9/11 = 81.8% < 90%),
    # coverage_second MUST still alert!
    db.executemany(
        """
        INSERT INTO identity_exclusions (
            kind, fixture_id, source, reason, evidence_ref, created_at
        ) VALUES ('quote_source', ?, 'propline:pinnacle', 'test-drop', 'ref', 'now')
        """,
        [(epl_fids[0],), (epl_fids[1],)],
    )
    db.commit()
    rep_drop = anchor_sentinel.compute_week(
        db,
        2026,
        52,
        srct_reader=lambda _row: (2.0, 3.3, 3.8),
        srct_line_reader=srct_line,
        raw_root=tmp_path,
        now=datetime(2026, 12, 28, 1, 5, tzinfo=UTC),
    )
    assert rep_drop["axes"][anchor_sentinel.AXIS_COVERAGE_SECOND]["status"] == "alert"
    assert rep_drop["axes"][anchor_sentinel.AXIS_COVERAGE_SECOND]["n_fixtures"] == 11
    assert (
        rep_drop["axes"][anchor_sentinel.AXIS_COVERAGE_SECOND]["metrics"]["numerator"]
        == 9
    )
