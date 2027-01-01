from __future__ import annotations

import ast
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.evaluation import polymarket_replay as pmr


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        environment="testing",
        polymarket_enabled=True,
    )


def _ok_disk(_path: Path) -> int:
    return 50 * 1024**3


def _low_disk(_path: Path) -> int:
    return 1 * 1024**3


def _make_90m_market(
    market_id: str,
    *,
    outcome: pm.MarketOutcome,
    observed_at: datetime,
    fee_bps: float = 0.0,
) -> pm.PolymarketMarketRecord:
    return pm.build_market_record(
        market_id=market_id,
        title=f"Match {market_id} ({outcome})",
        rules_text="Regular time 90 minutes plus stoppage time.",
        observed_at=observed_at,
        fee_bps=fee_bps,
        outcome=outcome,
    )


def test_silver_version_and_zero_write_safety_invariants() -> None:
    assert pm.POLYMARKET_SILVER_VERSION == "polymarket_v2"
    assert pm.MIN_FREE_DISK_BYTES == 2 * 1024**3

    source_path = Path(pm.__file__)
    text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    forbidden_modules = {"web3", "eth_account", "py_clob_client", "eth_keys", "wallet"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_modules
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_modules
    lowered = text.lower()
    for forbidden_call in (
        ".post(",
        ".put(",
        ".delete(",
        "sign_order",
        "private_key",
        "eip712",
        "eip-712",
    ):
        assert forbidden_call not in lowered


def test_extract_clob_token_pair_handles_json_list_and_edge_cases() -> None:
    assert pm.extract_clob_token_pair({"clobTokenIds": '["yes-1", "no-1"]'}) == (
        "yes-1",
        "no-1",
    )
    assert pm.extract_clob_token_pair({"clobTokenIds": ["yes-2", "no-2"]}) == (
        "yes-2",
        "no-2",
    )
    assert pm.extract_clob_token_pair({"clobTokenIds": '["yes-only"]'}) == (
        "yes-only",
        None,
    )
    assert pm.extract_clob_token_pair({"clobTokenIds": ["", "no-only"]}) == (
        None,
        "no-only",
    )
    assert pm.extract_clob_token_pair({"clobTokenIds": "not-json"}) == (None, None)
    assert pm.extract_clob_token_pair({}) == (None, None)


def test_negrisk_merge_arb_edge_and_real_no_asks_vs_synthetic_fallback() -> None:
    # Ex-E8: sum_vwap = 0.360 + 0.272 + 0.350 = 0.982 (fee 0) -> merge_arb_edge +0.018
    markets_arb = [
        {
            "market_id": "m-h",
            "outcome": "h",
            "contract_semantics": "90m_3way",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.35, size_usdc=1000.0),),
            "asks": (pm.OrderbookLevel(price=0.36, size_usdc=1000.0),),
            "no_asks": (pm.OrderbookLevel(price=0.635, size_usdc=1000.0),),
        },
        {
            "market_id": "m-d",
            "outcome": "d",
            "contract_semantics": "90m_3way",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.26, size_usdc=1000.0),),
            "asks": (pm.OrderbookLevel(price=0.272, size_usdc=1000.0),),
            "no_asks": (),  # empty -> falls back to synthetic 1 - 0.26 = 0.74
        },
        {
            "market_id": "m-a",
            "outcome": "a",
            "contract_semantics": "90m_3way",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.34, size_usdc=1000.0),),
            "asks": (pm.OrderbookLevel(price=0.35, size_usdc=1000.0),),
            "no_asks": (pm.OrderbookLevel(price=0.64, size_usdc=1000.0),),
        },
    ]
    syn = pmr.synthesize_90m_3way_group(
        markets_arb, fair_probs_90m={"h": 0.37, "d": 0.28, "a": 0.35}
    )
    band_500 = next(b for b in syn.overround_ladder if b.notional_usdc == 500.0)
    assert band_500.sum_vwap == pytest.approx(0.982, abs=1e-6)
    assert band_500.overround == pytest.approx(-0.018, abs=1e-6)
    assert band_500.merge_arb_edge == pytest.approx(0.018, abs=1e-6)

    q_by_out = {q.outcome: q for q in syn.outcomes}
    # Uses real recorded no_asks (0.635), NOT synthetic 1 - 0.35 = 0.65
    assert q_by_out["h"].no_vwap_500 == pytest.approx(0.635, abs=1e-6)
    # Split others for h = 0.272 + 0.35 = 0.622 < 0.635 -> split wins by 1.3pp
    assert q_by_out["h"].split_others_vwap_500 == pytest.approx(0.622, abs=1e-6)
    assert q_by_out["h"].best_complement_route == "split"
    assert q_by_out["h"].complement_savings_pp == pytest.approx(1.3, abs=1e-2)
    # Empty no_asks falls back to synthetic 1 - 0.26 = 0.74
    assert q_by_out["d"].no_vwap_500 == pytest.approx(0.74, abs=1e-6)
    # Split others for d = 0.36 + 0.35 = 0.71 < 0.74
    assert q_by_out["d"].best_complement_route == "split"

    # When fee_bps makes 1 - max_fee_rate <= sum_vwap, merge_arb_edge must be None
    markets_fee = [dict(m, fee_bps=200.0) for m in markets_arb]
    syn_fee = pmr.synthesize_90m_3way_group(markets_fee)
    band_fee_500 = next(b for b in syn_fee.overround_ladder if b.notional_usdc == 500.0)
    assert band_fee_500.merge_arb_edge is None

    # When depth is partial (not fully filled), merge_arb_edge must be None
    markets_thin = [
        dict(markets_arb[0], asks=(pm.OrderbookLevel(price=0.36, size_usdc=100.0),)),
        markets_arb[1],
        markets_arb[2],
    ]
    syn_thin = pmr.synthesize_90m_3way_group(markets_thin)
    band_thin_500 = next(
        b for b in syn_thin.overround_ladder if b.notional_usdc == 500.0
    )
    assert band_thin_500.partial_depth is True
    assert band_thin_500.merge_arb_edge is None


