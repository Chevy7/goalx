"""
球场字典与严格赛前气象预报快照（Ticket 14 / D-3）。

硬红线：
- 仅消费免费 Open-Meteo 预报接口（¥0 / $0 采购预算）。
- 强制 ``observation_kind == 'forecast'`` 且 tz-aware
  ``forecast_issued_at < kickoff_utc``；
  严禁任何赛后气象站实测值冒充赛前特征。
- 闭顶球场（``roof_type == 'closed'``）将 ``effective_precipitation_mm`` 与
  ``effective_wind_gusts_kmh`` 置为 ``0.0``，同时保留原始预报值供审计。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import news, pit, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest.team_news import raw_key
from goalx_backend.data.venues import CANONICAL_VENUES as _CANONICAL_VENUES
from goalx_backend.db import utc_now_iso

WEATHER_PROVIDER = "weather"
FORECAST_DATASET = "prematch_weather_forecast"
WEATHER_SILVER_VERSION = "weather_forecast_v2"

_FORECAST_SCHEMA = pa.schema(
    [
        pa.field("fixture_key", pa.string()),
        pa.field("stadium_id", pa.string()),
        pa.field("stadium_name", pa.string()),
        pa.field("elevation_m", pa.float64()),
        pa.field("roof_type", pa.string()),
        pa.field("kickoff_utc", pa.string()),
        pa.field("forecast_issued_at", pa.string()),
        pa.field("model_run_at", pa.string()),
        pa.field("local_received_at", pa.string()),
        pa.field("published_at", pa.string()),
        pa.field("valid_at", pa.string()),
        pa.field("content_hash", pa.string()),
        pa.field("snapshot_bucket", pa.string()),
        pa.field("forecast_hour_utc", pa.string()),
        pa.field("observation_kind", pa.string()),
        pa.field("temperature_c", pa.float64()),
        pa.field("precipitation_mm", pa.float64()),
        pa.field("wind_gusts_kmh", pa.float64()),
        pa.field("effective_precipitation_mm", pa.float64()),
        pa.field("effective_wind_gusts_kmh", pa.float64()),
        pa.field("weather_code", pa.int32()),
        pa.field("is_prematch_safe", pa.bool_()),
    ]
)


@dataclass(frozen=True)
class StadiumInfo:
    """Venue geographic, altitude, and roof metadata."""

    stadium_id: str
    name: str
    lat: float
    lon: float
    elevation_m: float
    roof_type: str  # "open" | "retractable" | "closed"
    aliases: tuple[str, ...] = ()


STADIUM_REGISTRY: tuple[StadiumInfo, ...] = tuple(
    StadiumInfo(
        stadium_id=v.venue_id,
        name=v.name,
        lat=v.lat,
        lon=v.lon,
        elevation_m=v.elevation_m,
        roof_type=v.roof_type,
        aliases=v.aliases,
    )
    for v in _CANONICAL_VENUES
)


def _build_stadium_index(registry: Sequence[StadiumInfo]) -> dict[str, StadiumInfo]:
    index: dict[str, StadiumInfo] = {}
    for item in registry:
        for key in (item.stadium_id, item.name, *item.aliases):
            index[key.strip().lower()] = item
    return index


_DEFAULT_INDEX: dict[str, StadiumInfo] = _build_stadium_index(STADIUM_REGISTRY)


def resolve_stadium(
    query: str,
    *,
    overrides: Mapping[str, StadiumInfo] | None = None,
) -> StadiumInfo | None:
    """Resolve stadium metadata case-insensitively by id, name, or alias."""
    norm = query.strip().lower()
    if not norm:
        return None
    if overrides:
        override_hit = _build_stadium_index(tuple(overrides.values())).get(norm)
        if override_hit is not None:
            return override_hit
    return _DEFAULT_INDEX.get(norm)


def validate_prematch_forecast(
    *,
    forecast_issued_at: str,
    kickoff_utc: str,
    observation_kind: str = "forecast",
) -> tuple[bool, str | None]:
    """Enforce strict pre-match forecast PIT guard (never post-match actuals)."""
    if observation_kind != "forecast":
        return False, "postmatch_observation_rejected"
    if not forecast_issued_at or not kickoff_utc:
        return False, "invalid_or_naive_timestamp"
    try:
        dt_issued = datetime.fromisoformat(forecast_issued_at)
        dt_ko = datetime.fromisoformat(kickoff_utc)
    except ValueError:
        return False, "invalid_or_naive_timestamp"
    if dt_issued.tzinfo is None or dt_ko.tzinfo is None:
        return False, "invalid_or_naive_timestamp"
    if dt_issued >= dt_ko:
        return False, "issued_after_kickoff"
    return True, None


_MAX_FORECAST_GAP_SECONDS = 2 * 3600


def _parse_utc(raw: str, *, offset_seconds: int = 0) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return (dt - timedelta(seconds=offset_seconds)).replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _clocks(
    decoded: object, reported: str | None, arrival: str | None, kickoff: str, kind: str
) -> tuple[datetime | None, datetime | None, datetime, datetime | None, bool]:
    if not isinstance(decoded, dict):
        raise ValueError("invalid hourly response")
    issued = pit.utc_time(decoded.get("forecast_issued_at") or reported)
    model = pit.utc_time(decoded.get("model_run_at"))
    received = pit.utc_time(arrival)
    ko = pit.utc_time(kickoff)
    if kind != "forecast":
        raise ValueError("postmatch_observation_rejected")
    if ko is None or (received and received >= ko) or (issued and issued >= ko):
        raise ValueError("invalid pre-match time")
    return (
        issued,
        received,
        ko,
        model,
        bool(issued and received and model and model <= issued <= received < ko),
    )


def parse_open_meteo_forecast(
    body: bytes,
    *,
    fixture_key: str,
    kickoff_utc: str,
    stadium: StadiumInfo,
    forecast_issued_at: str | None = None,
    local_received_at: str | None = None,
    observation_kind: str = "forecast",
) -> dict[str, Any]:
    """Preserve unknown upstream timestamps without manufacturing a publication."""
    decoded = json.loads(body.decode("utf-8-sig"))
    issued, received, ko, model, is_safe = _clocks(
        decoded, forecast_issued_at, local_received_at, kickoff_utc, observation_kind
    )
    hourly = decoded.get("hourly") if isinstance(decoded, dict) else None
    if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
        raise ValueError("open-meteo payload missing hourly.time")
    times = hourly["time"]
    if not times:
        raise ValueError("open-meteo hourly.time is empty")
    raw_offset = decoded.get("utc_offset_seconds", 0)
    offset_seconds = int(raw_offset) if isinstance(raw_offset, (int, float)) else 0
    ko_dt = datetime.fromisoformat(kickoff_utc).astimezone(UTC)
    best_idx = -1
    best_dt: datetime | None = None
    best_diff = float("inf")
    for idx, t_raw in enumerate(times):
        t_dt = _parse_utc(str(t_raw), offset_seconds=offset_seconds)
        if t_dt is None:
            continue
        diff = abs((t_dt - ko_dt).total_seconds())
        if diff < best_diff:
            best_diff = diff
            best_idx = idx
            best_dt = t_dt
    if best_idx < 0 or best_dt is None or best_diff > _MAX_FORECAST_GAP_SECONDS:
        raise ValueError(
            "open-meteo hourly.time has no valid slot within 2h of kickoff"
        )

    def _at(key: str) -> float | None:
        series = hourly.get(key)
        if not isinstance(series, list) or best_idx >= len(series):
            return None
        return silver.to_float(series[best_idx])

    temp = _at("temperature_2m")
    precip = _at("precipitation")
    wind = _at("wind_gusts_10m")
    raw_code = _at("weather_code")
    closed = stadium.roof_type == "closed"
    return {
        "fixture_key": fixture_key,
        "stadium_id": stadium.stadium_id,
        "stadium_name": stadium.name,
        "elevation_m": stadium.elevation_m,
        "roof_type": stadium.roof_type,
        "kickoff_utc": kickoff_utc,
        "forecast_issued_at": issued.isoformat() if issued else None,
        "local_received_at": received.isoformat() if received else None,
        "model_run_at": model.isoformat() if model else None,
        "valid_at": ko.isoformat(),
        "snapshot_bucket": news.bucket(received) if received else None,
        "forecast_hour_utc": best_dt.isoformat(timespec="seconds"),
        "observation_kind": observation_kind,
        "temperature_c": temp,
        "precipitation_mm": precip,
        "wind_gusts_kmh": wind,
        "effective_precipitation_mm": 0.0 if closed else precip,
        "effective_wind_gusts_kmh": 0.0 if closed else wind,
        "weather_code": int(raw_code) if raw_code is not None else None,
        "is_prematch_safe": is_safe,
    }


@dataclass
class WeatherCollectReport:
    """Summary of one pre-match weather snapshot collection run."""

    fetched: int = 0
    skipped_postmatch: int = 0
    unmatched_stadium: int = 0
    failed: dict[str, str] = field(default_factory=dict)


def _load_existing_weather_rows(root: Path) -> dict[str, dict[str, Any]]:
    data_path = root / "data.parquet"
    if not data_path.is_file():
        return {}
    rows = {}
    for idx, row in enumerate(pq.read_table(data_path).to_pylist()):
        if not row.get("local_received_at"):  # v1 used request time, retain diagnostics
            row.update(is_prematch_safe=False, forecast_issued_at=None)
        key = "--".join(
            map(
                str,
                (
                    row["fixture_key"],
                    row.get("snapshot_bucket"),
                    row.get("content_hash", idx),
                ),
            )
        )
        rows[key] = row
    return rows


def _publish(
    root: Path,
    merged: dict[str, dict[str, Any]],
    pending: list[dict[str, Any]],
    now_fn: Callable[[], datetime] | None,
) -> None:
    all_rows = [merged[k] for k in sorted(merged)]
    silver.write_dataset_file(root, all_rows, _FORECAST_SCHEMA)
    if pending:
        # Acknowledge only versions readable after the first atomic replacement.
        seen = set(
            pq.read_table(root / "data.parquet", columns=["content_hash"])
            .column(0)
            .to_pylist()
        )
        ready = now_fn() if now_fn else datetime.now(UTC)
        for record in pending:
            if record["content_hash"] not in seen:
                raise ValueError("weather readback mismatch")
            record["published_at"] = ready.isoformat()
        silver.write_dataset_file(root, all_rows, _FORECAST_SCHEMA)
    silver.write_dataset_meta(
        root,
        {
            "silver_version": WEATHER_SILVER_VERSION,
            "rows": len(all_rows),
            "built_at": utc_now_iso(),
        },
    )


def collect_prematch_weather(
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    requests: Sequence[tuple[str, str, str]],
    *,
    now_fn: Callable[[], datetime] | None = None,
    stadium_overrides: Mapping[str, StadiumInfo] | None = None,
) -> WeatherCollectReport:
    """
    Collect strict pre-match Open-Meteo forecasts per fixture.

    Append by fixture, time bucket and content digest. Old versions survive refresh.
    """
    report = WeatherCollectReport()
    root = store.silver_path(WEATHER_PROVIDER, FORECAST_DATASET)
    merged = _load_existing_weather_rows(root)
    new_rows = 0
    pending = []
    covered = {(r["fixture_key"], r.get("snapshot_bucket")) for r in merged.values()}
    for fixture_key, stadium_query, kickoff_utc in requests:
        now = now_fn() if now_fn is not None else datetime.now(UTC)
        if now.tzinfo is None:
            report.skipped_postmatch += 1
            continue
        ko = pit.utc_time(kickoff_utc)
        if not ko or now >= ko:
            report.skipped_postmatch += 1
            continue
        if (fixture_key, news.bucket(now)) in covered:
            continue
        stadium = resolve_stadium(stadium_query, overrides=stadium_overrides)
        if stadium is None:
            report.unmatched_stadium += 1
            continue
        try:
            resp = client.get(
                settings.open_meteo_forecast_url,
                params={
                    "latitude": stadium.lat,
                    "longitude": stadium.lon,
                    "hourly": (
                        "temperature_2m,precipitation,wind_gusts_10m,weather_code"
                    ),
                    "timezone": "UTC",
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            received = now_fn() if now_fn else datetime.now(UTC)
            row = parse_open_meteo_forecast(
                resp.content,
                fixture_key=fixture_key,
                kickoff_utc=kickoff_utc,
                local_received_at=received.isoformat(),
                stadium=stadium,
                observation_kind="forecast",
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            report.failed[fixture_key] = f"{type(exc).__name__}: {exc}"[:120]
            logger.warning("weather forecast failed for {}: {}", fixture_key, exc)
            continue
        key = raw_key(fixture_key, received, resp.content)
        raw_ref = store.ingest_raw(
            WEATHER_PROVIDER, FORECAST_DATASET, key, resp.content, ext=".json"
        )
        row["content_hash"] = raw_ref.sha256
        store.append_bronze(
            WEATHER_PROVIDER,
            FORECAST_DATASET,
            [
                {
                    "provider": WEATHER_PROVIDER,
                    "dataset": FORECAST_DATASET,
                    "sid": fixture_key,
                    "fetched_at": received.isoformat(),
                    "raw_key": key,
                    "parser_version": WEATHER_SILVER_VERSION,
                    "raw_sha": raw_ref.sha256,
                    "payload": row,
                }
            ],
        )
        merged[key] = row
        pending.append(row)
        covered.add((fixture_key, news.bucket(received)))
        new_rows += 1
        report.fetched += 1

    if new_rows > 0 or not (root / "data.parquet").is_file():
        _publish(root, merged, pending, now_fn)
    return report
