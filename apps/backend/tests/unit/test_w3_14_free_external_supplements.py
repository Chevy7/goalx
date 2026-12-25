"""Ticket 14 (D-3): FotMob supplement, extra 10y CSV leagues, pre-match weather."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pyarrow.parquet as pq
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import fdhist, fotmob, weather


def _fotmob_payload() -> bytes:
    return json.dumps(
        {
            "expected_goals": {"home": 0.0, "away": 1.35},
            "content": {
                "lineup": {
                    "homeTeam": {
                        "isPredicted": True,
                        "starters": [
                            {
                                "id": 101,
                                "name": "Keeper A",
                                "position": "GK",
                                "rating": 7.1,
                            }
                        ],
                        "unavailable": [
                            {
                                "id": 202,
                                "name": "Striker B",
                                "reason": "Hamstring",
                                "expectedReturn": "2027-01-10",
                            }
                        ],
                    },
                    "awayTeam": {
                        "isPredicted": True,
                        "starters": [],
                        "unavailable": [],
                    },
                },
                "stats": {
                    "Periods": {
                        "All": {
                            "stats": [
                                {
                                    "stats": [
                                        {
                                            "key": "expected_goals_on_target",
                                            "stats": [0.42, 1.18],
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                },
            },
        }
    ).encode("utf-8")


def test_fotmob_collect_rate_limit_and_silver_replay(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        mid = req.url.params["matchId"]
        calls.append(mid)
        if mid == "200":
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, content=_fotmob_payload())

    settings = Settings(_env_file=None, corpus_root=tmp_path / "corpus")
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            stats = fotmob.collect_match_details(
                store,
                settings,
                client,
                ["100", "200", "300"],
                sid_map={"100": "88001"},
                min_interval_seconds=0.0,
            )
            assert stats.fetched == 1
            assert stats.stopped == "rate_limited"
            assert calls == ["100", "200"]

            # Re-run skips cached match 100.
            stats2 = fotmob.collect_match_details(
                store, settings, client, ["100"], min_interval_seconds=0.0
            )
            assert stats2.cached == 1
            assert stats2.requested == 0

        # Inject corrupt gzip file to verify quarantine isolation.
        bad = store.raw_dir(fotmob.FOTMOB_PROVIDER, fotmob.MATCH_DETAILS_DATASET) / (
            "999.json.gz"
        )
        bad.write_bytes(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03BAD")

        rep1 = fotmob.build_fotmob_silver(store)
        xg_path = (
            store.silver_path(fotmob.FOTMOB_PROVIDER, fotmob.XG_DATASET)
            / "data.parquet"
        )
        rows1 = pq.read_table(xg_path).to_pylist()
        rep2 = fotmob.build_fotmob_silver(store)
        rows2 = pq.read_table(xg_path).to_pylist()
        assert rep1.failed_ids == ["999"]
        assert not bad.exists()
        assert rep1.lineup_rows == 1
        assert rep1.injury_rows == 1
        assert rep1.xg_rows == 1
        assert rep2.xg_rows == 1
        assert rows1 == rows2
        # Zero xG value preserved AND sid recovered from bronze envelope!
        assert rows1[0]["sid"] == "88001"
        assert rows1[0]["home_xg"] == 0.0
        assert rows1[0]["away_xgot"] == 1.18
        assert rows1[0]["timestamp_provenance"] == "raw_artifacts"
    finally:
        store.close()


def test_fdhist_extra_10y_csv_importer(db: sqlite3.Connection) -> None:
    csv_text = (
        "\ufeffCountry,League,Season,Date,Time,Home,Away,HG,AG,Res,"
        "HTHG,HTAG,PSCH,PSCD,PSCA,PH,PD,PA,AvgCH,AvgCD,AvgCA,BFECH,BFECD\n"
        "Japan,J-League,2014,10/05/2014,12:00,OldA,OldB,1,0,H,"
        "0,0,1.9,3.4,4.1,,,,1.95,3.3,3.9,,\n"
        "Japan,J-League,2024,18/05/2024,10:00,Urawa,Kashima,2,1,H,"
        "1,0,2.1,3.3,3.6,,,,2.12,3.25,3.5,2.08,3.40\n"
        "USA,MLS,2024/2025,20/05/2024,01:00,LAFC,Seattle,1,1,D,"
        "0,1,,,,1.8,3.6,4.2,1.82,3.5,4.1,,\n"
    )
    rows, skipped = fdhist.parse_extra_csv(csv_text, "JPN", min_year=2016)
    assert skipped == 1  # 2014 filtered out by 10y window
    assert len(rows) == 2
    assert rows[0]["psc_home"] == 2.1
    assert rows[0]["htr"] == "H"
    # BFECH/BFECD are 1X2 — must NOT pollute AH closing columns!
    assert rows[0]["bfe_ahc_home"] is None
    assert rows[0]["bfe_ahc_away"] is None
    # Non-closing PH falls into psh_home, NOT psc_home!
    assert rows[1]["psc_home"] is None
    assert rows[1]["psh_home"] == 1.8
    assert rows[1]["season"] == "2425"

    stats = fdhist.import_extra_leagues(
        db,
        Settings(_env_file=None),
        None,
        competitions=("JPN", "MISSING"),
        fetch=lambda url: (
            (_ for _ in ()).throw(httpx.HTTPError("404"))
            if "MISSING" in url
            else csv_text
        ),
        sleeper=lambda _s: None,
    )
    assert stats.rows == 2
    assert stats.failed_files == 1
    assert rs_store.hist_match_stats(db)["total"] == 2


def test_weather_stadium_pit_guard_and_duckdb_views(tmp_path: Path) -> None:
    azteca = weather.resolve_stadium("Estadio Azteca")
    dome = weather.resolve_stadium("Sapporo Dome")
    assert azteca is not None
    assert azteca.elevation_m == 2200.0
    assert dome is not None
    assert dome.roof_type == "closed"

    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    kickoff = (now + timedelta(hours=4)).isoformat(timespec="seconds")

    # Strict PIT guard rejections.
    assert weather.validate_prematch_forecast(
        forecast_issued_at=now.isoformat(),
        kickoff_utc=kickoff,
        observation_kind="actual",
    ) == (False, "postmatch_observation_rejected")
    assert weather.validate_prematch_forecast(
        forecast_issued_at=now.replace(tzinfo=None).isoformat(), kickoff_utc=kickoff
    ) == (False, "invalid_or_naive_timestamp")
    assert weather.validate_prematch_forecast(
        forecast_issued_at=(now + timedelta(hours=5)).isoformat(), kickoff_utc=kickoff
    ) == (False, "issued_after_kickoff")

    payload = json.dumps(
        {
            "hourly": {
                "time": [(now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")],
                "temperature_2m": [8.5],
                "precipitation": [4.2],
                "wind_gusts_10m": [42.0],
                "weather_code": [61],
            }
        }
    ).encode()
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        return httpx.Response(200, content=payload)

    settings = Settings(_env_file=None, corpus_root=tmp_path / "corpus")
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            rep = weather.collect_prematch_weather(
                store,
                settings,
                client,
                [
                    ("fx_open", "Estadio Azteca", kickoff),
                    ("fx_dome", "Sapporo Dome", kickoff),
                    ("fx_post", "Anfield", (now - timedelta(hours=1)).isoformat()),
                    ("fx_unknown", "No Such Stadium", kickoff),
                ],
                now_fn=lambda: now,
            )
        assert rep.fetched == 2
        assert rep.skipped_postmatch == 1
        assert rep.unmatched_stadium == 1
        assert len(calls) == 2  # Post-kickoff & unknown made 0 HTTP requests!

        # Incremental post-kickoff run must NOT wipe earlier pre-match forecasts!
        weather.collect_prematch_weather(
            store,
            settings,
            httpx.Client(transport=httpx.MockTransport(handler)),
            [("fx_late", "Anfield", (now - timedelta(hours=1)).isoformat())],
            now_fn=lambda: now,
        )
        p = (
            store.silver_path(weather.WEATHER_PROVIDER, weather.FORECAST_DATASET)
            / "data.parquet"
        )
        by_key = {r["fixture_key"]: r for r in pq.read_table(p).to_pylist()}
        assert set(by_key) == {"fx_open", "fx_dome"}
        assert by_key["fx_open"]["effective_precipitation_mm"] == 4.2
        assert by_key["fx_dome"]["precipitation_mm"] == 4.2  # raw retained
        assert by_key["fx_dome"]["effective_precipitation_mm"] == 0.0  # roof closed
        assert by_key["fx_dome"]["effective_wind_gusts_kmh"] == 0.0
        assert by_key["fx_open"]["forecast_hour_utc"].endswith("+00:00")

        # Ensure DuckDB bridge exposes all 4 new views cleanly.
        fotmob.build_fotmob_silver(store)
        db_path = corpus_duckdb.build_corpus_duckdb(store)
        with duckdb.connect(str(db_path), read_only=True) as con:
            views = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        assert {
            fotmob.EXPECTED_LINEUPS_DATASET,
            fotmob.INJURIES_DATASET,
            fotmob.XG_DATASET,
            weather.FORECAST_DATASET,
        }.issubset(views)
    finally:
        store.close()
    with pytest.raises(ValueError, match="postmatch_observation_rejected"):
        weather.parse_open_meteo_forecast(
            payload,
            fixture_key="bad",
            kickoff_utc=kickoff,
            forecast_issued_at=now.isoformat(),
            stadium=azteca,
            observation_kind="actual",
        )
