"""Ticket 02 tests: lock-free DuckDB concurrency, bi-temporal Silver, monthly Bronze."""

from __future__ import annotations

import multiprocessing
import multiprocessing.synchronize
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import httpx
import polars as pl
import pytest

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    fotmob,
    polymarket,
    srct,
    srct_deep,
    srct_odds,
    weather,
)
from goalx_backend.db import connect, migrate


def _reader_loop(
    corpus_root_str: str,
    db_path_str: str,
    ready_event: multiprocessing.synchronize.Event,
    stop_event: multiprocessing.synchronize.Event,
    result_queue: multiprocessing.Queue[dict[str, object]],
) -> None:
    settings = Settings(
        _env_file=None,
        db_path=Path(db_path_str),
        corpus_root=Path(corpus_root_str),
    )
    reads = 0
    errors: list[str] = []
    max_pm_rows = 0
    max_wx_rows = 0
    ready_event.set()
    try:
        while not stop_event.is_set() or reads < 3:
            try:
                con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
                try:
                    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
                    if polymarket.MARKETS_DATASET in tables:
                        row = con.execute(
                            f"SELECT count(*) FROM {polymarket.MARKETS_DATASET}"
                        ).fetchone()
                        max_pm_rows = max(max_pm_rows, int(row[0]) if row else 0)
                    if weather.FORECAST_DATASET in tables:
                        row = con.execute(
                            f"SELECT count(*) FROM {weather.FORECAST_DATASET}"
                        ).fetchone()
                        max_wx_rows = max(max_wx_rows, int(row[0]) if row else 0)
                    reads += 1
                finally:
                    con.close()
            except duckdb.Error as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        result_queue.put(
            {
                "reads": reads,
                "errors": errors,
                "max_pm_rows": max_pm_rows,
                "max_wx_rows": max_wx_rows,
            }
        )


def _writer_loop(
    corpus_root_str: str,
    db_path_str: str,
    ready_event: multiprocessing.synchronize.Event,
    error_queue: multiprocessing.Queue[str],
) -> None:
    ready_event.wait(timeout=10.0)
    corpus_root = Path(corpus_root_str)
    settings = Settings(
        _env_file=None,
        db_path=Path(db_path_str),
        corpus_root=corpus_root,
        polymarket_enabled=True,
    )
    store = CorpusStore(corpus_root)
    now = datetime.now(UTC)
    kickoff = (now + timedelta(hours=6)).isoformat(timespec="seconds")
    try:
        for i in range(4):
            ts = now + timedelta(minutes=i)
            pm_root = store.silver_path(
                polymarket.POLYMARKET_PROVIDER, polymarket.MARKETS_DATASET
            )
            had_pm = corpus_duckdb.has_dataset_parquet(
                store, polymarket.POLYMARKET_PROVIDER, polymarket.MARKETS_DATASET
            )
            part_dir = pm_root / f"obs_date={ts.strftime('%Y-%m-%d')}"
            part_dir.mkdir(parents=True, exist_ok=True)
            tmp_part = part_dir / f".part-{i}.parquet.tmp"
            pl.DataFrame(
                {
                    "market_id": [f"m-{i}"],
                    "fixture_id": [100 + i],
                    "outcome": ["h"],
                    "title": [f"Match {i}"],
                    "observed_at": [ts.isoformat(timespec="seconds")],
                }
            ).write_parquet(tmp_part)
            tmp_part.replace(part_dir / f"part-{i}.parquet")
            if not had_pm:
                corpus_duckdb.maybe_init_persistent_views(
                    store,
                    transitioned_datasets=[
                        (polymarket.POLYMARKET_PROVIDER, polymarket.MARKETS_DATASET)
                    ],
                )

            had_wx = corpus_duckdb.has_dataset_parquet(
                store, weather.WEATHER_PROVIDER, weather.FORECAST_DATASET
            )
            wx_root = store.silver_path(
                weather.WEATHER_PROVIDER, weather.FORECAST_DATASET
            )
            wx_root.mkdir(parents=True, exist_ok=True)
            tmp_wx = wx_root / f".data-{i}.parquet.tmp"
            pl.DataFrame(
                {
                    "fixture_key": [f"fx-{j}" for j in range(i + 1)],
                    "kickoff_utc": [kickoff] * (i + 1),
                    "effective_precipitation_mm": [0.5] * (i + 1),
                }
            ).write_parquet(tmp_wx)
            tmp_wx.replace(wx_root / "data.parquet")
            if not had_wx:
                corpus_duckdb.maybe_init_persistent_views(
                    store,
                    transitioned_datasets=[
                        (weather.WEATHER_PROVIDER, weather.FORECAST_DATASET)
                    ],
                )
        # Verify final settings read does not error.
        assert settings.corpus_root == corpus_root
    except Exception as exc:  # pragma: no cover - surfaced in assertion
        error_queue.put(f"{type(exc).__name__}: {exc}")
    finally:
        store.close()