def _snapshot_shards(
    root: Path, subdir: str | None = None
) -> dict[Path, tuple[bytes, int]]:
    target = (root / subdir) if subdir else root
    pattern = "part-*.parquet" if subdir else "*.parquet"
    gen = target.glob(pattern) if subdir else target.rglob(pattern)
    return {fp: (fp.read_bytes(), fp.stat().st_mtime_ns) for fp in sorted(gen)}


def test_partitioned_append_only_cross_midnight_immutability_and_pit(
    tmp_path: Path,
) -> None:
    """Ex-E8: 45 markets + 120 trades across UTC midnight keep day-1 immutable."""
    settings = _make_settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    t_day1 = datetime(2026, 12, 31, 23, 55, 0, tzinfo=UTC)
    t_day2 = datetime(2027, 1, 1, 0, 5, 0, tzinfo=UTC)

    markets_d1 = [
        _make_90m_market(f"m-{i:02d}", outcome="h", observed_at=t_day1)
        for i in range(45)
    ]
    books_d1 = [
        pm.OrderbookSnapshot(
            market_id=f"m-{i:02d}",
            observed_at=t_day1,
            bids=(pm.OrderbookLevel(price=0.48, size_usdc=600.0),),
            asks=(pm.OrderbookLevel(price=0.50, size_usdc=600.0),),
            no_bids=(pm.OrderbookLevel(price=0.49, size_usdc=600.0),),
            no_asks=(pm.OrderbookLevel(price=0.51, size_usdc=600.0),),
        )
        for i in range(45)
    ]
    trades_d1 = [
        pm.PolymarketTradeRecord(
            market_id=f"m-{i % 45:02d}",
            trade_id=f"tr-d1-{i:03d}",
            side="buy" if i % 2 == 0 else "sell",
            price=0.50,
            size_usdc=25.0,
            traded_at=t_day1 + timedelta(seconds=i),
        )
        for i in range(60)
    ]
    fmap = {f"m-{i:02d}": 1000 + i for i in range(45)}

    c1 = pm.record_polymarket_snapshots(
        store,
        markets=markets_d1,
        orderbooks=books_d1,
        trades=trades_d1,
        fixture_ids=fmap,
        observed_at=t_day1,
        disk_free_fn=_ok_disk,
    )
    assert c1 == {"markets": 45, "orderbooks": 45, "trades": 60}

    datasets = (pm.MARKETS_DATASET, pm.ORDERBOOK_DATASET, pm.TRADES_DATASET)
    day1_shards: dict[Path, tuple[bytes, int]] = {}
    for ds in datasets:
        snap = _snapshot_shards(
            store.silver_path(pm.POLYMARKET_PROVIDER, ds), "obs_date=2026-12-31"
        )
        assert len(snap) == 1
        day1_shards.update(snap)

    # Day 2 append: updated books without fixture_ids + 60 new trades + 1 dup trade_id
    markets_d2_bare = [
        pm.build_market_record(
            market_id=f"m-{i:02d}",
            title=f"Updated {i:02d}",
            rules_text="Regular time 90 minutes plus stoppage time.",
            observed_at=t_day2,
            fee_bps=50.0,
            outcome=None,
        )
        for i in range(45)
    ]
    books_d2 = [
        pm.OrderbookSnapshot(
            market_id=f"m-{i:02d}",
            observed_at=t_day2,
            bids=(pm.OrderbookLevel(price=0.52, size_usdc=600.0),),
            asks=(pm.OrderbookLevel(price=0.54, size_usdc=600.0),),
            no_bids=(pm.OrderbookLevel(price=0.45, size_usdc=600.0),),
            no_asks=(pm.OrderbookLevel(price=0.47, size_usdc=600.0),),
        )
        for i in range(45)
    ]
    trades_d2 = [
        pm.PolymarketTradeRecord(
            market_id=f"m-{i % 45:02d}",
            trade_id=f"tr-d2-{i:03d}",
            side="buy",
            price=0.54,
            size_usdc=30.0,
            traded_at=t_day2 + timedelta(seconds=i),
        )
        for i in range(60)
    ] + [trades_d1[0]]

    c2 = pm.record_polymarket_snapshots(
        store,
        markets=markets_d2_bare,
        orderbooks=books_d2,
        trades=trades_d2,
        observed_at=t_day2,
        disk_free_fn=_ok_disk,
    )
    assert c2 == {"markets": 45, "orderbooks": 45, "trades": 61}
    store.close()

    # Prior-day shards MUST be strictly byte- and mtime-identical
    for fp, (orig_bytes, orig_mtime) in day1_shards.items():
        assert fp.read_bytes() == orig_bytes
        assert fp.stat().st_mtime_ns == orig_mtime

    # Day-2 partitions exist separately
    for ds in datasets:
        ds_dir = settings.corpus_root / "silver" / pm.POLYMARKET_PROVIDER / ds
        assert len(list((ds_dir / "obs_date=2027-01-01").glob("part-*.parquet"))) == 1

    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as con:
            assert con is not None
            rows_d1 = pm.read_polymarket_shadow_rows(con, as_of="2026-12-31T23:59:59Z")
            assert len(rows_d1) == 45
            assert all(r["asks"][0].price == pytest.approx(0.50) for r in rows_d1)
            assert all(r["no_asks"][0].price == pytest.approx(0.51) for r in rows_d1)
            assert all(
                r["fixture_id"] is not None and r["outcome"] == "h" for r in rows_d1
            )
            assert (
                len(pm.read_polymarket_trades(con, as_of="2026-12-31T23:59:59Z")) == 60
            )

            rows_d2 = pm.read_polymarket_shadow_rows(con, as_of="2027-01-01T01:00:00Z")
            assert len(rows_d2) == 45
            assert all(r["asks"][0].price == pytest.approx(0.54) for r in rows_d2)
            assert all(r["no_asks"][0].price == pytest.approx(0.47) for r in rows_d2)
            assert all(r["fee_bps"] == pytest.approx(50.0) for r in rows_d2)
            assert all(
                r["fixture_id"] is not None and r["outcome"] == "h" for r in rows_d2
            )

            row_f1005 = pm.read_polymarket_shadow_rows(
                con, fixture_id=1005, as_of="2027-01-01T01:00:00Z"
            )
            assert len(row_f1005) == 1
            assert row_f1005[0]["market_id"] == "m-05"
            assert row_f1005[0]["outcome"] == "h"
            assert row_f1005[0]["fee_bps"] == pytest.approx(50.0)

            trades_all = pm.read_polymarket_trades(con, as_of="2027-01-01T01:00:00Z")
            assert len(trades_all) == 120
            assert len({t.trade_id for t in trades_all}) == 120


