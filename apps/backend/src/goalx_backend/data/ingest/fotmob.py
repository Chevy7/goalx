"""
轻量 FotMob 公开流补充源（Ticket 14 / D-3，零重型爬虫依赖）。

仅补齐源T 未提供的三类高价值字段：
1. 预计首发名单（``fotmob_expected_lineups``）
2. 伤停与预计伤愈归期（``fotmob_injuries``）
3. 早期/补充 ``xG`` 与 ``xGOT``（``fotmob_xg``，保留 ``0.0`` 不误丢）

遇到 HTTP 429/403 立即优雅降级（记 ``stopped='rate_limited'`` 不崩溃）；
零网络重放严格继承 ``raw_artifacts.fetched_at``（缺则 ``raw_mtime``），
损坏 `.json.gz` 自动调用 ``quarantine_raw`` 留证。
"""

from __future__ import annotations

import json
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import news, pit, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import team_news
from goalx_backend.db import utc_now_iso

FOTMOB_PROVIDER = "fotmob"
MATCH_DETAILS_DATASET = "match_details"
EXPECTED_LINEUPS_DATASET = "fotmob_expected_lineups"
INJURIES_DATASET = "fotmob_injuries"
XG_DATASET = "fotmob_xg"
FOTMOB_BRONZE_VERSION = "fotmob_match_details_v1"
FOTMOB_SILVER_VERSION = "fotmob_silver_v2"

