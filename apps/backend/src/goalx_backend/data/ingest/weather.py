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


STADIUM_REGISTRY: tuple[StadiumInfo, ...] = (
    # Existing core venues (with Jingcai club aliases)
    StadiumInfo(
        "emirates",
        "Emirates Stadium",
        51.5549,
        -0.1084,
        30.0,
        "open",
        ("arsenal", "阿森纳"),
    ),
    StadiumInfo(
        "anfield",
        "Anfield",
        53.4308,
        -2.9608,
        45.0,
        "open",
        ("liverpool", "利物浦"),
    ),
    StadiumInfo(
        "etihad",
        "Etihad Stadium",
        53.4831,
        -2.2004,
        55.0,
        "open",
        ("manchester city", "曼彻斯特城", "曼城"),
    ),
    StadiumInfo(
        "bernabeu",
        "Santiago Bernabéu",
        40.4531,
        -3.6883,
        667.0,
        "retractable",
        ("bernabeu", "real madrid", "皇家马德里", "皇马"),
    ),
    StadiumInfo(
        "allianz_arena",
        "Allianz Arena",
        48.2188,
        11.6247,
        513.0,
        "open",
        ("bayern munich", "拜仁慕尼黑", "拜仁"),
    ),
    StadiumInfo(
        "san_siro",
        "San Siro",
        45.4781,
        9.1240,
        122.0,
        "open",
        ("giuseppe meazza", "ac milan", "inter milan", "AC米兰", "国际米兰"),
    ),
    StadiumInfo(
        "parc_des_princes",
        "Parc des Princes",
        48.8414,
        2.2530,
        35.0,
        "open",
        ("psg", "paris saint-germain", "巴黎圣日耳曼"),
    ),
    StadiumInfo(
        "johan_cruijff",
        "Johan Cruijff ArenA",
        52.3144,
        4.9419,
        1.0,
        "retractable",
        ("amsterdam arena", "ajax", "阿贾克斯"),
    ),
    StadiumInfo(
        "veltins_arena",
        "Veltins-Arena",
        51.5545,
        7.0676,
        55.0,
        "retractable",
        ("schalke", "沙尔克04"),
    ),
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
        ("atlanta united",),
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
    StadiumInfo(
        "saitama",
        "Saitama Stadium 2002",
        35.9031,
        139.7176,
        15.0,
        "open",
        ("urawa reds", "浦和红钻"),
    ),
    StadiumInfo(
        "maracana",
        "Maracanã",
        -22.9121,
        -43.2302,
        10.0,
        "open",
        ("maracana", "flamengo", "弗拉门戈"),
    ),
    # EPL
    StadiumInfo(
        "villa_park",
        "Villa Park",
        52.5092,
        -1.8848,
        100.0,
        "open",
        ("aston villa", "阿斯顿维拉"),
    ),
    StadiumInfo(
        "old_trafford",
        "Old Trafford",
        53.4631,
        -2.2913,
        30.0,
        "open",
        ("manchester united", "曼彻斯特联", "曼联"),
    ),
    StadiumInfo(
        "st_james_park",
        "St James' Park",
        54.9756,
        -1.6217,
        65.0,
        "open",
        ("newcastle united", "纽卡斯尔联"),
    ),
    StadiumInfo(
        "tottenham_hotspur_stadium",
        "Tottenham Hotspur Stadium",
        51.6042,
        -0.0662,
        20.0,
        "open",
        ("tottenham", "spurs", "托特纳姆热刺", "热刺"),
    ),
    StadiumInfo(
        "stamford_bridge",
        "Stamford Bridge",
        51.4817,
        -0.1910,
        10.0,
        "open",
        ("chelsea", "切尔西"),
    ),
    StadiumInfo(
        "goodison_park",
        "Hill Dickinson Stadium",
        53.4279,
        -3.0040,
        10.0,
        "open",
        ("everton", "埃弗顿", "goodison park"),
    ),
    StadiumInfo(
        "selhurst_park",
        "Selhurst Park",
        51.3983,
        -0.0855,
        60.0,
        "open",
        ("crystal palace", "水晶宫"),
    ),
    StadiumInfo(
        "london_stadium",
        "London Stadium",
        51.5387,
        -0.0166,
        10.0,
        "open",
        ("west ham", "west ham united", "西汉姆联"),
    ),
    StadiumInfo(
        "molineux",
        "Molineux Stadium",
        52.5902,
        -2.1304,
        140.0,
        "open",
        ("wolves", "wolverhampton", "伍尔弗汉普顿", "狼队"),
    ),
    StadiumInfo(
        "portman_road",
        "Portman Road",
        52.0551,
        1.1449,
        10.0,
        "open",
        ("ipswich", "ipswich town", "伊普斯维奇"),
    ),
    StadiumInfo(
        "mk_stadium",
        "MKM Stadium",
        53.7461,
        -0.3676,
        5.0,
        "open",
        ("hull city", "赫尔城"),
    ),
    StadiumInfo(
        "amex",
        "Amex Stadium",
        50.8618,
        -0.0837,
        50.0,
        "open",
        ("brighton", "布莱顿"),
    ),
    StadiumInfo(
        "vitality",
        "Vitality Stadium",
        50.7352,
        -1.8383,
        30.0,
        "open",
        ("bournemouth", "伯恩茅斯"),
    ),
    StadiumInfo(
        "gtech",
        "Gtech Community Stadium",
        51.4907,
        -0.2886,
        15.0,
        "open",
        ("brentford", "布伦特福德"),
    ),
    StadiumInfo(
        "craven_cottage",
        "Craven Cottage",
        51.4749,
        -0.2217,
        8.0,
        "open",
        ("fulham", "富勒姆"),
    ),
    StadiumInfo(
        "city_ground",
        "City Ground",
        52.9400,
        -1.1329,
        25.0,
        "open",
        ("nottingham forest", "诺丁汉森林"),
    ),
    StadiumInfo(
        "elland_road",
        "Elland Road",
        53.7778,
        -1.5722,
        65.0,
        "open",
        ("leeds united", "利兹联"),
    ),
    StadiumInfo(
        "stadium_of_light",
        "Stadium of Light",
        54.9144,
        -1.3883,
        40.0,
        "open",
        ("sunderland", "桑德兰"),
    ),
    StadiumInfo(
        "turf_moor",
        "Turf Moor",
        53.7890,
        -2.2302,
        130.0,
        "open",
        ("burnley", "伯恩利"),
    ),
    StadiumInfo(
        "st_marys",
        "St Mary's Stadium",
        50.9058,
        -1.3910,
        5.0,
        "open",
        ("southampton", "南安普敦"),
    ),
    StadiumInfo(
        "king_power",
        "King Power Stadium",
        52.6204,
        -1.1422,
        60.0,
        "open",
        ("leicester city", "莱斯特城"),
    ),
    # Championship & League One/Two
    StadiumInfo(
        "bramall_lane",
        "Bramall Lane",
        53.3703,
        -1.4708,
        80.0,
        "open",
        ("sheffield united", "谢菲尔德联"),
    ),
    StadiumInfo(
        "toughsheet",
        "Toughsheet Community Stadium",
        53.5806,
        -2.5356,
        125.0,
        "open",
        ("bolton", "bolton wanderers", "博尔顿"),
    ),
    StadiumInfo(
        "deepdale",
        "Deepdale",
        53.7720,
        -2.6881,
        45.0,
        "open",
        ("preston", "preston north end", "普雷斯顿"),
    ),
    StadiumInfo(
        "bet365_stadium",
        "bet365 Stadium",
        52.9884,
        -2.1754,
        130.0,
        "open",
        ("stoke city", "斯托克城"),
    ),
    StadiumInfo(
        "cardiff_city_stadium",
        "Cardiff City Stadium",
        51.4728,
        -3.2031,
        15.0,
        "open",
        ("cardiff city", "加的夫城"),
    ),
    StadiumInfo(
        "ewood_park",
        "Ewood Park",
        53.7286,
        -2.4892,
        105.0,
        "open",
        ("blackburn", "blackburn rovers", "布莱克本"),
    ),
    StadiumInfo(
        "sincil_bank",
        "LNER Stadium",
        53.2182,
        -0.5408,
        15.0,
        "open",
        ("lincoln city", "林肯城", "sincil bank"),
    ),
    StadiumInfo(
        "the_valley",
        "The Valley",
        51.4865,
        0.0366,
        20.0,
        "open",
        ("charlton", "charlton athletic", "查尔顿"),
    ),
    StadiumInfo(
        "cbs_arena",
        "Coventry Building Society Arena",
        52.4481,
        -1.4956,
        85.0,
        "open",
        ("coventry", "coventry city", "考文垂"),
    ),
    StadiumInfo(
        "riverside",
        "Riverside Stadium",
        54.5783,
        -1.2169,
        10.0,
        "open",
        ("middlesbrough", "米德尔斯堡"),
    ),
    StadiumInfo(
        "carrow_road",
        "Carrow Road",
        52.6221,
        1.3091,
        10.0,
        "open",
        ("norwich", "norwich city", "诺维奇"),
    ),
    StadiumInfo(
        "pride_park",
        "Pride Park Stadium",
        52.9150,
        -1.4472,
        50.0,
        "open",
        ("derby county", "德比郡"),
    ),
    StadiumInfo(
        "hawthorns",
        "The Hawthorns",
        52.5090,
        -1.9639,
        168.0,
        "open",
        ("west brom", "west bromwich", "西布罗姆维奇"),
    ),
    StadiumInfo(
        "swansea_stadium",
        "Swansea.com Stadium",
        51.6428,
        -3.9346,
        10.0,
        "open",
        ("swansea", "swansea city", "斯旺西"),
    ),
    StadiumInfo(
        "the_den",
        "The Den",
        51.4859,
        -0.0509,
        10.0,
        "open",
        ("millwall", "米尔沃尔"),
    ),
    StadiumInfo(
        "st_andrews",
        "St Andrew's",
        52.4757,
        -1.8682,
        125.0,
        "open",
        ("birmingham", "birmingham city", "伯明翰"),
    ),
    StadiumInfo(
        "stok_c_ras",
        "STōK Cae Ras",
        53.0520,
        -3.0038,
        85.0,
        "open",
        ("wrexham", "雷克斯汉姆"),
    ),
    # A-League
    StadiumInfo(
        "aami_park",
        "AAMI Park",
        -37.8251,
        144.9838,
        15.0,
        "open",
        ("melbourne city", "墨尔本城", "melbourne victory", "墨尔本胜利"),
    ),
    StadiumInfo(
        "coopers_stadium",
        "Coopers Stadium",
        -34.9073,
        138.5692,
        25.0,
        "open",
        ("adelaide united", "阿德莱德联"),
    ),
    StadiumInfo(
        "allianz_sydney",
        "Allianz Stadium Sydney",
        -33.8891,
        151.2254,
        35.0,
        "open",
        ("sydney fc", "悉尼FC"),
    ),
    StadiumInfo(
        "suncorp",
        "Suncorp Stadium",
        -27.4648,
        153.0096,
        15.0,
        "open",
        ("brisbane roar", "布里斯班狮吼"),
    ),
    StadiumInfo(
        "commbank",
        "CommBank Stadium",
        -33.8080,
        150.9999,
        20.0,
        "open",
        ("western sydney", "西悉尼漫步者"),
    ),
    StadiumInfo(
        "polytec_gosford",
        "Central Coast Stadium",
        -33.4281,
        151.3374,
        5.0,
        "open",
        ("central coast mariners", "中央海岸水手"),
    ),
    StadiumInfo(
        "hbf_park",
        "HBF Park",
        -31.9457,
        115.8700,
        20.0,
        "open",
        ("perth glory", "珀斯光荣"),
    ),
    StadiumInfo(
        "go_media",
        "Go Media Stadium",
        -36.9182,
        174.8127,
        30.0,
        "open",
        ("auckland fc", "奥克兰FC"),
    ),
    # Primeira Liga
    StadiumInfo(
        "sao_miguel",
        "Estádio de São Miguel",
        37.7453,
        -25.6762,
        30.0,
        "open",
        ("santa clara", "圣克拉拉"),
    ),
    StadiumInfo(
        "da_luz",
        "Estádio da Luz",
        38.7527,
        -9.1847,
        90.0,
        "open",
        ("benfica", "本菲卡"),
    ),
    StadiumInfo(
        "alvalade",
        "Estádio José Alvalade",
        38.7613,
        -9.1608,
        95.0,
        "open",
        ("sporting cp", "里斯本竞技", "葡萄牙体育"),
    ),
    StadiumInfo(
        "do_dragao",
        "Estádio do Dragão",
        41.1618,
        -8.5836,
        105.0,
        "open",
        ("porto", "fc porto", "波尔图"),
    ),
    StadiumInfo(
        "braga_municipal",
        "Estádio Municipal de Braga",
        41.5624,
        -8.4310,
        180.0,
        "open",
        ("braga", "布拉加"),
    ),
    # Other Big-5 & Eredivisie major clubs
    StadiumInfo(
        "camp_nou",
        "Camp Nou",
        41.3809,
        2.1228,
        45.0,
        "open",
        ("barcelona", "巴塞罗那"),
    ),
    StadiumInfo(
        "metropolitano",
        "Riyadh Air Metropolitano",
        40.4362,
        -3.5995,
        665.0,
        "open",
        ("atletico madrid", "马德里竞技"),
    ),
    StadiumInfo(
        "signal_iduna",
        "Signal Iduna Park",
        51.4926,
        7.4518,
        85.0,
        "open",
        ("borussia dortmund", "多特蒙德"),
    ),
    StadiumInfo(
        "bayarena",
        "BayArena",
        51.0383,
        7.0022,
        45.0,
        "open",
        ("leverkusen", "勒沃库森"),
    ),
    StadiumInfo(
        "red_bull_leipzig",
        "Red Bull Arena Leipzig",
        51.3458,
        12.3482,
        110.0,
        "open",
        ("rb leipzig", "莱比锡红牛"),
    ),
    StadiumInfo(
        "allianz_turin",
        "Allianz Stadium Turin",
        45.1096,
        7.6413,
        260.0,
        "open",
        ("juventus", "尤文图斯"),
    ),
    StadiumInfo(
        "olimpico_roma",
        "Stadio Olimpico",
        41.9341,
        12.4547,
        20.0,
        "open",
        ("roma", "lazio", "罗马", "拉齐奥"),
    ),
    StadiumInfo(
        "diego_maradona",
        "Stadio Diego Armando Maradona",
        40.8280,
        14.1930,
        45.0,
        "open",
        ("napoli", "那不勒斯"),
    ),
    StadiumInfo(
        "de_kuip",
        "De Kuip",
        51.8939,
        4.5232,
        1.0,
        "open",
        ("feyenoord", "费耶诺德"),
    ),
    StadiumInfo(
        "philips_stadion",
        "Philips Stadion",
        51.4417,
        5.4675,
        18.0,
        "open",
        ("psv", "埃因霍温"),
    ),
    StadiumInfo(
        "velodrome",
        "Orange Vélodrome",
        43.2698,
        5.3959,
        20.0,
        "open",
        ("marseille", "马赛"),
    ),
    StadiumInfo(
        "groupama",
        "Groupama Stadium",
        45.7652,
        4.9821,
        195.0,
        "open",
        ("lyon", "里昂"),
    ),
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