def test_multiprocess_lockfree_readers_and_shard_writers_zero_io_error(
    tmp_path: Path,
) -> None:
    """Process A reads via connect_lockfree while Process B appends PM/Weather."""
    corpus_root = tmp_path / "corpus"
    db_path = tmp_path / "goalx.db"
    settings = Settings(_env_file=None, db_path=db_path, corpus_root=corpus_root)
    conn = connect(db_path)
    try:
        migrate(conn)
    finally:
        conn.close()

    store = CorpusStore(corpus_root)
    try:
        store.ensure_tree()
        # Seed one existing dataset so persistent corpus.duckdb already exists.
        seed_dir = (
            store.silver_path(srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
            / "season=2026-27"
            / "competition=EPL"
        )
        seed_dir.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"sid": ["1"], "market": ["1x2"]}).write_parquet(
            seed_dir / "data.parquet"
        )
        corpus_duckdb.build_corpus_duckdb(store)
    finally:
        store.close()

    ctx = multiprocessing.get_context("spawn")
    ready_event = ctx.Event()
    stop_event = ctx.Event()
    result_queue: multiprocessing.Queue[dict[str, object]] = ctx.Queue()
    error_queue: multiprocessing.Queue[str] = ctx.Queue()

    reader_proc = ctx.Process(
        target=_reader_loop,
        args=(str(corpus_root), str(db_path), ready_event, stop_event, result_queue),
    )
    writer_proc = ctx.Process(
        target=_writer_loop,
        args=(str(corpus_root), str(db_path), ready_event, error_queue),
    )
    reader_proc.start()
    writer_proc.start()
    writer_proc.join(timeout=20)
    stop_event.set()
    reader_proc.join(timeout=20)

    assert writer_proc.exitcode == 0
    assert reader_proc.exitcode == 0
    writer_errors = []
    while not error_queue.empty():
        writer_errors.append(error_queue.get_nowait())
    assert writer_errors == []

    stats = result_queue.get(timeout=5)
    assert stats["errors"] == []
    assert int(str(stats["reads"])) >= 1

    # Fresh lock-free checkout MUST immediately see all newly appended shards.
    con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
    try:
        assert con.execute(
            f"SELECT count(*) FROM {polymarket.MARKETS_DATASET}"
        ).fetchone() == (4,)
        assert con.execute(
            f"SELECT count(*) FROM {weather.FORECAST_DATASET}"
        ).fetchone() == (4,)
    finally:
        con.close()


