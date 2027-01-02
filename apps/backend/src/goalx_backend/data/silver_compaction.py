"""
Atomic Polars compaction for completed daily Silver Parquet partitions.

Merges multi-shard ``part-*.parquet`` files inside ``obs_date=<YYYY-MM-DD>``
partitions strictly older than ``today_utc`` into a single sorted,
deduplicated Zstd ``compact.parquet`` with full statistics and 64 KiB pages.

Safety invariants:
- Never touches ``obs_date >= today_utc`` (active append partitions).
- Never touches ``raw/`` or ``bronze/``.
- Verifies compacted row count before ``os.replace`` and only unlinks old
  shards after the atomic replacement succeeds.
- Idempotent: partitions already containing only ``compact.parquet`` are
  skipped with zero disk rewrites.
"""

from __future__ import annotations

import fcntl
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
from loguru import logger

from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore

_OBS_DATE_RE = re.compile(r"^obs_date=(\d{4}-\d{2}-\d{2})$")
_COMPACT_NAME = "compact.parquet"
_TMP_NAME = ".compact.parquet.tmp"
_LEGACY_TMP_NAME = ".compact.tmp.parquet"
_WRITE_LOCK_NAME = ".write.lock"
_DATA_PAGE_SIZE = 65_536
_OPTIONAL_DEDUPE_KEYS: frozenset[str] = frozenset({"side", "player_name"})

#: (provider, dataset, candidate_dedupe_keys)
COMPACTION_TARGETS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("polymarket", "polymarket_markets", ("market_id", "observed_at")),
    ("polymarket", "polymarket_orderbooks", ("market_id", "observed_at")),
    ("polymarket", "polymarket_trades", ("market_id", "trade_id", "traded_at")),
    (
        "weather",
        "prematch_weather_forecast",
        ("fixture_key", "forecast_hour_utc", "forecast_issued_at"),
    ),
    (
        "fotmob",
        "fotmob_expected_lineups",
        ("match_id", "side", "player_id", "player_name", "observed_at"),
    ),
    (
        "fotmob",
        "fotmob_injuries",
        ("match_id", "side", "player_id", "player_name", "observed_at"),
    ),
    ("fotmob", "fotmob_xg", ("match_id", "observed_at")),
)


