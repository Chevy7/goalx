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
from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import utc_now_iso

WEATHER_PROVIDER = "weather"
FORECAST_DATASET = "prematch_weather_forecast"
WEATHER_SILVER_VERSION = "weather_forecast_v1"

_FORECAST_SCHEMA = pa.schema(
    [
        pa.field("fixture_key", pa.string()),
        pa.field("stadium_id", pa.string()),
        pa.field("stadium_name", pa.string()),
        pa.field("elevation_m", pa.float64()),
        pa.field("roof_type", pa.string()),
        pa.field("kickoff_utc", pa.string()),
        pa.field("forecast_issued_at", pa.string()),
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


STADIUM_REGISTRY: tuple[StadiumInfo, ...] = (
    StadiumInfo("emirates", "Emirates Stadium", 51.5549, -0.1084, 30.0, "open"),
    StadiumInfo("anfield", "Anfield", 53.4308, -2.9608, 45.0, "open"),
    StadiumInfo("etihad", "Etihad Stadium", 53.4831, -2.2004, 55.0, "open"),
    StadiumInfo(
        "bernabeu",
        "Santiago Bernabéu",
        40.4531,
        -3.6883,
        667.0,
        "retractable",
        ("bernabeu",),
    ),
    StadiumInfo("allianz_arena", "Allianz Arena", 48.2188, 11.6247, 513.0, "open"),
    StadiumInfo(
        "san_siro", "San Siro", 45.4781, 9.1240, 122.0, "open", ("giuseppe meazza",)
    ),
    StadiumInfo("parc_des_princes", "Parc des Princes", 48.8414, 2.2530, 35.0, "open"),
    StadiumInfo(
        "johan_cruijff",
        "Johan Cruijff ArenA",
        52.3144,
        4.9419,
        1.0,
        "retractable",
        ("amsterdam arena",),
    ),
    StadiumInfo("veltins_arena", "Veltins-Arena", 51.5545, 7.0676, 55.0, "retractable"),
    StadiumInfo(
        "azteca",
        "Estadio Azteca",
        19.3029,
        -99.1505,
        2200.0,
        "open",
        ("estadio azteca",),
    ),
    StadiumInfo(
        "mercedes_benz",
        "Mercedes-Benz Stadium",
        33.7554,
        -84.4010,
        320.0,
        "retractable",
    ),
    StadiumInfo(
        "sapporo_dome",
        "Sapporo Dome",
        43.0151,
        141.4098,
        60.0,
        "closed",
        ("daiwa house premist dome",),
    ),
    StadiumInfo("saitama", "Saitama Stadium 2002", 35.9031, 139.7176, 15.0, "open"),
    StadiumInfo(
        "maracana", "Maracanã", -22.9121, -43.2302, 10.0, "open", ("maracana",)
    ),
)


def resolve_stadium(
    query: str,
    *,
    overrides: Mapping[str, StadiumInfo] | None = None,
) -> StadiumInfo | None:
    """Resolve stadium metadata case-insensitively by id, name, or alias."""
    norm = query.strip().lower()
    if not norm:
        return None
    pool = list(overrides.values()) if overrides else []
    pool.extend(STADIUM_REGISTRY)
    for item in pool:
        keys = {
            item.stadium_id.lower(),
            item.name.lower(),
            *(a.lower() for a in item.aliases),
        }
        if norm in keys:
            return item
    return None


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


def parse_open_meteo_forecast(
    body: bytes,
    *,
    fixture_key: str,
    kickoff_utc: str,
    forecast_issued_at: str,
    stadium: StadiumInfo,
    observation_kind: str = "forecast",
) -> dict[str, Any]:
    """Parse Open-Meteo hourly forecast nearest kickoff with strict PIT guard."""
    is_safe, reason = validate_prematch_forecast(
        forecast_issued_at=forecast_issued_at,
        kickoff_utc=kickoff_utc,
        observation_kind=observation_kind,
    )
    if not is_safe:
        msg = f"pre-match weather rejected ({reason}): {fixture_key}"
        raise ValueError(msg)
    decoded = json.loads(body.decode("utf-8-sig"))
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
        "forecast_issued_at": forecast_issued_at,
        "forecast_hour_utc": best_dt.isoformat(timespec="seconds"),
        "observation_kind": observation_kind,
        "temperature_c": temp,
        "precipitation_mm": precip,
        "wind_gusts_kmh": wind,
        "effective_precipitation_mm": 0.0 if closed else precip,
        "effective_wind_gusts_kmh": 0.0 if closed else wind,
        "weather_code": int(raw_code) if raw_code is not None else None,
        "is_prematch_safe": True,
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
    return {str(r["fixture_key"]): r for r in pq.read_table(data_path).to_pylist()}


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

    Merges by ``fixture_key`` against existing Silver rows so incremental or
    post-kickoff runs never wipe earlier safe pre-match forecasts.
    """
    report = WeatherCollectReport()
    root = store.silver_path(WEATHER_PROVIDER, FORECAST_DATASET)
    merged = _load_existing_weather_rows(root)
    new_rows = 0
    for fixture_key, stadium_query, kickoff_utc in requests:
        now = now_fn() if now_fn is not None else datetime.now(UTC)
        if now.tzinfo is None:
            report.skipped_postmatch += 1
            continue
        ok, _reason = validate_prematch_forecast(
            forecast_issued_at=now.isoformat(timespec="seconds"),
            kickoff_utc=kickoff_utc,
            observation_kind="forecast",
        )
        if not ok:
            report.skipped_postmatch += 1
            continue
        if fixture_key in merged and store.has(
            WEATHER_PROVIDER, FORECAST_DATASET, fixture_key
        ):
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
            issued_at = now.isoformat(timespec="seconds")
            row = parse_open_meteo_forecast(
                resp.content,
                fixture_key=fixture_key,
                kickoff_utc=kickoff_utc,
                forecast_issued_at=issued_at,
                stadium=stadium,
                observation_kind="forecast",
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            report.failed[fixture_key] = f"{type(exc).__name__}: {exc}"[:120]
            logger.warning("weather forecast failed for {}: {}", fixture_key, exc)
            continue
        raw_ref = store.ingest_raw(
            WEATHER_PROVIDER, FORECAST_DATASET, fixture_key, resp.content, ext=".json"
        )
        store.append_bronze(
            WEATHER_PROVIDER,
            FORECAST_DATASET,
            [
                {
                    "provider": WEATHER_PROVIDER,
                    "dataset": FORECAST_DATASET,
                    "sid": fixture_key,
                    "fetched_at": issued_at,
                    "parser_version": WEATHER_SILVER_VERSION,
                    "raw_sha": raw_ref.sha256,
                    "payload": row,
                }
            ],
        )
        merged[fixture_key] = row
        new_rows += 1
        report.fetched += 1

    if new_rows > 0 or not (root / "data.parquet").is_file():
        all_rows = [merged[k] for k in sorted(merged)]
        silver.write_dataset_file(root, all_rows, _FORECAST_SCHEMA)
        silver.write_dataset_meta(
            root,
            {
                "silver_version": WEATHER_SILVER_VERSION,
                "rows": len(all_rows),
                "built_at": utc_now_iso(),
            },
        )
    return report