def test_sync_tasks_skip_persistent_duckdb_when_shards_exist_or_lock_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sync tasks never call build_corpus_duckdb when shards existed or lock busy."""
    corpus_root = tmp_path / "corpus"
    db_path = tmp_path / "goalx.db"
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        corpus_root=corpus_root,
        polymarket_enabled=True,
    )
    from contextlib import contextmanager

    conn = connect(db_path)
    try:
        migrate(conn)
    finally:
        conn.close()

    @contextmanager
    def _fake_conn(*_args: object, **_kwargs: object):
        c = connect(db_path)
        try:
            yield c
        finally:
            c.close()

    monkeypatch.setattr(tasks, "task_conn", _fake_conn)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)

    store = CorpusStore(corpus_root)
    store.ensure_tree()
    try:
        # Pre-seed parquet shards so datasets already existed.
        for provider, dataset in (
            (polymarket.POLYMARKET_PROVIDER, polymarket.MARKETS_DATASET),
            (polymarket.POLYMARKET_PROVIDER, polymarket.ORDERBOOK_DATASET),
            (polymarket.POLYMARKET_PROVIDER, polymarket.TRADES_DATASET),
            (fotmob.FOTMOB_PROVIDER, fotmob.EXPECTED_LINEUPS_DATASET),
            (fotmob.FOTMOB_PROVIDER, fotmob.INJURIES_DATASET),
            (fotmob.FOTMOB_PROVIDER, fotmob.XG_DATASET),
            (weather.WEATHER_PROVIDER, weather.FORECAST_DATASET),
        ):
            d = store.silver_path(provider, dataset)
            d.mkdir(parents=True, exist_ok=True)
            pl.DataFrame({"x": [1]}).write_parquet(d / "data.parquet")

        build_mock = MagicMock()
        monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", build_mock)
        monkeypatch.setattr(
            polymarket,
            "collect_public_polymarket_snapshots",
            lambda *a, **kw: {"ok": 1},
        )
        monkeypatch.setattr(
            fotmob,
            "collect_match_details",
            lambda *a, **kw: fotmob.FotmobCollectStats(),
        )
        monkeypatch.setattr(
            fotmob,
            "build_fotmob_silver",
            lambda *a, **kw: fotmob.FotmobSilverReport(),
        )
        monkeypatch.setattr(
            weather,
            "collect_prematch_weather",
            lambda *a, **kw: weather.WeatherCollectReport(),
        )

        client = httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))
        )
        try:
            tasks.polymarket_shadow_sync(settings=settings, client=client)
            tasks.fotmob_sync(settings=settings, client=client)
            tasks.weather_sync(settings=settings, client=client)
        finally:
            client.close()
        assert build_mock.call_count == 0
    finally:
        store.close()


def test_maybe_init_persistent_views_skips_when_remat_lock_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transition from 0 -> 1 shard while remat lock is held MUST skip rebuild."""
    build_mock = MagicMock()
    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", build_mock)
    locked_store = CorpusStore(tmp_path / "corpus_locked")
    locked_store.ensure_tree()
    try:
        assert (
            locked_store.try_acquire_remat_lock(
                stale_after_seconds=3600, run_token="other-holder"
            )
            is None
        )
        d = locked_store.silver_path(weather.WEATHER_PROVIDER, weather.FORECAST_DATASET)
        d.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"x": [1]}).write_parquet(d / "data.parquet")
        result = corpus_duckdb.maybe_init_persistent_views(
            locked_store,
            transitioned_datasets=[
                (weather.WEATHER_PROVIDER, weather.FORECAST_DATASET)
            ],
        )
        assert result is None
        assert build_mock.call_count == 0
    finally:
        locked_store.release_remat_lock("other-holder")
        locked_store.close()


def _odds_bronze_envelope(
    sid: str, fetched_at: str, price_h: str = "2.10"
) -> dict[str, object]:
    return {
        "provider": srct.SRCT_PROVIDER,
        "dataset": srct.ODDS_DATASET,
        "sid": sid,
        "fetched_at": fetched_at,
        "parser_version": srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        "raw_sha": f"sha-{sid}-{price_h}",
        "payload": {
            "game": ["47|g1|SharpBook|2.10|3.30|3.40"],
            "game_detail": [f"g1^{price_h}|3.30|3.40|12-27 16:28|0.95|0.95|0.95|2026"],
        },
    }