def test_legacy_v1_and_v2_orderbook_shards_union_cleanly(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    ob_dir = store.silver_path(pm.POLYMARKET_PROVIDER, pm.ORDERBOOK_DATASET)
    ob_dir.mkdir(parents=True, exist_ok=True)
    legacy_schema = pa.schema(
        [
            pa.field("market_id", pa.string()),
            pa.field("observed_at", pa.string()),
            pa.field("source_ts", pa.string()),
            pa.field("bids_json", pa.string()),
            pa.field("asks_json", pa.string()),
            pa.field("best_bid", pa.float64()),
            pa.field("best_ask", pa.float64()),
        ]
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "market_id": "m-legacy",
                    "observed_at": "2026-12-30T10:00:00Z",
                    "source_ts": None,
                    "bids_json": json.dumps([{"price": 0.40, "size_usdc": 200.0}]),
                    "asks_json": json.dumps([{"price": 0.42, "size_usdc": 200.0}]),
                    "best_bid": 0.40,
                    "best_ask": 0.42,
                }
            ],
            schema=legacy_schema,
        ),
        ob_dir / "data.parquet",
    )

    t0 = datetime(2026, 12, 31, 10, 0, 0, tzinfo=UTC)
    pm.record_polymarket_snapshots(
        store,
        markets=[
            _make_90m_market("m-legacy", outcome="h", observed_at=t0),
            _make_90m_market("m-v2", outcome="a", observed_at=t0),
        ],
        orderbooks=[
            pm.OrderbookSnapshot(
                market_id="m-v2",
                observed_at=t0,
                bids=(pm.OrderbookLevel(price=0.50, size_usdc=300.0),),
                asks=(pm.OrderbookLevel(price=0.52, size_usdc=300.0),),
                no_bids=(pm.OrderbookLevel(price=0.47, size_usdc=300.0),),
                no_asks=(pm.OrderbookLevel(price=0.49, size_usdc=300.0),),
            )
        ],
        observed_at=t0,
        disk_free_fn=_ok_disk,
    )
    store.close()

    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as con:
            assert con is not None
            rows = pm.read_polymarket_shadow_rows(con, as_of="2026-12-31T12:00:00Z")
            by_id = {r["market_id"]: r for r in rows}
            assert by_id["m-legacy"]["asks"][0].price == pytest.approx(0.42)
            assert by_id["m-legacy"]["no_asks"] == ()
            assert by_id["m-v2"]["no_asks"][0].price == pytest.approx(0.49)