@dataclass
class CompactionReport:
    """Summary of one ``compact_silver_partitions`` pass."""

    today_utc: str
    partitions_compacted: int = 0
    partitions_skipped_clean: int = 0
    partitions_skipped_active: int = 0
    shards_removed: int = 0
    rows_before: int = 0
    rows_after: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Serialize report for CLI/task JSON outputs."""
        return {
            "today_utc": self.today_utc,
            "partitions_compacted": self.partitions_compacted,
            "partitions_skipped_clean": self.partitions_skipped_clean,
            "partitions_skipped_active": self.partitions_skipped_active,
            "shards_removed": self.shards_removed,
            "rows_before": self.rows_before,
            "rows_after": self.rows_after,
            "errors": list(self.errors),
        }


def _find_obs_date_partitions(dataset_root: Path) -> list[tuple[date, Path]]:
    if not dataset_root.is_dir():
        return []
    found: list[tuple[date, Path]] = []
    for entry in sorted(dataset_root.iterdir()):
        if not entry.is_dir():
            continue
        m = _OBS_DATE_RE.fullmatch(entry.name)
        if m is None:
            continue
        try:
            part_day = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        found.append((part_day, entry))
    return found


@contextmanager
def _dataset_write_lock(dataset_root: Path) -> Generator[None]:
    """Acquire exclusive per-dataset ``.write.lock`` shared with Silver writers."""
    lock_path = dataset_root / _WRITE_LOCK_NAME
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _cleanup_stale_temps(part_dir: Path) -> bool:
    """Remove leftover atomic temp files from an interrupted prior run."""
    removed_legacy_parquet_tmp = False
    for tmp_name in (_TMP_NAME, _LEGACY_TMP_NAME):
        candidate = part_dir / tmp_name
        if candidate.exists():
            if tmp_name == _LEGACY_TMP_NAME:
                removed_legacy_parquet_tmp = True
            candidate.unlink(missing_ok=True)
    return removed_legacy_parquet_tmp


def _list_partition_parquets(part_dir: Path) -> list[Path]:
    files = [
        p
        for p in part_dir.iterdir()
        if p.is_file()
        and p.suffix == ".parquet"
        and p.name not in (_TMP_NAME, _LEGACY_TMP_NAME)
    ]
    has_compact = any(p.name == _COMPACT_NAME for p in files)
    if has_compact and len(files) > 1:
        return sorted(files, key=lambda p: (p.stat().st_mtime_ns, p.name))
    return sorted(files, key=lambda p: p.name)


def _dedupe_and_sort(
    combined: pl.DataFrame, part_dir: Path, candidate_keys: tuple[str, ...]
) -> pl.DataFrame:
    required_keys = [col for col in candidate_keys if col not in _OPTIONAL_DEDUPE_KEYS]
    missing_keys = [col for col in required_keys if col not in combined.columns]
    if required_keys and missing_keys:
        raise RuntimeError(
            f"compaction schema missing required keys {missing_keys} in {part_dir}; "
            f"available={list(combined.columns)}"
        )
    key_cols = [col for col in candidate_keys if col in combined.columns]
    if key_cols:
        return combined.unique(subset=key_cols, keep="last", maintain_order=True).sort(
            key_cols
        )
    deduped = combined.unique(keep="last", maintain_order=True)
    return deduped.sort(deduped.columns) if deduped.columns else deduped


def _compact_one_partition(
    part_dir: Path,
    candidate_keys: tuple[str, ...],
) -> tuple[int, int, int]:
    """
    Compact one partition directory.

    Returns ``(rows_before, rows_after, removed)``.
    """
    _cleanup_stale_temps(part_dir)
    parquet_files = _list_partition_parquets(part_dir)
    if not parquet_files:
        return 0, 0, 0
    if len(parquet_files) == 1 and parquet_files[0].name == _COMPACT_NAME:
        return 0, 0, 0
    if len(parquet_files) == 1 and not parquet_files[0].name.startswith("part-"):
        return 0, 0, 0

    frames = [pl.read_parquet(p) for p in parquet_files]
    combined = (
        pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]
    )
    rows_before = combined.height
    combined = _dedupe_and_sort(combined, part_dir, candidate_keys)
    expected_rows = combined.height

    tmp_path = part_dir / _TMP_NAME
    compact_path = part_dir / _COMPACT_NAME
    try:
        combined.write_parquet(
            tmp_path,
            compression="zstd",
            statistics="full",
            data_page_size=_DATA_PAGE_SIZE,
        )
        verify_df = pl.read_parquet(tmp_path)
        if verify_df.height != expected_rows:
            raise RuntimeError(
                f"compaction row-count mismatch in {part_dir}: "
                f"expected={expected_rows} actual={verify_df.height}"
            )
        tmp_path.replace(compact_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    removed = 0
    for old_file in parquet_files:
        if old_file.name == _COMPACT_NAME:
            continue
        old_file.unlink(missing_ok=True)
        removed += 1
    return rows_before, expected_rows, removed


def _compact_historical_dataset(
    provider: str,
    dataset: str,
    keys: tuple[str, ...],
    ds_root: Path,
    historical: list[Path],
    report: CompactionReport,
) -> bool:
    """Compact all historical partitions of one dataset under ``.write.lock``."""
    healed_legacy_tmp = False
    with _dataset_write_lock(ds_root):
        for part_dir in historical:
            if _cleanup_stale_temps(part_dir):
                healed_legacy_tmp = True
            parquet_files = _list_partition_parquets(part_dir)
            if not parquet_files or (
                len(parquet_files) == 1
                and not parquet_files[0].name.startswith("part-")
            ):
                report.partitions_skipped_clean += 1
                continue
            try:
                before, after, removed = _compact_one_partition(part_dir, keys)
            except Exception as exc:
                msg = (
                    f"{provider}/{dataset}/{part_dir.name}: {type(exc).__name__}: {exc}"
                )
                logger.warning("silver compaction failed: {}", msg)
                report.errors.append(msg)
                continue
            report.partitions_compacted += 1
            report.rows_before += before
            report.rows_after += after
            report.shards_removed += removed
    return healed_legacy_tmp


def compact_silver_partitions(
    store: CorpusStore,
    *,
    today_utc: date | None = None,
    targets: tuple[tuple[str, str, tuple[str, ...]], ...] = COMPACTION_TARGETS,
) -> CompactionReport:
    """Atomically compact completed ``obs_date < today_utc`` Silver partitions."""
    cutoff = today_utc if today_utc is not None else datetime.now(UTC).date()
    report = CompactionReport(today_utc=cutoff.isoformat())
    healed_legacy_tmp = False
    for provider, dataset, keys in targets:
        ds_root = store.silver_path(provider, dataset)
        historical: list[Path] = []
        for part_day, part_dir in _find_obs_date_partitions(ds_root):
            if part_day >= cutoff:
                report.partitions_skipped_active += 1
            else:
                historical.append(part_dir)
        if historical and _compact_historical_dataset(
            provider, dataset, keys, ds_root, historical, report
        ):
            healed_legacy_tmp = True
    if report.partitions_compacted > 0 or healed_legacy_tmp:
        corpus_duckdb.bump_view_generation()
    return report


__all__ = [
    "COMPACTION_TARGETS",
    "CompactionReport",
    "compact_silver_partitions",
]