def test_bitemporal_odds_rewrite_preserves_first_materialized_and_filters_pit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-A2: rewrite preserves original first_materialized_at and PIT filters it."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    corpus_root = tmp_path / "corpus"
    db_path = tmp_path / "goalx.db"
    settings = Settings(_env_file=None, db_path=db_path, corpus_root=corpus_root)
    store = CorpusStore(corpus_root)
    store.ensure_tree()
    try:
        kickoff = datetime(2026, 12, 27, 20, 0, 0)
        meta = {
            "3001": {"sid": "3001", "kickoff": kickoff, "league": "EPL"},
            "3002": {"sid": "3002", "kickoff": kickoff, "league": "EPL"},
        }
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            [_odds_bronze_envelope("3001", "2026-12-27T08:29:40+00:00", "2.10")],
        )
        # First materialization at 16:39:10 CST (08:39:10 UTC).
        monkeypatch.setattr(
            srct_odds, "utc_now_iso", lambda: "2026-12-27T08:39:10+00:00"
        )
        srct_odds.build_odds_change_events(store, meta=meta)

        part_file = (
            store.silver_path(srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
            / "season=2026-27"
            / "competition=EPL"
            / "data.parquet"
        )
        rows1 = pq.read_table(part_file).to_pylist()
        assert len(rows1) == 1
        assert rows1[0]["first_materialized_at"] == "2026-12-27T08:39:10+00:00"

        # Add sid=3002 to the same partition and rewrite at 17:10:00 CST (09:10:00 UTC).
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            [_odds_bronze_envelope("3002", "2026-12-27T09:05:00+00:00", "1.95")],
        )
        monkeypatch.setattr(
            srct_odds, "utc_now_iso", lambda: "2026-12-27T09:10:00+00:00"
        )
        srct_odds.build_odds_change_events(store, meta=meta)

        rows2 = {r["sid"]: r for r in pq.read_table(part_file).to_pylist()}
        assert rows2["3001"]["first_materialized_at"] == "2026-12-27T08:39:10+00:00"
        assert rows2["3002"]["first_materialized_at"] == "2026-12-27T09:10:00+00:00"

        # Bi-temporal filter at T = 16:33:00 CST (08:33:00 UTC) excludes sid=3001.
        cutoff = "2026-12-27T08:33:00+00:00"
        assert (
            silver.classify_bitemporal_visibility(
                rows2["3001"]["observed_at"],
                rows2["3001"]["first_materialized_at"],
                cutoff,
            )
            == "post_cutoff_materialized"
        )
        assert (
            silver.is_bitemporal_visible(
                rows2["3001"]["observed_at"],
                rows2["3001"]["first_materialized_at"],
                cutoff,
            )
            is False
        )
        assert (
            silver.is_bitemporal_visible(
                rows2["3001"]["observed_at"],
                rows2["3001"]["first_materialized_at"],
                "2026-12-27T08:40:00+00:00",
            )
            is True
        )
        # Legacy row with first_materialized_at=None is explicitly unrecorded.
        assert (
            silver.classify_bitemporal_visibility(
                rows2["3001"]["observed_at"], None, cutoff
            )
            == "legacy_unrecorded"
        )
        assert (
            silver.is_bitemporal_visible(rows2["3001"]["observed_at"], None, cutoff)
            is False
        )

        # Legacy shard WITHOUT first_materialized_at column alongside new shard:
        # hive partition columns (season, competition) preserved and legacy reads NULL.
        legacy_dir = (
            store.silver_path(srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
            / "season=2025-26"
            / "competition=LL"
        )
        legacy_dir.mkdir(parents=True, exist_ok=True)
        legacy_schema = pa.schema(
            [f for f in srct_odds._ODDS_SCHEMA if f.name != "first_materialized_at"]
        )
        legacy_row = {k: v for k, v in rows1[0].items() if k != "first_materialized_at"}
        legacy_row["sid"] = "2999"
        pq.write_table(
            pa.Table.from_pylist([legacy_row], schema=legacy_schema),
            legacy_dir / "data.parquet",
        )

        con = corpus_duckdb.connect_lockfree(settings, attach_sqlite=False)
        try:
            queried = con.execute(
                f"SELECT sid, season, competition, first_materialized_at "
                f"FROM {srct_odds.ODDS_DATASET} ORDER BY sid"
            ).fetchall()
        finally:
            con.close()
        by_sid = {r[0]: r for r in queried}
        assert by_sid["2999"] == ("2999", "2025-26", "LL", None)
        assert by_sid["3001"] == (
            "3001",
            "2026-27",
            "EPL",
            "2026-12-27T08:39:10+00:00",
        )
        assert by_sid["3002"] == (
            "3002",
            "2026-27",
            "EPL",
            "2026-12-27T09:10:00+00:00",
        )
    finally:
        store.close()


def test_bitemporal_srct_deep_rewrite_preserves_existing_stamps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """srct_deep preserves first_materialized_at per row key across rebuilds."""
    import json

    import pyarrow.parquet as pq

    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    store.ensure_tree()

    def _stats_bytes(xg: float) -> bytes:
        payload = {
            "techStat": {
                "itemList": [
                    {
                        "kind": "EXPECTED_GOALS",
                        "home": {"value": str(xg)},
                        "away": {"value": "0.8"},
                    }
                ]
            },
            "events": {"eventList": []},
        }
        return f"<script>var jsonData = {json.dumps(payload)};</script>".encode()

    try:
        store.ingest_raw(
            srct.SRCT_PROVIDER,
            srct.STATS_DATASET,
            "4001",
            _stats_bytes(1.5),
            ext=".html",
        )
        monkeypatch.setattr(
            srct_deep, "utc_now_iso", lambda: "2026-12-27T08:00:00+00:00"
        )
        srct_deep.build_srct_deep_silver(store)

        store.ingest_raw(
            srct.SRCT_PROVIDER,
            srct.STATS_DATASET,
            "4002",
            _stats_bytes(2.1),
            ext=".html",
        )
        monkeypatch.setattr(
            srct_deep, "utc_now_iso", lambda: "2026-12-27T09:00:00+00:00"
        )
        srct_deep.build_srct_deep_silver(store)

        half_path = (
            store.silver_path(srct.SRCT_PROVIDER, srct_deep.HALF_STATS_DATASET)
            / "data.parquet"
        )
        rows = {
            (r["sid"], r["period"]): r for r in pq.read_table(half_path).to_pylist()
        }
        assert (
            rows[("4001", "full")]["first_materialized_at"]
            == "2026-12-27T08:00:00+00:00"
        )
        assert (
            rows[("4002", "full")]["first_materialized_at"]
            == "2026-12-27T09:00:00+00:00"
        )
    finally:
        store.close()


def test_monthly_bronze_sharding_orders_dedupes_and_preserves_legacy(
    tmp_path: Path,
) -> None:
    """Legacy single file + YYYY-MM shards iterate in order without touching legacy."""
    import json

    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    store.ensure_tree()
    try:
        provider = polymarket.POLYMARKET_PROVIDER
        dataset = polymarket.ORDERBOOK_DATASET
        ver = polymarket.POLYMARKET_SILVER_VERSION

        # Legacy single file written first; snapshot exact bytes to assert RPO=0.
        dup_env: dict[str, object] = {
            "provider": provider,
            "dataset": dataset,
            "sid": "legacy-dup",
            "fetched_at": "2026-11-01T00:00:00+00:00",
            "parser_version": ver,
            "raw_sha": "sha-dup",
            "payload": {"v": 1},
        }
        store.append_bronze(
            provider,
            dataset,
            [
                {
                    "provider": provider,
                    "dataset": dataset,
                    "sid": "legacy-1",
                    "fetched_at": "2026-10-15T00:00:00+00:00",
                    "parser_version": ver,
                    "raw_sha": "sha-l1",
                    "payload": {"v": 1},
                },
                dup_env,
            ],
        )
        legacy_path = store.bronze_path(provider, dataset)
        original_legacy_bytes = legacy_path.read_bytes()
        anchor_before = store.bronze_anchor(provider, dataset)

        # Unrelated sibling dataset sharing prefix must never leak into iteration.
        store.append_bronze(
            provider,
            f"{dataset}_extra",
            [
                {
                    "provider": provider,
                    "dataset": f"{dataset}_extra",
                    "sid": "sibling-1",
                    "fetched_at": "2026-11-10T00:00:00+00:00",
                    "parser_version": ver,
                    "raw_sha": "sha-sib",
                    "payload": {},
                }
            ],
            shard_monthly=True,
        )

        # Append monthly-sharded rows including:
        # - duplicate envelope matching legacy-dup
        # - UTC 2026-10 via +08:00 timestamp (2026-11-01T02:00:00+08:00)
        # - 2026-11 and 2026-12 rows in reverse order
        store.append_bronze(
            provider,
            dataset,
            [
                dict(dup_env),
                {
                    "provider": provider,
                    "dataset": dataset,
                    "sid": "m-dec",
                    "fetched_at": "2026-12-01T08:00:00+00:00",
                    "parser_version": ver,
                    "raw_sha": "sha-dec",
                    "payload": {"v": 2},
                },
                {
                    "provider": provider,
                    "dataset": dataset,
                    "sid": "m-nov",
                    "fetched_at": "2026-11-15T12:00:00+00:00",
                    "parser_version": ver,
                    "raw_sha": "sha-nov",
                    "payload": {"v": 2},
                },
                {
                    "provider": provider,
                    "dataset": dataset,
                    "sid": "m-oct-tz",
                    "fetched_at": "2026-11-01T02:00:00+08:00",
                    "parser_version": ver,
                    "raw_sha": "sha-oct",
                    "payload": {"v": 2},
                },
            ],
            shard_monthly=True,
        )

        assert legacy_path.read_bytes() == original_legacy_bytes
        assert store.bronze_shard_path(provider, dataset, "2026-10").is_file()
        assert store.bronze_shard_path(provider, dataset, "2026-11").is_file()
        assert store.bronze_shard_path(provider, dataset, "2026-12").is_file()
        assert store.bronze_anchor(provider, dataset) != anchor_before

        lines = list(store.iter_bronze_lines(provider, dataset))
        sids = [str(json.loads(line)["sid"]) for line in lines]
        assert sids == ["legacy-1", "legacy-dup", "m-oct-tz", "m-nov", "m-dec"]
        assert store.read_bronze(provider, dataset) == [
            json.loads(line) for line in lines
        ]

        # Fresh store backfill sees all sids across legacy + monthly shards.
        fresh = CorpusStore(corpus_root)
        try:
            fresh.reset_bronze_index(provider, dataset)
            assert fresh.bronze_sids(provider, dataset, ver) == {
                "legacy-1",
                "legacy-dup",
                "m-oct-tz",
                "m-nov",
                "m-dec",
            }
        finally:
            fresh.close()
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_fetched_at",
    [None, "", "   ", 1700000000, "not-an-iso-timestamp"],
)
def test_bronze_monthly_shard_rejects_missing_or_invalid_fetched_at(
    tmp_path: Path,
    bad_fetched_at: object,
) -> None:
    """shard_monthly=True must fail loudly on missing/non-string/invalid fetched_at."""
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ensure_tree()
        row: dict[str, object] = {
            "provider": "polymarket",
            "dataset": "polymarket_markets",
            "sid": "bad-ts",
            "parser_version": "v1",
            "raw_sha": "sha-bad",
            "payload": {},
        }
        if bad_fetched_at is not None:
            row["fetched_at"] = bad_fetched_at
        with pytest.raises(ValueError):
            store.append_bronze(
                "polymarket",
                "polymarket_markets",
                [row],
                shard_monthly=True,
            )
    finally:
        store.close()