def test_low_disk_and_timeout_return_structured_degraded(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)

    fake_usage = type("_FakeUsage", (), {"free": 12 * 1024**3})()
    with patch(
        "goalx_backend.data.ingest.polymarket.shutil.disk_usage",
        return_value=fake_usage,
    ):
        assert (
            pm._default_disk_free_bytes(tmp_path / "nonexistent" / "nested")
            == 12 * 1024**3
        )

    # First write one valid shard under healthy disk
    pm.record_polymarket_snapshots(
        store,
        markets=[_make_90m_market("m-safe", outcome="h", observed_at=t0)],
        observed_at=t0,
        disk_free_fn=_ok_disk,
    )
    m_dir = store.silver_path(pm.POLYMARKET_PROVIDER, pm.MARKETS_DATASET)
    before_files = _snapshot_shards(m_dir)

    # Low disk on record_polymarket_snapshots -> degraded, zero writes
    low_res = pm.record_polymarket_snapshots(
        store,
        markets=[
            _make_90m_market(
                "m-skip", outcome="h", observed_at=t0 + timedelta(minutes=1)
            )
        ],
        observed_at=t0 + timedelta(minutes=1),
        disk_free_fn=_low_disk,
    )
    assert low_res == {
        "status": "degraded",
        "reason": "low_disk",
        "markets": 0,
        "orderbooks": 0,
        "trades": 0,
    }

    # Low disk on collect_public_polymarket_snapshots -> degraded, no crash
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: pytest.fail("HTTP must not be called when low disk")
        )
    ) as client:
        col_low = pm.collect_public_polymarket_snapshots(
            store, settings, client, observed_at=t0, disk_free_fn=_low_disk
        )
    assert col_low == {
        "status": "degraded",
        "reason": "low_disk",
        "markets": 0,
        "orderbooks": 0,
        "trades": 0,
    }

    # Existing shards untouched
    assert _snapshot_shards(m_dir) == before_files

    # Upstream timeout returns structured degraded without throwing
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with httpx.Client(transport=httpx.MockTransport(_timeout)) as client:
        col_to = pm.collect_public_polymarket_snapshots(
            store, settings, client, observed_at=t0, disk_free_fn=_ok_disk
        )
    assert col_to["status"] == "degraded"
    assert col_to["markets"] == 0
    assert col_to["orderbooks"] == 0
    assert col_to["trades"] == 0
    store.close()


