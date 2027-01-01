"""v4 Wave 2 focused tests for Ticket 06 (Ex-C6): Polars compaction & monthly Bronze."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import duckdb
import polars as pl
import pytest

from goalx_backend.data import silver_compaction
from goalx_backend.data.corpus_store import CorpusStore


def _write_part(part_dir: Path, idx: int, rows: list[dict[str, object]]) -> Path:
    part_dir.mkdir(parents=True, exist_ok=True)
    target = part_dir / f"part-{idx:04d}.parquet"
    pl.DataFrame(rows).write_parquet(target, compression="zstd")
    return target


def test_c6_compacts_yesterday_only_dedupes_and_is_idempotent(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    try:
        ds_root = store.silver_path("polymarket", "polymarket_orderbooks")
        yesterday = ds_root / "obs_date=2026-12-31"
        today_dir = ds_root / "obs_date=2027-01-01"

        # 48 shards totaling 1,200 rows including 5 duplicate retry rows.
        total_written = 0
        for shard in range(48):
            rows = [
                {
                    "market_id": f"m-{shard * 25 + j}",
                    "observed_at": f"2026-12-31T{shard % 24:02d}:{j:02d}:00+00:00",
                    "mid_prob": round(0.1 + ((shard + j) % 80) * 0.01, 4),
                }
                for j in range(25)
            ]
            if shard == 47:
                # Replace last 5 rows with duplicates of shard 0 rows 0..4.
                for j in range(5):
                    rows[20 + j] = {
                        "market_id": f"m-{j}",
                        "observed_at": f"2026-12-31T00:{j:02d}:00+00:00",
                        "mid_prob": 0.9999,
                    }
            _write_part(yesterday, shard, rows)
            total_written += len(rows)
        assert total_written == 1200

        # Active today partition with 4 shards must NOT be touched.
        for shard in range(4):
            _write_part(
                today_dir,
                shard,
                [
                    {
                        "market_id": f"today-{shard}",
                        "observed_at": f"2027-01-01T0{shard}:00:00+00:00",
                        "mid_prob": 0.5,
                    }
                ],
            )

        report = silver_compaction.compact_silver_partitions(
            store, today_utc=date(2027, 1, 1)
        )
        assert report.partitions_compacted == 1
        assert report.partitions_skipped_active == 1
        assert report.rows_before == 1200
        assert report.rows_after == 1195
        assert report.shards_removed == 48
        assert report.errors == []

        # Yesterday has exactly 1 compact.parquet; today keeps all 4 part-*.parquet.
        y_files = sorted(p.name for p in yesterday.iterdir())
        t_files = sorted(p.name for p in today_dir.iterdir())
        assert y_files == ["compact.parquet"]
        assert len(t_files) == 4

        # DuckDB and Polars agree cell-for-cell.
        compact_pq = yesterday / "compact.parquet"
        pl_df = pl.read_parquet(compact_pq)
        con = duckdb.connect(":memory:")
        try:
            duck_rows = con.execute(
                f"SELECT market_id, observed_at, mid_prob "
                f"FROM read_parquet('{compact_pq}')"
            ).fetchall()
        finally:
            con.close()
        assert pl_df.height == 1195
        assert len(duck_rows) == 1195
        assert duck_rows == list(pl_df.iter_rows())

        # Second run is a zero-rewrite no-op.
        mtime_before = compact_pq.stat().st_mtime_ns
        second = silver_compaction.compact_silver_partitions(
            store, today_utc=date(2027, 1, 1)
        )
        assert second.partitions_compacted == 0
        assert second.partitions_skipped_clean == 1
        assert compact_pq.stat().st_mtime_ns == mtime_before
    finally:
        store.close()


def test_c6_compaction_error_preserves_original_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    try:
        yesterday = (
            store.silver_path("polymarket", "polymarket_orderbooks")
            / "obs_date=2026-12-31"
        )
        _write_part(
            yesterday,
            0,
            [
                {
                    "market_id": "a",
                    "observed_at": "2026-12-31T00:00:00+00:00",
                    "mid_prob": 0.4,
                }
            ],
        )
        _write_part(
            yesterday,
            1,
            [
                {
                    "market_id": "b",
                    "observed_at": "2026-12-31T00:15:00+00:00",
                    "mid_prob": 0.6,
                }
            ],
        )

        def _boom(*_a, **_kw) -> None:
            raise OSError("simulated disk error")

        monkeypatch.setattr(pl.DataFrame, "write_parquet", _boom)
        report = silver_compaction.compact_silver_partitions(
            store, today_utc=date(2027, 1, 1)
        )
        assert report.partitions_compacted == 0
        assert len(report.errors) == 1
        assert sorted(p.name for p in yesterday.iterdir()) == [
            "part-0000.parquet",
            "part-0001.parquet",
        ]
    finally:
        store.close()


def test_c6_srct_monthly_bronze_chains_legacy_file_readonly(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    try:
        legacy_rows = [
            {
                "provider": "srct",
                "dataset": "odds_1x2d",
                "sid": f"old-{i}",
                "fetched_at": "2026-12-20T00:00:00+00:00",
                "parser_version": "v1",
                "raw_sha": f"sha-old-{i}",
                "payload": {"i": i},
            }
            for i in range(10)
        ]
        store.append_bronze("srct", "odds_1x2d", legacy_rows, shard_monthly=False)
        legacy_file = store.bronze_path("srct", "odds_1x2d")
        legacy_bytes = legacy_file.read_bytes()

        # New writes across 2027-01 and 2027-02 shard monthly without touching legacy.
        store.append_bronze(
            "srct",
            "odds_1x2d",
            [
                {
                    "provider": "srct",
                    "dataset": "odds_1x2d",
                    "sid": "jan-1",
                    "fetched_at": "2027-01-05T12:00:00+00:00",
                    "parser_version": "v1",
                    "raw_sha": "sha-jan-1",
                    "payload": {"m": 1},
                },
                {
                    "provider": "srct",
                    "dataset": "odds_1x2d",
                    "sid": "feb-1",
                    "fetched_at": "2027-02-02T12:00:00+00:00",
                    "parser_version": "v1",
                    "raw_sha": "sha-feb-1",
                    "payload": {"m": 2},
                },
                # Duplicate of legacy row must dedup transparently on read.
                legacy_rows[0],
            ],
            shard_monthly=True,
        )
        assert legacy_file.read_bytes() == legacy_bytes
        assert store.bronze_shard_path("srct", "odds_1x2d", "2027-01").is_file()
        assert store.bronze_shard_path("srct", "odds_1x2d", "2027-02").is_file()
        assert store.bronze_shard_path("srct", "odds_1x2d", "2026-12").is_file()

        read_sids = [
            json.loads(line)["sid"]
            for line in store.iter_bronze_lines("srct", "odds_1x2d")
        ]
        assert len(read_sids) == 12
        assert read_sids[:10] == [f"old-{i}" for i in range(10)]
        assert set(read_sids[10:]) == {"jan-1", "feb-1"}
    finally:
        store.close()
