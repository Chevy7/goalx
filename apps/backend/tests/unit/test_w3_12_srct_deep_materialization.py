"""Ticket 12 (D-3 / Rule R2): Source T deep materialization on REAL repo fixtures."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import cast

import duckdb
import httpx
import pyarrow.parquet as pq
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_deep, srct_shift


def _load_srct_fixtures() -> dict[str, object]:
    fixture_path = Path(__file__).with_name("test_ingest_srct.py")
    spec = importlib.util.spec_from_file_location("_srct_real_fixtures", fixture_path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return {
        "SAMPLE_ANALYSIS_BYTES": mod.SAMPLE_ANALYSIS_BYTES,
        "SAMPLE_ODDS_JS": mod.SAMPLE_ODDS_JS,
        "SAMPLE_STATS_NOXG_HTML": mod.SAMPLE_STATS_NOXG_HTML,
        "SAMPLE_STATS_XG_HTML": mod.SAMPLE_STATS_XG_HTML,
        "_ROW_EPL": mod._ROW_EPL,
    }


_FIXTURES = _load_srct_fixtures()
SAMPLE_ANALYSIS_BYTES = cast(bytes, _FIXTURES["SAMPLE_ANALYSIS_BYTES"])
SAMPLE_ODDS_JS = cast(str, _FIXTURES["SAMPLE_ODDS_JS"])
SAMPLE_STATS_NOXG_HTML = cast(str, _FIXTURES["SAMPLE_STATS_NOXG_HTML"])
SAMPLE_STATS_XG_HTML = cast(str, _FIXTURES["SAMPLE_STATS_XG_HTML"])
_ROW_EPL = cast(str, _FIXTURES["_ROW_EPL"])


def _stats_html(payload: dict[str, object]) -> bytes:
    return (
        f"<html><script>var jsonData = {json.dumps(payload, ensure_ascii=False)};"
        "</script></html>"
    ).encode()


def _rich_stats_payload(
    *,
    full_h_xg: float = 2.10,
    h1_h_xg: float = 0.95,
    h2_h_xg: float = 1.15,
) -> dict[str, object]:
    return {
        "techStat": {
            "itemList": [
                {"kind": "SHOOT", "home": {"value": 14}, "away": {"value": 8}},
                {"kind": "CORNER", "home": {"value": 6}, "away": {"value": 3}},
                {"kind": "TIOBX", "home": {"value": 9}, "away": {"value": 4}},
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": full_h_xg},
                    "away": {"value": 0.80},
                },
            ],
            "firstHalf": [
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": h1_h_xg},
                    "away": {"value": 0.30},
                }
            ],
            "secondHalf": [
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": h2_h_xg},
                    "away": {"value": 0.50},
                }
            ],
        },
        "events": [
            {
                "minute": 38,
                "side": True,
                "kind": "penalty_goal",
                "playerId": 0,
                "playerName": "前锋甲",
            },
            # Duplicate event must NOT double-subtract penalty xG.
            {
                "minute": 38,
                "side": True,
                "kind": "penalty_goal",
                "playerId": 0,
                "playerName": "前锋甲",
            },
            {"minute": 30, "side": False, "kind": "red", "playerId": 9002},
            {"minute": 50, "side": False, "kind": "red", "playerId": 9003},
            {"minute": "90+2", "side": "home", "kind": "yellow", "playerId": 9004},
        ],
        "lineup": {
            "home": {
                "teamId": 1001,
                "formation": "4-3-3",
                "starters": [
                    {
                        "playerId": 9001,
                        "name": "前锋甲",
                        "age": 26,
                        "expectedValue": 0.0,
                        "siteX": 0.0,
                        "siteY": 0.85,
                    }
                ],
                "injuries": [{"playerId": 9010, "name": "边锋丁", "reason": "腿筋"}],
            }
        },
        "playerRatings": [
            {"side": "home", "playerId": 9001, "rating": 0.0, "minutes": 0}
        ],
    }


def test_real_repo_fixtures_stats_day_odds_analysis() -> None:
    # 1. Real SAMPLE_STATS_XG_HTML & SAMPLE_STATS_NOXG_HTML
    xg_parsed = srct_deep.parse_stats_deep(SAMPLE_STATS_XG_HTML.encode(), sid="2789205")
    xg_full = xg_parsed["half_stats"][0]
    assert xg_full["has_xg"] is True
    assert xg_full["home_shots"] == 9.0
    assert xg_full["away_shots"] == 13.0
    assert xg_full["home_corners"] == 3.0
    assert xg_full["home_box_shots"] == 4.0

    noxg_parsed = srct_deep.parse_stats_deep(
        SAMPLE_STATS_NOXG_HTML.encode(), sid="2018001"
    )
    assert noxg_parsed["half_stats"][0]["has_xg"] is False
    assert noxg_parsed["half_stats"][0]["home_shots"] == 9.0

    # 2. Real _ROW_EPL day row (col 3 home, col 5 away, col 6 halftime 0-0)
    cards = srct_deep.parse_day_halftime_cards(f"<table>{_ROW_EPL}</table>")
    row = cards["2789205"]
    assert row.ht_home_goals == 0
    assert row.ht_away_goals == 0
    assert row.home_yellow_cards == 2
    assert row.home_red_cards == 0
    assert row.away_red_cards == 1
    assert row.away_yellow_cards == 4

    # 3. Real SAMPLE_ODDS_JS (unquoted var ScheduleID=2789205;)
    odds_deep = srct_deep.parse_odds_page_deep(SAMPLE_ODDS_JS.encode("utf-8"))
    assert odds_deep["schedule_id"] == "2789205"
    assert odds_deep["home_en"] == "Nottingham Forest"
    assert odds_deep["away_en"] == "Chelsea"
    assert len(odds_deep["cid1129_quotes"]) == 1

    # 4. Real SAMPLE_ANALYSIS_BYTES + naive/aware PIT guard (no TypeError!)
    safe = srct_deep.parse_analysis_page_deep(
        SAMPLE_ANALYSIS_BYTES,
        kickoff_utc="2026-12-26T20:00:00+00:00",
        captured_at="2026-12-26T18:00:00+00:00",
    )
    assert safe["is_prematch_safe"] is True
    # SAMPLE_ANALYSIS_BYTES omits homeScoreStr/guestScoreStr (legal empty)
    assert safe["standings_rows"] == 0
    populated_analysis = (
        "<html><head><title>数据分析</title></head><body><script>"
        "var h_data=[];"
        "var homeScoreStr=['1|Arsenal|20|15|3|2|40|15|48'];"
        "var guestScoreStr=['2|Chelsea|20|13|4|3|35|18|43'];"
        "</script></body></html>"
    ).encode()
    with_standings = srct_deep.parse_analysis_page_deep(
        populated_analysis,
        kickoff_utc="2026-12-26T20:00:00+00:00",
        captured_at="2026-12-26T18:00:00+00:00",
    )
    assert with_standings["standings_rows"] == 2
    assert len(cast(list[object], with_standings["home_standings"])) == 1
    assert len(cast(list[object], with_standings["away_standings"])) == 1
    naive = srct_deep.parse_analysis_page_deep(
        SAMPLE_ANALYSIS_BYTES,
        kickoff_utc="2026-12-26T20:00:00+00:00",
        captured_at="2026-12-26T18:00:00",
    )
    assert naive["is_prematch_safe"] is False


def test_dedupe_multi_red_union_npxg_clamp_and_zero_preservation() -> None:
    parsed = srct_deep.parse_stats_deep(
        _stats_html(_rich_stats_payload(full_h_xg=0.50, h1_h_xg=0.20, h2_h_xg=0.60)),
        sid="2880100",
    )
    full = next(r for r in parsed["half_stats"] if r["period"] == "full")
    # Deduplicated 1 penalty (not 2!), 0.50 - 0.76 clamped -> 0.0 with npxg_clamped=True
    assert full["home_penalties"] == 1
    assert full["home_npxg"] == 0.0
    assert full["npxg_clamped"] is True
    # Union of reds at 30' and 50' => 90 - 30 = 60 (<= 90, NOT 100!)
    assert full["away_red_minutes"] == 60
    assert [x["away_red_minutes"] for x in parsed["half_stats"]] == [60, 15, 45]
    assert full["half_sum_mismatch"] is True
    # Zero values preserved (no `or` falsy drop)
    assert parsed["lineups"][0]["expected_value"] == 0.0
    assert parsed["lineups"][0]["site_x"] == 0.0
    assert parsed["player_ratings"][0]["rating"] == 0.0
    assert parsed["player_ratings"][0]["minutes"] == 0

    # xGOT half-sum mismatch also triggers flag without mutating original values
    xgot_bad = srct_deep.parse_stats_deep(
        _stats_html(
            {
                "techStat": {
                    "itemList": [
                        {
                            "kind": "XGOT",
                            "home": {"value": 1.20},
                            "away": {"value": 0.40},
                        }
                    ],
                    "firstHalf": [
                        {
                            "kind": "XGOT",
                            "home": {"value": 0.50},
                            "away": {"value": 0.20},
                        }
                    ],
                    "secondHalf": [
                        {
                            "kind": "XGOT",
                            "home": {"value": 0.50},
                            "away": {"value": 0.20},
                        }
                    ],
                }
            }
        ),
        sid="2880101",
    )
    assert xgot_bad["half_sum_mismatch"] is True
    assert xgot_bad["half_stats"][0]["home_xgot"] == 1.20


def test_parse_stats_deep_real_live_jsondata_schema() -> None:
    """Real Source T match_stats payload emits all 5 sub-tables & H1/H2 npxG."""
    real_payload = {
        "techStat": {
            "itemList": [
                {"kind": "CORNER", "home": {"value": 5}, "away": {"value": 2}},
                {
                    "kind": "CONTROL_PERCENT",
                    "home": {"value": "58%"},
                    "away": {"value": "42%"},
                },
                {"kind": "TARGET", "home": {"value": 6}, "away": {"value": 3}},
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": 1.80},
                    "away": {"value": 0.90},
                },
            ],
            "firstHalfList": [
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": 1.10},
                    "away": {"value": 0.40},
                },
                {
                    "kind": "XGNON_PENAlTY",
                    "home": {"value": 0.34},
                    "away": {"value": 0.40},
                },
                {
                    "kind": "HALF_CONTROL_PERCENT",
                    "home": {"value": "60%"},
                    "away": {"value": "40%"},
                },
            ],
            "secondHalfList": [
                {
                    "kind": "EXPECTED_GOALS",
                    "home": {"value": 0.70},
                    "away": {"value": 0.50},
                },
                {
                    "kind": "DANGEROUS_ATTACK",
                    "home": {"value": 20},
                    "away": {"value": 15},
                },
            ],
        },
        "events": {
            "eventList": [
                {
                    "time": "10'",
                    "kind": "HOME",
                    "matchProcess": {"homeScore": 0, "guestScore": 0},
                },
                {
                    "time": "22'",
                    "kind": "HOME",
                    "goalIn": {"player": {"id": 10, "name": "Forward"}},
                },
                {
                    "time": "35'",
                    "kind": "HOME",
                    "penaltyKick": {"player": {"id": 11, "name": "PenTaker"}},
                },
                {
                    "time": "70'",
                    "kind": "AWAY",
                    "doubleYellowToRed": {"player": {"id": 22, "name": "Def"}},
                },
                {
                    "time": "80'",
                    "kind": "AWAY",
                    "changePlayer": {
                        "onPlayer": {"id": 23, "name": "SubIn"},
                        "offPlayer": {"id": 24, "name": "SubOut"},
                    },
                },
            ]
        },
        "lineup": {
            "homeFormation": "4-3-3",
            "guestFormation": "4-4-2",
            "homePlayerList": [
                {"Id": 10, "name": "Forward", "siteX": 2, "siteY": 3, "age": 25}
            ],
            "homeBakPlayerList": [{"Id": 15, "name": "KeeperSub", "age": 28}],
            "guestPlayerList": [{"Id": 22, "name": "Def", "siteX": 1, "siteY": 1}],
            "guestBakPlayerList": [],
            "homeInjury": [{"Id": 99, "name": "Hurt", "injuryReson": "伤病"}],
            "guestInjury": [],
        },
        "playerTech": {
            "homeTeamDatas": {
                "teamId": 59,
                "playerTechInfo": [
                    {
                        "playerId": 10,
                        "playerName": "Forward",
                        "techInfos": [
                            {"infoKind": "Ranking", "infoValue": "0"},
                            {"infoKind": "PlayingTime", "infoValue": "0"},
                        ],
                    }
                ],
            },
            "guestTeamDatas": {
                "teamId": 348,
                "playerTechInfo": [
                    {
                        "playerId": 22,
                        "playerName": "Def",
                        "techInfos": [
                            {"infoKind": "Ranking", "infoValue": "6.85"},
                            {"infoKind": "PlayingTime", "infoValue": "70"},
                        ],
                    }
                ],
            },
        },
    }
    parsed = srct_deep.parse_stats_deep(_stats_html(real_payload), sid="3075316")
    by_period = {r["period"]: r for r in parsed["half_stats"]}
    assert set(by_period) == {"full", "first_half", "second_half"}
    assert by_period["full"]["home_possession"] == 58.0
    assert by_period["full"]["home_shots_on_target"] == 6.0
    assert by_period["first_half"]["home_npxg"] == pytest.approx(0.34)
    assert by_period["second_half"]["home_npxg"] == pytest.approx(0.70)
    assert by_period["full"]["away_red_minutes"] == 20
    # matchProcess skipped -> 4 real events
    assert [e["kind"] for e in parsed["events"]] == [
        "goal",
        "penalty_goal",
        "second_yellow",
        "sub",
    ]
    assert len(parsed["lineups"]) == 3
    assert parsed["lineups"][0]["team_id"] == "59"
    assert len(parsed["injuries"]) == 1
    assert parsed["injuries"][0]["reason"] == "伤病"
    assert len(parsed["player_ratings"]) == 2
    assert parsed["player_ratings"][0]["rating"] == 0.0
    assert parsed["player_ratings"][0]["minutes"] == 0
    assert parsed["player_ratings"][1]["rating"] == pytest.approx(6.85)
    assert parsed["player_ratings"][1]["minutes"] == 70


def test_build_srct_deep_silver_provenance_idempotency_and_corrupt_quarantine(
    tmp_path: Path,
) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.STATS_DATASET,
        "2880100",
        _stats_html(_rich_stats_payload()),
        ext=".html",
    )
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.DAY_DATASET,
        "2026-12-25",
        f"<table>{_ROW_EPL}</table>".encode("gb18030"),
        ext=".htm",
    )
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        "2789205@open",
        SAMPLE_ODDS_JS.encode("utf-8"),
        ext=".js",
    )
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        "2789205",
        SAMPLE_ODDS_JS.encode("utf-8"),
        ext=".js",
    )
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ANALYSIS_DATASET,
        "2789205",
        SAMPLE_ANALYSIS_BYTES,
        ext=".html",
    )
    # Write a corrupt gzip file directly to trigger zlib.error / EOFError quarantine.
    bad_path = store.raw_dir(srct.SRCT_PROVIDER, srct.STATS_DATASET) / "8888888.html.gz"
    bad_path.write_bytes(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03GARBAGE")

    first = srct_deep.build_srct_deep_silver(store)
    half_path = (
        store.silver_path(srct.SRCT_PROVIDER, srct_deep.HALF_STATS_DATASET)
        / "data.parquet"
    )
    first_rows = pq.read_table(half_path).to_pylist()
    second = srct_deep.build_srct_deep_silver(store)
    second_rows = pq.read_table(half_path).to_pylist()

    assert first.parse_failed_sids == ["8888888"]
    assert not bad_path.exists()  # Quarantined out of raw dir!
    assert first.day_halftime_rows == 1
    assert first.odds_entities_rows == 1
    entities_rows = pq.read_table(
        store.silver_path(srct.SRCT_PROVIDER, srct_deep.ODDS_ENTITIES_DATASET)
        / "data.parquet"
    ).to_pylist()
    assert [r["sid"] for r in entities_rows] == ["2789205"]
    assert first.analysis_deep_rows == 1
    assert second.day_halftime_rows == 1
    assert second.odds_entities_rows == 1
    assert second.analysis_deep_rows == 1

    assert len(first_rows) == 3
    assert first_rows == second_rows
    # Provenance must be raw_artifacts (recorded on ingest_raw) and identical on replay.
    assert first_rows[0]["timestamp_provenance"] == "raw_artifacts"
    for ds in (
        srct_deep.HALF_STATS_DATASET,
        srct_deep.EVENTS_DATASET,
        srct_deep.LINEUPS_DEEP_DATASET,
        srct_deep.INJURIES_DEEP_DATASET,
        srct_deep.PLAYER_RATINGS_DATASET,
        srct_deep.DAY_HALFTIME_DATASET,
        srct_deep.ODDS_ENTITIES_DATASET,
        srct_deep.ANALYSIS_DEEP_DATASET,
    ):
        assert (store.silver_path(srct.SRCT_PROVIDER, ds) / "_meta.json").is_file()

    # DuckDB bridge exposes the newly materialized views.
    db_path = corpus_duckdb.build_corpus_duckdb(store)
    with duckdb.connect(str(db_path), read_only=True) as con:
        views = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert {
        srct_deep.HALF_STATS_DATASET,
        srct_deep.DAY_HALFTIME_DATASET,
        srct_deep.ODDS_ENTITIES_DATASET,
        srct_deep.ANALYSIS_DEEP_DATASET,
    }.issubset(views)


def test_reconcile_fail_closed_and_detail_retirement_toggle() -> None:
    # Empty input must FAIL CLOSED.
    empty = srct_deep.reconcile_stats_vs_detail_coverage({}, {})
    assert empty.safe_to_retire_detail is False

    # Non-overlapping SIDs must FAIL CLOSED.
    non_overlap = srct_deep.reconcile_stats_vs_detail_coverage(
        {"B": {"lineups": [{"is_starter": True}], "events": [{"kind": "yellow"}]}},
        {"A": {"lineup": {"home_starters": ["p1"]}, "events": [{"kind": "goal"}]}},
    )
    assert non_overlap.safe_to_retire_detail is False
    assert non_overlap.missing_lineup_sids == ["A"]
    assert non_overlap.missing_event_sids == ["A"]

    # Missing away starters when detail has both sides must FAIL CLOSED.
    missing_away = srct_deep.reconcile_stats_vs_detail_coverage(
        {
            "A": {
                "lineups": [{"is_starter": True, "side": "home"}],
                "events": [{"kind": "goal"}],
            }
        },
        {
            "A": {
                "lineup": {"home_starters": ["h1"], "away_starters": ["a1"]},
                "events": [{"kind": "goal"}],
            }
        },
    )
    assert missing_away.safe_to_retire_detail is False
    assert missing_away.missing_lineup_sids == ["A"]

    # Matching home + away starters and events passes.
    ok = srct_deep.reconcile_stats_vs_detail_coverage(
        {
            "A": {
                "lineups": [
                    {"is_starter": True, "side": "home"},
                    {"is_starter": True, "side": "away"},
                ],
                "events": [{"kind": "goal"}],
            }
        },
        {
            "A": {
                "lineup": {"home_starters": ["h1"], "away_starters": ["a1"]},
                "events": [{"kind": "goal"}],
            }
        },
    )
    assert ok.safe_to_retire_detail is True

    # srct_shift._live_root falls back cleanly when srct_detail_url is empty.
    fallback_settings = Settings(
        _env_file=None,
        srct_detail_url="",
        srct_stats_url="https://live.srct.test/shijian/{sid}.htm",
    )
    assert srct_shift._live_root(fallback_settings) == "https://live.srct.test"

    # Default retires legacy HTML detail from _endpoint_specs.
    assert Settings().srct_fetch_legacy_detail is False
    with httpx.Client() as client:
        default_ds = {s.dataset for s in srct._endpoint_specs(client, Settings())}
        opt_in_ds = {
            s.dataset
            for s in srct._endpoint_specs(
                client, Settings(srct_fetch_legacy_detail=True)
            )
        }
    assert srct.DETAIL_DATASET not in default_ds
    assert srct.DETAIL_DATASET in opt_in_ds

    # srct_night probe set must exclude match_detail when legacy detail is retired.
    from goalx_backend.data.ingest import srct_night

    assert srct.DETAIL_DATASET not in srct_night._full_probe_datasets(
        include_legacy_detail=False
    )
    assert srct.DETAIL_DATASET in srct_night._full_probe_datasets(
        include_legacy_detail=True
    )


def test_unknown_event_source_is_not_zero_and_open_play_is_separate() -> None:
    raw = {
        "techStat": {
            "itemList": [
                {
                    "kind": "XGOPEN_PLAY",
                    "home": {"value": 1.35},
                    "away": {"value": 0.0},
                },
                {"kind": "XG", "home": {"value": 1.65}, "away": {"value": 1.22}},
                {"kind": "XGNON_PENALTY", "home": {"value": 1.19}},
            ]
        }
    }

    def row(**extra):
        return srct_deep.parse_stats_deep(_stats_html({**raw, **extra}), sid="1")[
            "half_stats"
        ][0]

    for missing in (
        row(),
        row(goalList=[]),
        row(events={}),
        row(events=[{"side": "home", "kind": "red"}]),
    ):
        assert missing["home_xg_open_play"] == 1.35
        assert missing["away_xg_open_play"] == 0.0
        assert missing["home_npxg_source"] == "native"
        assert missing["home_npxg"] == 1.19
        assert missing["away_npxg"] is None
        assert missing["home_red_minutes"] is None
    complete = row(events={"eventList": []})
    assert complete["home_red_minutes"] == 0
    assert complete["away_npxg_source"] == "estimated"
    assert complete["away_npxg"] == 1.22


def test_half_read_versions_unknown_and_unioned_minutes() -> None:
    from datetime import UTC, datetime

    from goalx_backend.data.kernel_reads import _rolling_prior_half_npxg

    cut = datetime(2026, 10, 29, tzinfo=UTC)
    with duckdb.connect() as con:
        con.execute("""create table fixture_universe AS select '1' sid,
        timestamp '2026-10-23 19:00:00' kickoff,'H'
        as home,'A' as away;
        create table srct_half_stats(sid varchar,period varchar,has_xg boolean,
        home_npxg double,away_npxg double,home_red_minutes int,
        away_red_minutes int,fetched_at varchar);
        insert into srct_half_stats values
        ('1','first_half',true, 8,4,0,0,'2026-10-23T17:00:00Z'),
        ('1','first_half',true,1,2,15,0,'2026-10-24T17:00:00Z'),
        ('1','second_half',true,3,2,45,NULL,'2026-10-24T17:00:00Z'),
        ('1','second_half',true,7,2,0,0,'2026-10-29T00:00:01Z'),
        ('1','full',true,4,4,60,0,'2026-10-24T17:00:00Z')""")
        values = _rolling_prior_half_npxg(
            con,
            {"fixture_universe", "srct_half_stats"},
            target_sid="2",
            home_names=["H"],
            away_names=["A"],
            kickoff_utc=cut,
            as_of_utc=cut,
        )
        assert values == (1, 3, 2, 2, 60, None)