def test_ensure_empty_polymarket_silver_is_idempotent(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    pm.ensure_empty_polymarket_silver(store)
    for ds in (pm.MARKETS_DATASET, pm.ORDERBOOK_DATASET, pm.TRADES_DATASET):
        boot = (
            store.silver_path(pm.POLYMARKET_PROVIDER, ds)
            / "obs_date=1970-01-01"
            / "part-bootstrap.parquet"
        )
        assert boot.is_file()
        assert pq.read_metadata(boot).num_rows == 0
    boot_path = (
        store.silver_path(pm.POLYMARKET_PROVIDER, pm.MARKETS_DATASET)
        / "obs_date=1970-01-01"
        / "part-bootstrap.parquet"
    )
    orig_mtime = boot_path.stat().st_mtime_ns
    pm.ensure_empty_polymarket_silver(store)
    assert boot_path.stat().st_mtime_ns == orig_mtime
    store.close()


def test_collect_paginates_beyond_30_with_dual_books_and_trades(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 31, 14, 0, 0, tzinfo=UTC)

    all_events = [
        {
            "id": f"ev-{i}",
            "markets": [
                {
                    "conditionId": f"pm-{i:02d}",
                    "question": f"TeamA vs TeamB #{i}",
                    "description": "Regular time 90 minutes.",
                    "clobTokenIds": json.dumps([f"yes-{i:02d}", f"no-{i:02d}"]),
                }
            ],
        }
        for i in range(45)
    ]
    seen_offsets: list[int] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/events"):
            offset = int(req.url.params.get("offset", "0"))
            limit = int(req.url.params.get("limit", "20"))
            seen_offsets.append(offset)
            return httpx.Response(200, json=all_events[offset : offset + limit])
        if req.url.path.endswith("/book"):
            tok = req.url.params["token_id"]
            if tok.startswith("yes-"):
                return httpx.Response(
                    200,
                    json={
                        "asset_id": tok,
                        "bids": [{"price": "0.49", "size": "500"}],
                        "asks": [{"price": "0.51", "size": "500"}],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "asset_id": tok,
                    "bids": [{"price": "0.48", "size": "400"}],
                    "asks": [{"price": "0.50", "size": "400"}],
                },
            )
        if req.url.path.endswith("/trades"):
            mid = req.url.params["market"]
            return httpx.Response(
                200,
                json=[
                    {
                        "market": mid,
                        "id": f"tr-{mid}-1",
                        "side": "buy",
                        "price": "0.51",
                        "size": "40",
                        "timestamp": t0.isoformat(),
                    }
                ],
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        res = pm.collect_public_polymarket_snapshots(
            store,
            settings,
            client,
            page_size=20,
            max_markets=100,
            observed_at=t0,
            disk_free_fn=_ok_disk,
        )
    assert res["status"] == "ok"
    assert res["markets"] == 45
    assert res["orderbooks"] == 45
    assert res["trades"] == 45
    assert seen_offsets == [0, 20, 40]
    store.close()

    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as con:
            assert con is not None
            rows = pm.read_polymarket_shadow_rows(con, as_of="2026-12-31T15:00:00Z")
            assert len(rows) == 45
            assert all(r["asks"][0].price == pytest.approx(0.51) for r in rows)
            assert all(r["no_asks"][0].price == pytest.approx(0.50) for r in rows)
            assert (
                len(pm.read_polymarket_trades(con, as_of="2026-12-31T15:00:00Z")) == 45
            )


@pytest.mark.asyncio
async def test_stream_or_poll_ws_consumer_and_http_fallback(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 31, 16, 0, 0, tzinfo=UTC)

    async def _ws_gen() -> AsyncIterator[str | dict[str, Any]]:
        yield json.dumps(
            {
                "event_type": "book",
                "market": "pm-ws-1",
                "bids": [{"price": "0.45", "size": "200"}],
                "asks": [{"price": "0.47", "size": "200"}],
                "timestamp": t0.isoformat(),
            }
        )
        yield {
            "event_type": "book",
            "market": "pm-ws-1",
            "side": "no",
            "bids": [{"price": "0.52", "size": "200"}],
            "asks": [{"price": "0.54", "size": "200"}],
            "timestamp": t0.isoformat(),
        }
        yield {
            "event_type": "trade",
            "market": "pm-ws-1",
            "id": "ws-tr-1",
            "side": "sell",
            "price": "0.46",
            "size": "15",
            "timestamp": t0.isoformat(),
        }

    res_ws = await pm.collect_public_polymarket_stream_or_poll(
        store,
        settings,
        ws_frames=_ws_gen(),
        observed_at=t0,
        disk_free_fn=_ok_disk,
    )
    assert res_ws["status"] == "ok"
    assert res_ws["mode"] == "ws"
    assert res_ws["orderbooks"] == 1
    assert res_ws["trades"] == 1

    # Falling WS stream falls back cleanly to async HTTP batch polling
    async def _broken_ws() -> AsyncIterator[str]:
        raise TimeoutError("ws disconnect")
        yield ""  # pragma: no cover

    def _http_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/events"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ev-fb",
                        "markets": [
                            {
                                "conditionId": "pm-fb-1",
                                "question": "Fallback match",
                                "description": "90 minutes regular time.",
                                "clobTokenIds": '["fy-1", "fn-1"]',
                            }
                        ],
                    }
                ],
            )
        if req.url.path.endswith("/book"):
            return httpx.Response(
                200,
                json={
                    "bids": [{"price": "0.40", "size": "300"}],
                    "asks": [{"price": "0.42", "size": "300"}],
                },
            )
        if req.url.path.endswith("/trades"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_http_handler)
    ) as async_client:
        res_fb = await pm.collect_public_polymarket_stream_or_poll(
            store,
            settings,
            ws_frames=_broken_ws(),
            async_client=async_client,
            observed_at=t0,
            disk_free_fn=_ok_disk,
        )
    assert res_fb["status"] == "ok"
    assert res_fb["mode"] == "http_fallback"
    assert res_fb["markets"] == 1
    assert res_fb["orderbooks"] == 1
    store.close()

    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as con:
            assert con is not None
            # Verify WS dual-book and trade were persisted
            ob_hist = pm.read_polymarket_orderbook_history(
                con, market_ids=["pm-ws-1"], as_of="2026-12-31T17:00:00Z"
            )
            assert len(ob_hist["pm-ws-1"]) == 1
            assert ob_hist["pm-ws-1"][0].asks[0].price == pytest.approx(0.47)
            assert ob_hist["pm-ws-1"][0].no_asks[0].price == pytest.approx(0.54)
            trades = pm.read_polymarket_trades(con, market_ids=["pm-ws-1"])
            assert [t.trade_id for t in trades] == ["ws-tr-1"]
            # Check duckdb query works directly
            assert isinstance(con, duckdb.DuckDBPyConnection)