_EXPECTED_LINEUPS_SCHEMA = pa.schema(
    [
        pa.field("match_id", pa.string()),
        pa.field("sid", pa.string()),
        pa.field("snapshot_bucket", pa.string()),
        pa.field("content_hash", pa.string()),
        pa.field("side", pa.string()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("is_predicted", pa.bool_()),
        pa.field("position", pa.string()),
        pa.field("rating", pa.float64()),
        pa.field("observed_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
    ]
)

_INJURIES_SCHEMA = pa.schema(
    [
        pa.field("match_id", pa.string()),
        pa.field("sid", pa.string()),
        pa.field("snapshot_bucket", pa.string()),
        pa.field("content_hash", pa.string()),
        pa.field("side", pa.string()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("reason", pa.string()),
        pa.field("expected_return", pa.string()),
        pa.field("observed_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
    ]
)

_XG_SCHEMA = pa.schema(
    [
        pa.field("match_id", pa.string()),
        pa.field("sid", pa.string()),
        pa.field("snapshot_bucket", pa.string()),
        pa.field("content_hash", pa.string()),
        pa.field("home_xg", pa.float64()),
        pa.field("away_xg", pa.float64()),
        pa.field("home_xgot", pa.float64()),
        pa.field("away_xgot", pa.float64()),
        pa.field("observed_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
    ]
)

_RATE_LIMIT_STATUSES = frozenset({403, 429})


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _first_present(mapping: Mapping[str, Any], *keys: str) -> object:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _extract_side_lineup(
    block: dict[str, Any],
    *,
    side: str,
    match_id: str,
    sid: str | None,
    observed_at: str,
    timestamp_provenance: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lineup_rows: list[dict[str, Any]] = []
    injury_rows: list[dict[str, Any]] = []
    is_predicted = bool(
        _first_present(block, "isPredicted", "is_predicted", "predicted")
    )
    players = _as_list(
        _first_present(block, "starters", "expectedLineup", "players", "lineup")
    )
    for raw in players:
        p = _as_dict(raw)
        if not p:
            continue
        pid = _first_present(p, "id", "playerId", "player_id")
        name = _first_present(p, "name", "playerName")
        pos = _first_present(p, "position", "usualPosition", "role")
        rating = silver.to_float(_first_present(p, "rating", "score"))
        pred_flag = _first_present(p, "isPredicted", "is_predicted")
        lineup_rows.append(
            {
                "match_id": match_id,
                "sid": sid,
                "side": side,
                "player_id": str(pid) if pid is not None else None,
                "player_name": str(name) if name is not None else None,
                "team_id": str(block.get("id") or block.get("teamId") or ""),
                "expected_value": silver.to_float(p.get("marketValue")),
                "is_predicted": bool(pred_flag)
                if pred_flag is not None
                else is_predicted,
                "position": str(pos) if pos is not None else None,
                "rating": rating,
                "observed_at": observed_at,
                "timestamp_provenance": timestamp_provenance,
            }
        )
    for raw in _as_list(_first_present(block, "unavailable", "injuries")):
        inj = _as_dict(raw)
        if not inj:
            continue
        pid = _first_present(inj, "id", "playerId", "player_id")
        name = _first_present(inj, "name", "playerName")
        unavail = _as_dict(inj.get("unavailability"))
        reason = _first_present(inj, "reason", "type") or unavail.get("type")
        expected_return = _first_present(
            inj, "expectedReturn", "expected_return", "returnDate"
        ) or unavail.get("expectedReturn")
        injury_rows.append(
            {
                "match_id": match_id,
                "sid": sid,
                "side": side,
                "player_id": str(pid) if pid is not None else None,
                "player_name": str(name) if name is not None else None,
                "state": inj.get("status"),
                "reason": str(reason) if reason is not None else None,
                "expected_return": (
                    str(expected_return) if expected_return is not None else None
                ),
                "observed_at": observed_at,
                "timestamp_provenance": timestamp_provenance,
            }
        )
    return lineup_rows, injury_rows


_STAT_PAIR_LEN = 2


def _iter_stat_items(obj: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    stats_root = _as_dict(_as_dict(obj.get("content")).get("stats"))
    periods = _as_dict(stats_root.get("Periods"))
    all_stats = _as_dict(periods.get("All"))
    groups = _as_list(all_stats.get("stats") or stats_root.get("stats"))
    out: list[tuple[str, list[Any]]] = []
    for group in groups:
        for raw_item in _as_list(_as_dict(group).get("stats")):
            item = _as_dict(raw_item)
            vals = _as_list(item.get("stats"))
            if len(vals) >= _STAT_PAIR_LEN:
                key = str(_first_present(item, "key", "title") or "").lower()
                out.append((key, vals))
    return out


def _extract_xg_row(
    obj: dict[str, Any],
    *,
    match_id: str,
    sid: str | None,
    observed_at: str,
    timestamp_provenance: str,
) -> dict[str, Any] | None:
    top_xg = _as_dict(obj.get("expected_goals") or obj.get("expectedGoals"))
    home_xg = silver.to_float(top_xg.get("home")) if top_xg else None
    away_xg = silver.to_float(top_xg.get("away")) if top_xg else None
    home_xgot: float | None = None
    away_xgot: float | None = None

    for key, vals in _iter_stat_items(obj):
        if key in ("expected_goals", "xg", "expected goals (xg)"):
            home_xg = silver.to_float(vals[0]) if home_xg is None else home_xg
            away_xg = silver.to_float(vals[1]) if away_xg is None else away_xg
        elif key in ("expected_goals_on_target", "xgot", "xg on target (xgot)"):
            home_xgot = silver.to_float(vals[0]) if home_xgot is None else home_xgot
            away_xgot = silver.to_float(vals[1]) if away_xgot is None else away_xg

    if all(v is None for v in (home_xg, away_xg, home_xgot, away_xgot)):
        return None
    return {
        "match_id": match_id,
        "sid": sid,
        "home_xg": home_xg,
        "away_xg": away_xg,
        "home_xgot": home_xgot,
        "away_xgot": away_xgot,
        "observed_at": observed_at,
        "timestamp_provenance": timestamp_provenance,
    }


def parse_match_details(
    body: bytes,
    *,
    match_id: str,
    sid: str | None = None,
    observed_at: str = "",
    timestamp_provenance: str = "raw_artifacts",
) -> dict[str, Any]:
    """Parse FotMob matchDetails JSON into expected lineups, injuries, and xG."""
    decoded = json.loads(body.decode("utf-8-sig"))
    if not isinstance(decoded, dict):
        msg = f"fotmob matchDetails must be a JSON object (match_id={match_id})"
        raise ValueError(msg)
    content = _as_dict(decoded.get("content"))
    lineup_root = _as_dict(content.get("lineup") or decoded.get("lineup"))
    home_block = _as_dict(lineup_root.get("homeTeam") or lineup_root.get("home"))
    away_block = _as_dict(lineup_root.get("awayTeam") or lineup_root.get("away"))
    h_lu, h_inj = _extract_side_lineup(
        home_block,
        side="home",
        match_id=match_id,
        sid=sid,
        observed_at=observed_at,
        timestamp_provenance=timestamp_provenance,
    )
    a_lu, a_inj = _extract_side_lineup(
        away_block,
        side="away",
        match_id=match_id,
        sid=sid,
        observed_at=observed_at,
        timestamp_provenance=timestamp_provenance,
    )
    xg_row = _extract_xg_row(
        decoded,
        match_id=match_id,
        sid=sid,
        observed_at=observed_at,
        timestamp_provenance=timestamp_provenance,
    )
    return {
        "match_id": match_id,
        "sid": sid,
        "official": lineup_root.get("confirmed") is True
        or all(b.get("isPredicted") is False for b in (home_block, away_block)),
        "kickoff": _as_dict(decoded.get("general")).get("matchTimeUTC"),
        "expected_lineups": h_lu + a_lu,
        "injuries": h_inj + a_inj,
        "xg": [xg_row] if xg_row is not None else [],
    }


@dataclass
class FotmobCollectStats:
    """Summary of one FotMob supplemental fetch batch."""

    requested: int = 0
    cached: int = 0
    fetched: int = 0
    stopped: str | None = None
    failed: dict[str, str] = field(default_factory=dict)


def parse_daily_schedule(body: bytes) -> list[dict[str, str]]:
    """Parse FotMob daily ``matches?date=YYYYMMDD`` JSON into flat schedule items."""
    decoded = json.loads(body.decode("utf-8-sig"))
    if not isinstance(decoded, dict):
        return []
    out: list[dict[str, str]] = []
    for league in _as_list(decoded.get("leagues")):
        lg = _as_dict(league)
        for raw_match in _as_list(lg.get("matches")):
            m = _as_dict(raw_match)
            mid = _first_present(m, "id", "matchId")
            home = _as_dict(m.get("home"))
            away = _as_dict(m.get("away"))
            status = _as_dict(m.get("status"))
            h_name = str(_first_present(home, "name", "longName") or "").strip()
            a_name = str(_first_present(away, "name", "longName") or "").strip()
            ko = str(
                _first_present(status, "utcTime")
                or _first_present(m, "timeUTC", "kickoff_utc")
                or ""
            ).strip()
            if mid is not None and h_name and a_name and ko:
                out.append(
                    {
                        "id": str(mid),
                        "home_name": h_name,
                        "away_name": a_name,
                        "kickoff_utc": ko,
                    }
                )
    return out


def fetch_daily_schedule(
    client: httpx.Client,
    settings: Settings,
    date_yyyymmdd: str,
) -> list[dict[str, str]]:
    """Fetch FotMob daily public schedule summary for auto-linking."""
    if not settings.fotmob_enabled:
        return []
    base = settings.fotmob_base_url.rstrip("/")
    resp = client.get(
        f"{base}/matches",
        params={"date": date_yyyymmdd},
        timeout=15.0,
    )
    if resp.status_code in _RATE_LIMIT_STATUSES:
        logger.warning("fotmob schedule rate limited ({})", resp.status_code)
        return []
    resp.raise_for_status()
    return parse_daily_schedule(resp.content)


def collect_match_details(  # noqa: PLR0913 - transport, clock and independent identity inputs
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    match_ids: Sequence[str],
    *,
    sid_map: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    resolve: team_news.Resolve | None = None,
    kickoff: datetime | None = None,
    refresh: bool = False,
    min_interval_seconds: float = 1.5,
    sleeper: Callable[[float], None] = time.sleep,
) -> FotmobCollectStats:
    """Fetch FotMob matchDetails JSON with caching and 429/403 graceful backoff."""
    stats = FotmobCollectStats()
    if not settings.fotmob_enabled:
        stats.stopped = "disabled"
        return stats
    base = settings.fotmob_base_url.rstrip("/")
    versions = store.raw_fetched_at_map(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET)
    covered = {k.rsplit("--", 1)[0] for k in versions if "--" in k}
    for match_id in dict.fromkeys(match_ids):
        if not refresh and f"{match_id}--{news.bucket(clock())}" in covered:
            stats.cached += 1
            continue
        if stats.requested > 0 and min_interval_seconds > 0:
            sleeper(min_interval_seconds)
        stats.requested += 1
        try:
            resp = client.get(
                f"{base}/matchDetails",
                params={"matchId": match_id},
                timeout=15.0,
            )
            if resp.status_code in _RATE_LIMIT_STATUSES:
                stats.stopped = "rate_limited"
                stats.failed[match_id] = f"HTTP {resp.status_code}"
                logger.warning(
                    "fotmob rate limited ({}) at match_id={} — degrading gracefully",
                    resp.status_code,
                    match_id,
                )
                break
            resp.raise_for_status()
            body = resp.content
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            stats.failed[match_id] = f"{type(exc).__name__}: {exc}"[:120]
            logger.warning("fotmob fetch failed for {}: {}", match_id, exc)
            continue
        received = clock()
        key = team_news.raw_key(match_id, received, body)
        raw_ref = store.ingest_raw(
            FOTMOB_PROVIDER, MATCH_DETAILS_DATASET, key, body, ext=".json"
        )
        observed_at = received.isoformat()
        sid = sid_map.get(match_id) if sid_map else None
        try:
            payload = parse_match_details(
                body, match_id=match_id, sid=sid, observed_at=observed_at
            )
        except ValueError as exc:
            stats.failed[match_id] = f"{type(exc).__name__}: {exc}"[:120]
            logger.warning("fotmob parse failed for {}: {}", match_id, exc)
            continue
        if sid:
            ctx = team_news.Context(
                sid,
                kickoff or pit.utc_time(payload["kickoff"]),
                received,
                raw_ref.sha256,
                "fotmob",
            )
            ids = [
                p["player_id"]
                for p in payload["expected_lineups"]
                if p.get("player_id")
            ]
            sheet = team_news.normalize(
                ctx, payload, resolve(ids, received) if resolve else {}
            )
            news.publish(store, sheet, clock=clock)
        store.append_bronze(
            FOTMOB_PROVIDER,
            MATCH_DETAILS_DATASET,
            [
                {
                    "provider": FOTMOB_PROVIDER,
                    "dataset": MATCH_DETAILS_DATASET,
                    "sid": sid,
                    "raw_key": key,
                    "fetched_at": observed_at,
                    "parser_version": FOTMOB_BRONZE_VERSION,
                    "raw_sha": raw_ref.sha256,
                    "payload": payload,
                }
            ],
        )
        stats.fetched += 1
    return stats


@dataclass
class FotmobSilverReport:
    """Summary of one zero-network FotMob Silver rebuild."""

    files_scanned: int = 0
    lineup_rows: int = 0
    injury_rows: int = 0
    xg_rows: int = 0
    raw_mtime_fallbacks: int = 0
    failed_ids: list[str] = field(default_factory=list)
    built_at: str = ""


def _resolve_raw_ts(
    store: CorpusStore, match_id: str, raw_file: Path
) -> tuple[str, str]:
    recorded = store.raw_fetched_at(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET, match_id)
    if recorded:
        return recorded, "raw_artifacts"
    mtime = raw_file.stat().st_mtime
    return datetime.fromtimestamp(mtime, tz=UTC).isoformat(
        timespec="seconds"
    ), "raw_mtime"


def _bronze_sid_map(store: CorpusStore) -> dict[str, str]:
    """Recover ``match_id -> sid`` mappings recorded in FotMob bronze envelopes."""
    resolved: dict[str, str] = {}
    bronze_path = store.bronze_path(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET)
    if not bronze_path.is_file():
        return resolved
    for line in store.iter_bronze_lines(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = _as_dict(row.get("payload"))
        mid = payload.get("match_id")
        sid = payload.get("sid")
        if mid is not None and sid is not None and str(sid):
            resolved[str(row.get("raw_key") or mid)] = str(sid)
    return resolved


def build_fotmob_silver(
    store: CorpusStore,
    *,
    sid_map: Mapping[str, str] | None = None,
) -> FotmobSilverReport:
    """Zero-network replay local ``fotmob/match_details`` raw files to Silver."""
    report = FotmobSilverReport(built_at=utc_now_iso())
    raw_dir = store.raw_dir(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET)
    known_sids = _bronze_sid_map(store)
    if sid_map:
        known_sids.update(sid_map)
    lineup_rows: list[dict[str, Any]] = []
    injury_rows: list[dict[str, Any]] = []
    xg_rows: list[dict[str, Any]] = []

    if raw_dir.is_dir():
        for path in sorted(raw_dir.glob("*.json.gz")):
            key = path.name.removesuffix(".json.gz")
            match_id = key.split("--", 1)[0]
            report.files_scanned += 1
            observed_at, provenance = _resolve_raw_ts(store, key, path)
            if provenance == "raw_mtime":
                report.raw_mtime_fallbacks += 1
            try:
                body = store.read_raw(
                    FOTMOB_PROVIDER, MATCH_DETAILS_DATASET, key, ext=".json"
                )
            except (OSError, EOFError, zlib.error) as exc:
                store.quarantine_raw(
                    FOTMOB_PROVIDER,
                    MATCH_DETAILS_DATASET,
                    key,
                    ext=".json",
                    reason=f"fotmob: {type(exc).__name__}: {exc}",
                )
                report.failed_ids.append(match_id)
                continue
            try:
                parsed = parse_match_details(
                    body,
                    match_id=match_id,
                    sid=known_sids.get(key)
                    if "--" in key
                    else known_sids.get(match_id),
                    observed_at=observed_at,
                    timestamp_provenance=provenance,
                )
            except (ValueError, UnicodeDecodeError) as exc:
                logger.warning("fotmob replay parse failed for {}: {}", match_id, exc)
                report.failed_ids.append(match_id)
                continue
            digest = store.raw_sha(FOTMOB_PROVIDER, MATCH_DETAILS_DATASET, key)
            for row in parsed["expected_lineups"] + parsed["injuries"] + parsed["xg"]:
                row["snapshot_bucket"] = key.split("--")[1] if "--" in key else None
                row["content_hash"] = digest
            lineup_rows.extend(parsed["expected_lineups"])
            injury_rows.extend(parsed["injuries"])
            xg_rows.extend(parsed["xg"])

    for dataset_name, rows, schema in (
        (EXPECTED_LINEUPS_DATASET, lineup_rows, _EXPECTED_LINEUPS_SCHEMA),
        (INJURIES_DATASET, injury_rows, _INJURIES_SCHEMA),
        (XG_DATASET, xg_rows, _XG_SCHEMA),
    ):
        root = store.silver_path(FOTMOB_PROVIDER, dataset_name)
        silver.write_dataset_file(root, rows, schema)
        silver.write_dataset_meta(
            root,
            {
                "silver_version": FOTMOB_SILVER_VERSION,
                "rows": len(rows),
                "built_at": report.built_at,
            },
        )
    report.lineup_rows = len(lineup_rows)
    report.injury_rows = len(injury_rows)
    report.xg_rows = len(xg_rows)
    return report
