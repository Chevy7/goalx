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
from goalx_backend.data.ingest import fdhist, fotmob, polymarket, weather


@pytest.fixture(autouse=True)
def _pin_polymarket_disk_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(polymarket, "_default_disk_free_bytes", lambda _p: 1 << 40)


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


def _seed_linked_fixture(db: sqlite3.Connection, now: datetime) -> tuple[int, str]:
    from goalx_backend.data import fixtures as fx_store

    kickoff = (now + timedelta(hours=6)).isoformat(timespec="seconds")
    comp_id = fx_store.upsert_competition(db, "EPL")
    home_id = fx_store.upsert_team(db, "Anfield")
    away_id = fx_store.upsert_team(db, "Arsenal")
    fx_id = fx_store.upsert_fixture(db, comp_id, kickoff, home_id, away_id)
    confirmed_ts = now.isoformat(timespec="seconds")
    db.executemany(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, status, method,
            contract_semantics, confirmed_at, mapped_at
        ) VALUES (?, ?, ?, 'linked', 'manual', ?, ?, ?)
        """,
        [
            (fx_id, "srct", "77001", "moneyline", confirmed_ts, confirmed_ts),
            (fx_id, "polymarket", "pm-1", "ft_1x2_yes", confirmed_ts, confirmed_ts),
            (fx_id, "fotmob", "fm-1", "match", confirmed_ts, confirmed_ts),
        ],
    )
    db.commit()
    return fx_id, kickoff


def test_wave_a_link_queries_and_srct_deep_run(
    db: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Wave A link queries and srct_deep_silver_run build/skip/force lifecycle."""
    from goalx_backend import tasks
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import mapping
    from goalx_backend.data.ingest import srct_deep

    now = datetime.now(UTC)
    fx_id, _ = _seed_linked_fixture(db, now)

    assert mapping.confirmed_polymarket_links(db) == {"pm-1": (fx_id, "ft_1x2_yes")}
    assert mapping.listed_polymarket_srct_sids(db) == frozenset({"77001"})
    assert mapping.confirmed_external_links(db, "fotmob") == {"fm-1": "77001"}
    upcoming = fx_store.upcoming_fixtures_within(
        db,
        now.isoformat(timespec="seconds"),
        (now + timedelta(hours=24)).isoformat(timespec="seconds"),
    )
    assert [int(r["fixture_id"]) for r in upcoming] == [fx_id]

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        polymarket_enabled=True,
    )
    r1 = tasks.srct_deep_silver_run(settings=settings)
    assert r1["mode"] == "built"
    assert Path(str(r1["duckdb"])).is_file()
    store = CorpusStore(settings.corpus_root)
    try:
        for ds in srct_deep.ALL_DEEP_DATASETS:
            assert (store.silver_path("srct", ds) / "data.parquet").is_file()
    finally:
        store.close()
    assert tasks.srct_deep_silver_run(settings=settings) == {
        "mode": "skip",
        "reason": "up_to_date",
    }
    assert tasks.srct_deep_silver_run(force=True, settings=settings)["mode"] == "built"


def test_wave_a_external_sync_wrappers(
    db: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave A polymarket/fotmob/weather task wrappers handle ok and HTTP error."""
    from contextlib import contextmanager

    from goalx_backend import tasks

    @contextmanager
    def _fake_conn(*_args: object, **_kwargs: object):
        yield db

    monkeypatch.setattr(tasks, "task_conn", _fake_conn)
    now = datetime.now(UTC)
    _seed_linked_fixture(db, now)
    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        polymarket_enabled=True,
    )

    def pm_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith(("/events", "/markets")):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ev-1",
                        "title": "Arsenal vs Chelsea",
                        "markets": [
                            {
                                "id": "pm-1",
                                "question": "Anfield vs Arsenal",
                                "conditionId": "0xabc",
                                "clobTokenIds": '["tok-1"]',
                                "active": True,
                                "closed": False,
                            }
                        ],
                    }
                ],
            )
        return httpx.Response(
            200,
            json={
                "asset_id": "tok-1",
                "timestamp": "1798284233738",
                "bids": [{"price": "0.52", "size": "100"}],
                "asks": [{"price": "0.54", "size": "100"}],
            },
        )

    assert weather.resolve_stadium("阿斯顿维拉") is not None
    assert weather.resolve_stadium("曼彻斯特联") is not None

    with httpx.Client(transport=httpx.MockTransport(pm_handler)) as pm_client:
        pm_res = tasks.polymarket_shadow_sync(
            limit=5, settings=settings, client=pm_client
        )
    assert pm_res["status"] == "ok"
    assert pm_res["markets"] == 1
    assert pm_res["orderbooks"] == 1

    empty_store = CorpusStore(tmp_path / "corpus_pm_empty")
    try:
        with httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="down"))
        ) as pm_bad_client:
            pm_deg = polymarket.collect_public_polymarket_snapshots(
                empty_store, settings, pm_bad_client
            )
        assert pm_deg["status"] == "degraded"
        assert (
            empty_store.silver_path("polymarket", "polymarket_markets")
            / "obs_date=1970-01-01"
            / "part-bootstrap.parquet"
        ).is_file()
    finally:
        empty_store.close()

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=_fotmob_payload())
        )
    ) as fm_client:
        fm_res = tasks.fotmob_sync(settings=settings, client=fm_client)
    assert isinstance(fm_res["fetch"], dict)
    assert fm_res["fetch"]["fetched"] == 1
    assert isinstance(fm_res["silver"], dict)
    assert fm_res["silver"]["lineup_rows"] == 1

    weather_body = json.dumps(
        {
            "hourly": {
                "time": [(now + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M")],
                "temperature_2m": [11.0],
                "precipitation": [0.0],
                "wind_gusts_10m": [15.0],
                "weather_code": [0],
            }
        }
    ).encode()
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=weather_body)
        )
    ) as w_client:
        w_res = tasks.weather_sync(settings=settings, client=w_client)
    assert w_res["fetched"] == 1
