"""
源T 存量原件零网络深度物化（Ticket 12 / D-3 / Rule R2）。

严格复用 ``srct`` 既有解析原语与真实存档 HTML/JS/JSON 形态：
1. 统计页 15 键 JSON → 5 组向后兼容 Silver Parquet（保留原 ``xg_observation``）：
   - ``srct_half_stats``（含 ``half_sum_mismatch > 0.05`` 与 ``npxg_clamped``）
   - ``srct_match_events``（单主容器去重，红牌暴露时长按最早红牌并集 ``<= 90``）
   - ``srct_lineups_deep`` / ``srct_injuries_deep`` / ``srct_player_ratings``
2. 日页（真实 ``_ROW_EPL`` 形态）→ 列位解析半场比分（列 6）与红黄牌 GIF（列 3/5）。
3. 欧赔 JS（真实 ``SAMPLE_ODDS_JS``）→ 复用 ``srct.parse_odds_page`` / ``_js_var``，
   提取原生数字 ID、双语队名（``srct_en``）及 ``cid1129`` 竞彩参考价。
4. 分析页（真实 ``SAMPLE_ANALYSIS_BYTES``）→ 复用 ``homeScoreStr``/``guestScoreStr`` 与
   ``srct._DETAIL_REFEREE_RE``，强制 tz-aware 严格赛前 PIT 守卫。
5. 统计页 vs 旧详情页按 **SID 交集** Fail-Closed 覆盖率对账门。
"""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pyarrow as pa

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct
from goalx_backend.db import utc_now_iso

# 常数（Rule R2）
PENALTY_XG = 0.76
HALF_SUM_TOLERANCE = 0.05
FULL_MATCH_MINUTES = 90
JC_REFERENCE_CID = "1129"
HOME_CELL_IDX = 3
AWAY_CELL_IDX = 5
HT_SCORE_CELL_IDX = 6

HALF_STATS_DATASET = "srct_half_stats"
EVENTS_DATASET = "srct_match_events"
LINEUPS_DEEP_DATASET = "srct_lineups_deep"
INJURIES_DEEP_DATASET = "srct_injuries_deep"
PLAYER_RATINGS_DATASET = "srct_player_ratings"
DAY_HALFTIME_DATASET = "srct_day_halftime"
ODDS_ENTITIES_DATASET = "srct_odds_entities"
ANALYSIS_DEEP_DATASET = "srct_analysis_deep"
SILVER_DEEP_VERSION = "srct_deep_v3"

_STATS_JSON_MARKER = "var jsonData"
_HT_TEXT_RE = re.compile(r"(\d+)\s*-\s*(\d+)")
# 真实源T 日页徽标: <img src='/bf_img/yellow2.gif'> / <img src='/bf_img/redcard1.gif'>
_CARD_GIF_RE = re.compile(
    r"src=['\"]?[^'\"\s>]*/(redcard|yellow)(\d*)\.gif['\"]?", re.I
)
_INJURY_MIN_RE = re.compile(r"^(\d+)(?:\+(\d+))?")

# 真实源T 统计页 kind 码（对齐 test_ingest_srct.SAMPLE_STATS_XG_HTML）
_KIND_MAP: dict[str, str] = {
    "EXPECTED_GOALS": "xg",
    "XG": "xg",
    "EXPECTED_GOALS_ON_TARGET": "xgot",
    "XGOT": "xgot",
    "XGOPEN_PLAY": "xg_open_play",
    "XGNON_PENALTY": "npxg_native",
    "SHOOT": "shots",
    "SHOTS": "shots",
    "TOTAL_SHOTS": "shots",
    "TARGET": "shots_on_target",
    "SHOOT_ON_TARGET": "shots_on_target",
    "SHOTS_ON_TARGET": "shots_on_target",
    "BIG_CHANCES": "big_chances",
    "TIOBX": "box_shots",
    "SHOOT_INSIDE": "box_shots",
    "SHOTS_INSIDE_BOX": "box_shots",
    "POSSESSION": "possession",
    "BALL_POSSESSION": "possession",
    "CONTROL_PERCENT": "possession",
    "HALF_CONTROL_PERCENT": "possession",
    "CORNER": "corners",
    "CORNERS": "corners",
    "HALF_CORNER": "corners",
    "DANGEROUS_ATTACK": "dangerous_attacks",
    "DANGEROUS_ATTACKS": "dangerous_attacks",
}

_HALF_STATS_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("period", pa.string()),  # full | first_half | second_half
        pa.field("has_xg", pa.bool_()),
        pa.field("home_xg", pa.float64()),
        pa.field("away_xg", pa.float64()),
        pa.field("home_xgot", pa.float64()),
        pa.field("away_xgot", pa.float64()),
        pa.field("home_xg_open_play", pa.float64()),
        pa.field("away_xg_open_play", pa.float64()),
        pa.field("home_npxg_source", pa.string()),
        pa.field("away_npxg_source", pa.string()),
        pa.field("events_complete", pa.bool_()),
        pa.field("home_npxg", pa.float64()),
        pa.field("away_npxg", pa.float64()),
        pa.field("npxg_clamped", pa.bool_()),
        pa.field("home_penalties", pa.int16()),
        pa.field("away_penalties", pa.int16()),
        # 本队减员并集时长（<= 90 分钟，非球员分钟累加）
        pa.field("home_red_minutes", pa.int16()),
        pa.field("away_red_minutes", pa.int16()),
        pa.field("home_shots", pa.float64()),
        pa.field("away_shots", pa.float64()),
        pa.field("home_shots_on_target", pa.float64()),
        pa.field("away_shots_on_target", pa.float64()),
        pa.field("home_big_chances", pa.float64()),
        pa.field("away_big_chances", pa.float64()),
        pa.field("home_box_shots", pa.float64()),
        pa.field("away_box_shots", pa.float64()),
        pa.field("home_possession", pa.float64()),
        pa.field("away_possession", pa.float64()),
        pa.field("home_corners", pa.float64()),
        pa.field("away_corners", pa.float64()),
        pa.field("home_dangerous_attacks", pa.float64()),
        pa.field("away_dangerous_attacks", pa.float64()),
        pa.field("half_sum_mismatch", pa.bool_()),
        pa.field("extra_json", pa.string()),
        pa.field("fetched_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_EVENTS_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("event_idx", pa.int32()),
        pa.field("minute", pa.int16()),
        pa.field("injury_minute", pa.int16()),
        pa.field("side", pa.string()),
        pa.field("kind", pa.string()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("detail_json", pa.string()),
        pa.field("fetched_at", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_LINEUPS_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("side", pa.string()),
        pa.field("team_id", pa.string()),
        pa.field("formation", pa.string()),
        pa.field("is_starter", pa.bool_()),
        pa.field("position", pa.string()),
        pa.field("is_predicted", pa.bool_()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("age", pa.int16()),
        pa.field("expected_value", pa.float64()),
        pa.field("site_x", pa.float64()),
        pa.field("site_y", pa.float64()),
        pa.field("fetched_at", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_INJURIES_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("side", pa.string()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("reason", pa.string()),
        pa.field("expected_return", pa.string()),
        pa.field("fetched_at", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_RATINGS_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("side", pa.string()),
        pa.field("player_id", pa.string()),
        pa.field("player_name", pa.string()),
        pa.field("rating", pa.float64()),
        pa.field("minutes", pa.int16()),
        pa.field("metrics_json", pa.string()),
        pa.field("fetched_at", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_DAY_HALFTIME_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("day_key", pa.string()),
        pa.field("ht_home_goals", pa.int16()),
        pa.field("ht_away_goals", pa.int16()),
        pa.field("home_red_cards", pa.int16()),
        pa.field("away_red_cards", pa.int16()),
        pa.field("home_yellow_cards", pa.int16()),
        pa.field("away_yellow_cards", pa.int16()),
        pa.field("fetched_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_ODDS_ENTITIES_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("schedule_id", pa.string()),
        pa.field("home_team_id", pa.int64()),
        pa.field("away_team_id", pa.int64()),
        pa.field("league_id", pa.int64()),
        pa.field("home_cn", pa.string()),
        pa.field("away_cn", pa.string()),
        pa.field("league_cn", pa.string()),
        pa.field("home_en", pa.string()),
        pa.field("away_en", pa.string()),
        pa.field("league_en", pa.string()),
        pa.field("cid1129_json", pa.string()),
        pa.field("fetched_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)

_ANALYSIS_DEEP_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("referee", pa.string()),
        pa.field("standings_rows", pa.int32()),
        pa.field("home_standings_json", pa.string()),
        pa.field("away_standings_json", pa.string()),
        pa.field("home_future_count", pa.int32()),
        pa.field("away_future_count", pa.int32()),
        pa.field("fetched_at", pa.string()),
        pa.field("timestamp_provenance", pa.string()),
        pa.field("first_materialized_at", pa.string()),
    ]
)


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _first_present(mapping: dict[str, Any], *keys: str) -> object:
    """按顺序返回首个非 None 键（保留 0 / 0.0 / False）。"""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _to_int(value: object) -> int | None:
    num = silver.to_float(value)
    return int(num) if num is not None else None


def _parse_minute_pair(raw: object) -> tuple[int, int]:
    if raw is None:
        return 0, 0
    if isinstance(raw, (int, float)):
        return int(raw), 0
    m = _INJURY_MIN_RE.match(str(raw).strip())
    if m is None:
        return 0, 0
    return int(m.group(1)), int(m.group(2) or 0)


def _stat_float(raw: object) -> float | None:
    if isinstance(raw, str):
        cleaned = raw.strip().rstrip("%").strip()
        return silver.to_float(cleaned) if cleaned else None
    return silver.to_float(raw)


def _extract_stat_dict(
    items: list[Any],
) -> dict[str, tuple[float | None, float | None]]:
    out: dict[str, tuple[float | None, float | None]] = {}
    for raw in items:
        item = _as_dict(raw)
        kind_raw = str(item.get("kind") or "").upper()
        canon = _KIND_MAP.get(kind_raw)
        if canon is None:
            continue
        h_val = _stat_float(_as_dict(item.get("home")).get("value"))
        a_val = _stat_float(_as_dict(item.get("away")).get("value"))
        if h_val is None and "home_value" in item:
            h_val = _stat_float(item.get("home_value"))
        if a_val is None and "away_value" in item:
            a_val = _stat_float(item.get("away_value"))
        out[canon] = (h_val, a_val)
    return out


def _normalize_side(raw: object) -> str:
    if isinstance(raw, bool):
        return "home" if raw else "away"
    text = str(raw).lower() if raw is not None else ""
    if text in ("1", "home", "h", "主", "true"):
        return "home"
    if text in ("2", "0", "away", "guest", "a", "客", "false"):
        return "away"
    return "unknown"


def _normalize_event_kind(raw_item: dict[str, Any]) -> str:
    kind_raw = str(_first_present(raw_item, "kind", "type", "eventType") or "").lower()
    mapping: dict[str, str] = {
        "penalty_goal": "penalty_goal",
        "penalty": "penalty_goal",
        "penalty_missed": "penalty_missed",
        "missed_penalty": "penalty_missed",
        "own_goal": "own_goal",
        "goal": "goal",
        "yellow": "yellow",
        "yellow_card": "yellow",
        "second_yellow": "second_yellow",
        "yellow_red": "second_yellow",
        "red": "red",
        "red_card": "red",
        "sub": "sub",
        "substitution": "sub",
        "var": "var",
    }
    return mapping.get(kind_raw, kind_raw or "unknown")


_NESTED_EVENT_KIND: tuple[tuple[str, str], ...] = (
    ("goalIn", "goal"),
    ("penaltyKick", "penalty_goal"),
    ("penaltyKickMiss", "penalty_missed"),
    ("ownGoal", "own_goal"),
    ("yellowCard", "yellow"),
    ("redCard", "red"),
    ("doubleYellowToRed", "second_yellow"),
    ("changePlayer", "sub"),
    ("videoReferee", "var"),
)


def _extract_nested_event(
    item: dict[str, Any],
) -> tuple[str, str, str | None, str | None] | None:
    """Parse real Source T ``events.eventList`` nested event objects."""
    if "matchProcess" in item and not any(k in item for k, _ in _NESTED_EVENT_KIND):
        return None
    for nested_key, canon_kind in _NESTED_EVENT_KIND:
        payload = item.get(nested_key)
        if not isinstance(payload, dict):
            continue
        side = _normalize_side(item.get("kind"))
        player = (
            _as_dict(payload.get("onPlayer"))
            if nested_key == "changePlayer"
            else _as_dict(payload.get("player"))
        )
        pid = _first_present(player, "id", "playerId", "player_id")
        name = _first_present(player, "name", "playerName")
        return (
            side,
            canon_kind,
            str(pid) if pid is not None else None,
            str(name) if name is not None else None,
        )
    return None


def _event_source(obj: dict[str, Any]) -> tuple[list[Any], bool]:
    # A goals list alone cannot certify zero red cards or no missed penalties.
    for key in ("events", "matchEvent", "eventList", "incidents", "goalList"):
        raw = obj.get(key)
        if isinstance(raw, dict):
            raw = _first_present(raw, "eventList", "itemList")
        if isinstance(raw, list):
            return raw, key != "goalList"
    return [], False


def _extract_events(obj: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    raw_events, complete = _event_source(obj)
    seen: set[tuple[int, int, str, str | None, str]] = set()
    events: list[dict[str, Any]] = []
    for raw in raw_events:
        item = _as_dict(raw)
        if not item:
            complete = False
            continue
        nested = _extract_nested_event(item)
        if nested is None:
            if "matchProcess" in item:
                continue
            side = _normalize_side(_first_present(item, "side", "isHome"))
            kind = _normalize_event_kind(item)
            pid = _first_present(item, "playerId", "player_id")
            pid_str = str(pid) if pid is not None else None
            name_raw = _first_present(item, "playerName", "name")
            name_str = str(name_raw) if name_raw is not None else None
        else:
            side, kind, pid_str, name_str = nested
        raw_minute = _first_present(item, "minute", "time", "eventTime")
        if kind in {"red", "second_yellow", "penalty_goal", "penalty_missed"} and (
            side not in ("home", "away")
            or not _INJURY_MIN_RE.match(str(raw_minute).strip())
        ):
            complete = False
        minute, injury_min = _parse_minute_pair(raw_minute)
        dedupe_key = (minute, injury_min, side, pid_str, kind)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        events.append(
            {
                "event_idx": len(events),
                "minute": minute,
                "injury_minute": injury_min,
                "side": side,
                "kind": kind,
                "player_id": pid_str,
                "player_name": name_str,
                "detail_json": json.dumps(item, ensure_ascii=False, sort_keys=True),
            }
        )
    return events, complete


def _derive_penalties_and_red_minutes(
    events: list[dict[str, Any]],
) -> tuple[int, int, int, int]:
    """
    返回 (home_penalties, away_penalties, home_red_minutes, away_red_minutes)。

    ``*_red_minutes`` 定义为本队至少少打 1 人的并集时长（``[0, 90]``，
    多张红牌取最早红牌至终场，不累加溢出 90）。
    """
    home_pen = away_pen = 0
    home_earliest_red: int | None = None
    away_earliest_red: int | None = None
    for ev in events:
        side = ev["side"]
        kind = ev["kind"]
        minute = max(0, min(FULL_MATCH_MINUTES, int(ev["minute"])))
        if kind in ("penalty_goal", "penalty_missed"):
            if side == "home":
                home_pen += 1
            elif side == "away":
                away_pen += 1
        elif kind in ("red", "second_yellow"):
            if side == "home":
                home_earliest_red = (
                    minute
                    if home_earliest_red is None
                    else min(home_earliest_red, minute)
                )
            elif side == "away":
                away_earliest_red = (
                    minute
                    if away_earliest_red is None
                    else min(away_earliest_red, minute)
                )
    home_red = (
        FULL_MATCH_MINUTES - home_earliest_red if home_earliest_red is not None else 0
    )
    away_red = (
        FULL_MATCH_MINUTES - away_earliest_red if away_earliest_red is not None else 0
    )
    return home_pen, away_pen, home_red, away_red


def _extract_side_lineups(
    side: str,
    block: dict[str, Any],
    *,
    fallback_team_id: object = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    team_id = _first_present(block, "teamId", "team_id")
    if team_id is None:
        team_id = fallback_team_id
    formation = block.get("formation")
    lineups: list[dict[str, Any]] = []
    injuries: list[dict[str, Any]] = []
    for is_starter, key in ((True, "starters"), (False, "substitutes")):
        players = _as_list(block.get(key))
        if not players and is_starter:
            players = _as_list(block.get("main"))
        if not players and not is_starter:
            players = _as_list(block.get("backup"))
        for raw in players:
            p = _as_dict(raw)
            pid = _first_present(p, "playerId", "player_id", "Id", "id")
            name = _first_present(p, "name", "playerName")
            lineups.append(
                {
                    "side": side,
                    "team_id": str(team_id) if team_id is not None else None,
                    "formation": str(formation) if formation is not None else None,
                    "is_starter": is_starter,
                    "position": str(
                        _first_present(p, "position", "role", "usualPosition") or ""
                    ),
                    "is_predicted": True
                    if block.get("isPredicted") is True
                    or block.get("confirmed") is False
                    or p.get("confirmed") is False
                    else p.get("isPredicted", block.get("isPredicted")),
                    "player_id": str(pid) if pid is not None else None,
                    "player_name": str(name) if name is not None else None,
                    "age": _to_int(p.get("age")),
                    "expected_value": silver.to_float(
                        _first_present(p, "expectedValue", "expected_value")
                    ),
                    "site_x": silver.to_float(_first_present(p, "siteX", "site_x")),
                    "site_y": silver.to_float(_first_present(p, "siteY", "site_y")),
                }
            )
    for raw in _as_list(_first_present(block, "injuries", "injury")):
        inj = _as_dict(raw)
        if not inj:
            continue
        pid = _first_present(inj, "playerId", "player_id", "Id", "id")
        name = _first_present(inj, "name", "playerName")
        ret = _first_present(inj, "expectedReturn", "returnDate")
        reason = _first_present(inj, "reason", "injuryReason", "injuryReson")
        injuries.append(
            {
                "side": side,
                "player_id": str(pid) if pid is not None else None,
                "player_name": str(name) if name is not None else None,
                "state": inj.get("status"),
                "reason": str(reason) if reason is not None else "",
                "expected_return": str(ret) if ret is not None else None,
            }
        )
    return lineups, injuries


def _lineup_block_for_side(
    obj: dict[str, Any], lineup_root: dict[str, Any], *, is_home: bool
) -> dict[str, Any]:
    nested = _as_dict(
        lineup_root.get("home" if is_home else "away")
        or obj.get("homeLineup" if is_home else "awayLineup")
    )
    if nested:
        return nested
    prefix = "home" if is_home else "guest"
    starters = lineup_root.get(f"{prefix}PlayerList")
    subs = lineup_root.get(f"{prefix}BakPlayerList")
    injuries = lineup_root.get(f"{prefix}Injury")
    if starters or subs or injuries:
        return {
            "starters": starters,
            "substitutes": subs,
            "injuries": injuries,
            "formation": lineup_root.get(f"{prefix}Formation"),
        }
    return {}


def _extract_player_tech_ratings(obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse real Source T ``playerTech.{home,guest}TeamDatas.playerTechInfo``."""
    pt = _as_dict(obj.get("playerTech"))
    out: list[dict[str, Any]] = []
    for side, team_key in (("home", "homeTeamDatas"), ("away", "guestTeamDatas")):
        players = _as_list(_as_dict(pt.get(team_key)).get("playerTechInfo"))
        for raw in players:
            item = _as_dict(raw)
            if not item:
                continue
            info_map: dict[str, object] = {}
            for entry in _as_list(item.get("techInfos")):
                e_d = _as_dict(entry)
                kind = e_d.get("infoKind")
                if kind:
                    info_map[str(kind)] = e_d.get("infoValue")
            pid = _first_present(item, "playerId", "player_id", "Id", "id")
            name = _first_present(item, "playerName", "name")
            out.append(
                {
                    "side": side,
                    "player_id": str(pid) if pid is not None else None,
                    "player_name": str(name) if name is not None else None,
                    "rating": silver.to_float(info_map.get("Ranking")),
                    "minutes": _to_int(info_map.get("PlayingTime")),
                    "metrics_json": json.dumps(
                        item, ensure_ascii=False, sort_keys=True
                    ),
                }
            )
    return out


def _extract_player_ratings(obj: dict[str, Any]) -> list[dict[str, Any]]:
    raw_list: list[Any] = []
    for key in ("playerStats", "playerRatings", "playerStatList"):
        val = obj.get(key)
        if isinstance(val, list) and val:
            raw_list = val
            break
        if isinstance(val, dict):
            combined = _as_list(val.get("home")) + _as_list(val.get("away"))
            if combined:
                raw_list = combined
                break
    if not raw_list:
        return _extract_player_tech_ratings(obj)
    out: list[dict[str, Any]] = []
    for raw in raw_list:
        item = _as_dict(raw)
        if not item:
            continue
        pid = _first_present(item, "playerId", "player_id", "Id", "id")
        name = _first_present(item, "playerName", "name")
        out.append(
            {
                "side": _normalize_side(_first_present(item, "side", "isHome")),
                "player_id": str(pid) if pid is not None else None,
                "player_name": str(name) if name is not None else None,
                "rating": silver.to_float(_first_present(item, "rating", "score")),
                "minutes": _to_int(_first_present(item, "minutes", "playTime")),
                "metrics_json": json.dumps(item, ensure_ascii=False, sort_keys=True),
            }
        )
    return out


@dataclass(frozen=True)
class _PeriodContext:
    """分拆时段技统行构造上下文。"""

    sid: str
    period: str
    home_pen: int | None = None
    away_pen: int | None = None
    home_red: int | None = None
    away_red: int | None = None
    half_sum_mismatch: bool = False
    extra_json: str = "{}"
    fetched_at: str = ""
    timestamp_provenance: str = "raw_artifacts"


def _compute_npxg(xg: float | None, penalties: int | None) -> tuple[float | None, bool]:
    if xg is None or penalties is None:
        return None, False
    raw = round(xg - penalties * PENALTY_XG, 4)
    if raw < 0.0:
        return 0.0, True
    return raw, False


def _period_row(
    ctx: _PeriodContext,
    metrics: dict[str, tuple[float | None, float | None]],
) -> dict[str, Any]:
    h_xg, a_xg = metrics.get("xg", (None, None))
    h_xgot, a_xgot = metrics.get("xgot", (None, None))
    h_open, a_open = metrics.get("xg_open_play", (None, None))
    h_native, a_native = metrics.get("npxg_native", (None, None))
    if h_native is not None:
        h_npxg, h_clamp = h_native, False
    else:
        h_npxg, h_clamp = _compute_npxg(h_xg, ctx.home_pen)
    if a_native is not None:
        a_npxg, a_clamp = a_native, False
    else:
        a_npxg, a_clamp = _compute_npxg(a_xg, ctx.away_pen)

    def _pair(name: str) -> tuple[float | None, float | None]:
        return metrics.get(name, (None, None))

    h_sh, a_sh = _pair("shots")
    h_sot, a_sot = _pair("shots_on_target")
    h_bc, a_bc = _pair("big_chances")
    h_bx, a_bx = _pair("box_shots")
    h_po, a_po = _pair("possession")
    h_co, a_co = _pair("corners")
    h_da, a_da = _pair("dangerous_attacks")
    return {
        "sid": ctx.sid,
        "period": ctx.period,
        "has_xg": any(x is not None for x in (h_xg, a_xg, h_native, a_native)),
        "home_xg_open_play": h_open,
        "away_xg_open_play": a_open,
        "home_npxg_source": "native"
        if h_native is not None
        else ("estimated" if h_npxg is not None else None),
        "away_npxg_source": "native"
        if a_native is not None
        else ("estimated" if a_npxg is not None else None),
        "events_complete": ctx.home_red is not None,
        "home_xg": h_xg,
        "away_xg": a_xg,
        "home_xgot": h_xgot,
        "away_xgot": a_xgot,
        "home_npxg": h_npxg,
        "away_npxg": a_npxg,
        "npxg_clamped": h_clamp or a_clamp,
        "home_penalties": ctx.home_pen,
        "away_penalties": ctx.away_pen,
        "home_red_minutes": ctx.home_red,
        "away_red_minutes": ctx.away_red,
        "home_shots": h_sh,
        "away_shots": a_sh,
        "home_shots_on_target": h_sot,
        "away_shots_on_target": a_sot,
        "home_big_chances": h_bc,
        "away_big_chances": a_bc,
        "home_box_shots": h_bx,
        "away_box_shots": a_bx,
        "home_possession": h_po,
        "away_possession": a_po,
        "home_corners": h_co,
        "away_corners": a_co,
        "home_dangerous_attacks": h_da,
        "away_dangerous_attacks": a_da,
        "half_sum_mismatch": ctx.half_sum_mismatch,
        "extra_json": ctx.extra_json,
        "fetched_at": ctx.fetched_at,
        "timestamp_provenance": ctx.timestamp_provenance,
    }


def _check_half_sum_mismatch(
    full_m: dict[str, tuple[float | None, float | None]],
    h1_m: dict[str, tuple[float | None, float | None]],
    h2_m: dict[str, tuple[float | None, float | None]],
) -> bool:
    """上下半场 xG / xGOT 之和与全场偏差 > 0.05 时返回 True（保留原值不篡改）。"""
    for metric in ("xg", "xgot"):
        f_h, f_a = full_m.get(metric, (None, None))
        h1_h, h1_a = h1_m.get(metric, (None, None))
        h2_h, h2_a = h2_m.get(metric, (None, None))
        home_bad = (
            f_h is not None
            and h1_h is not None
            and h2_h is not None
            and abs((h1_h + h2_h) - f_h) > HALF_SUM_TOLERANCE + 1e-12
        )
        away_bad = (
            f_a is not None
            and h1_a is not None
            and h2_a is not None
            and abs((h1_a + h2_a) - f_a) > HALF_SUM_TOLERANCE + 1e-12
        )
        if home_bad or away_bad:
            return True
    return False


def parse_stats_deep(
    body: bytes,
    *,
    sid: str,
    fetched_at: str = "",
    timestamp_provenance: str = "raw_artifacts",
) -> dict[str, Any]:
    """解析源T 统计页 15 键完整 JSON（零网络；缺 ``xG`` 老场照常保留）。"""
    text = body.decode("utf-8-sig", errors="replace")
    if srct.is_content_404(text):
        raise srct.SrctContentError("stats_deep: 伪 200（404 内容）")
    block = re.search(rf"{_STATS_JSON_MARKER}\s*=\s*(\{{.*)", text, re.S)
    if block is None:
        raise srct.SrctContentError("stats_deep: 缺 jsonData 块")
    try:
        decoded, _ = json.JSONDecoder().raw_decode(block.group(1))
    except ValueError as exc:
        raise srct.SrctContentError(f"stats_deep: 非法 JSON ({exc})") from exc

    obj = _as_dict(decoded)
    tech = _as_dict(obj.get("techStat"))
    full_m = _extract_stat_dict(_as_list(tech.get("itemList") or tech.get("fullTime")))
    h1_m = _extract_stat_dict(
        _as_list(
            tech.get("firstHalfList") or tech.get("firstHalf") or obj.get("firstHalf")
        )
    )
    h2_m = _extract_stat_dict(
        _as_list(
            tech.get("secondHalfList")
            or tech.get("secondHalf")
            or obj.get("secondHalf")
        )
    )
    mismatch = _check_half_sum_mismatch(full_m, h1_m, h2_m)

    events, complete = _extract_events(obj)
    for ev in events:
        ev["sid"] = sid
        ev["fetched_at"] = fetched_at
    home_pen, away_pen, home_red, away_red = _derive_penalties_and_red_minutes(events)
    h1_home_pen = sum(
        1
        for ev in events
        if ev["kind"] in ("penalty_goal", "penalty_missed")
        and ev["side"] == "home"
        and int(ev["minute"]) <= 45  # noqa: PLR2004
    )
    h1_away_pen = sum(
        1
        for ev in events
        if ev["kind"] in ("penalty_goal", "penalty_missed")
        and ev["side"] == "away"
        and int(ev["minute"]) <= 45  # noqa: PLR2004
    )
    h2_home_pen = max(0, home_pen - h1_home_pen)
    h2_away_pen = max(0, away_pen - h1_away_pen)

    pt_root = _as_dict(obj.get("playerTech"))
    lineup_root = _as_dict(obj.get("lineup"))
    home_l, home_i = _extract_side_lineups(
        "home",
        _lineup_block_for_side(obj, lineup_root, is_home=True),
        fallback_team_id=_as_dict(pt_root.get("homeTeamDatas")).get("teamId"),
    )
    away_l, away_i = _extract_side_lineups(
        "away",
        _lineup_block_for_side(obj, lineup_root, is_home=False),
        fallback_team_id=_as_dict(pt_root.get("guestTeamDatas")).get("teamId"),
    )
    lineups = [{**r, "sid": sid, "fetched_at": fetched_at} for r in home_l + away_l]
    injuries = [{**r, "sid": sid, "fetched_at": fetched_at} for r in home_i + away_i]
    ratings = [
        {**r, "sid": sid, "fetched_at": fetched_at}
        for r in _extract_player_ratings(obj)
    ]
    extra = {
        "half_odds": _first_present(obj, "halfOdds", "htOdds"),
        "corners": _first_present(obj, "cornerList", "corners"),
        "top_level_keys": sorted(obj.keys()),
    }
    extra_json = json.dumps(extra, ensure_ascii=False, sort_keys=True)
    half_stats = [
        _period_row(
            _PeriodContext(
                sid=sid,
                period="full",
                home_pen=home_pen if complete else None,
                away_pen=away_pen if complete else None,
                home_red=home_red if complete else None,
                away_red=away_red if complete else None,
                half_sum_mismatch=mismatch,
                extra_json=extra_json,
                fetched_at=fetched_at,
                timestamp_provenance=timestamp_provenance,
            ),
            full_m,
        )
    ]
    if h1_m:
        half_stats.append(
            _period_row(
                _PeriodContext(
                    sid=sid,
                    period="first_half",
                    home_pen=h1_home_pen if complete else None,
                    home_red=max(0, home_red - FULL_MATCH_MINUTES // 2)
                    if complete
                    else None,
                    away_pen=h1_away_pen if complete else None,
                    away_red=max(0, away_red - FULL_MATCH_MINUTES // 2)
                    if complete
                    else None,
                    half_sum_mismatch=mismatch,
                    fetched_at=fetched_at,
                    timestamp_provenance=timestamp_provenance,
                ),
                h1_m,
            )
        )
    if h2_m:
        half_stats.append(
            _period_row(
                _PeriodContext(
                    sid=sid,
                    period="second_half",
                    home_pen=h2_home_pen if complete else None,
                    home_red=min(FULL_MATCH_MINUTES // 2, home_red)
                    if complete
                    else None,
                    away_pen=h2_away_pen if complete else None,
                    away_red=min(FULL_MATCH_MINUTES // 2, away_red)
                    if complete
                    else None,
                    half_sum_mismatch=mismatch,
                    fetched_at=fetched_at,
                    timestamp_provenance=timestamp_provenance,
                ),
                h2_m,
            )
        )

    starter_value_home = round(
        sum(
            float(r["expected_value"])
            for r in lineups
            if r["side"] == "home"
            and r["is_starter"]
            and r["expected_value"] is not None
        ),
        2,
    )
    starter_value_away = round(
        sum(
            float(r["expected_value"])
            for r in lineups
            if r["side"] == "away"
            and r["is_starter"]
            and r["expected_value"] is not None
        ),
        2,
    )
    return {
        "half_stats": half_stats,
        "official": (
            lineup_root.get("confirmed") is True
            or lineup_root.get("isPredicted") is False
        )
        and lineup_root.get("confirmed", True) is True
        and lineup_root.get("isPredicted", False) is False,
        "events": events,
        "lineups": lineups,
        "injuries": injuries,
        "player_ratings": ratings,
        "starter_value_home": starter_value_home,
        "starter_value_away": starter_value_away,
        "half_sum_mismatch": mismatch,
        "extra": extra,
    }


def starter_value_retention(
    current_value: float, baseline_value: float | None
) -> float | None:
    """计算本场首发总身价相对赛季常态主力均值的保留率。"""
    if baseline_value is None or baseline_value <= 0.0:
        return None
    return round(current_value / baseline_value, 4)


@dataclass(frozen=True)
class DayHalftimeCards:
    """日页单行半场比分与红黄牌计数（老页缺省为 None）。"""

    sid: str
    ht_home_goals: int | None
    ht_away_goals: int | None
    home_red_cards: int
    away_red_cards: int
    home_yellow_cards: int
    away_yellow_cards: int


def _count_card_gifs(cell_html: str) -> tuple[int, int]:
    """从真实源T 主/客队单元格统计红/黄牌 GIF 徽标计数。"""
    reds = yellows = 0
    for card_type, count_txt in _CARD_GIF_RE.findall(cell_html):
        cnt = int(count_txt) if count_txt else 1
        if card_type.lower() == "redcard":
            reds += cnt
        else:
            yellows += cnt
    return reds, yellows


def parse_day_halftime_cards(html: str) -> dict[str, DayHalftimeCards]:
    """
    从真实源T Over 日页按 ``<td>`` 列位解析半场比分（列 6）与红黄牌（列 3/5）。

    复用 ``srct._SID_RE`` 与 ``srct._TD_RE``（大小写不敏感 ``<tr`` 分行）。
    """
    out: dict[str, DayHalftimeCards] = {}
    for chunk in re.split(r"<tr\b", html, flags=re.I):
        found = srct._SID_RE.search(chunk)
        if found is None:
            continue
        cells = srct._TD_RE.findall(chunk)
        if len(cells) <= HT_SCORE_CELL_IDX:
            continue
        sid = found.group(1)
        ht_text = re.sub(r"<[^>]+>", "", cells[HT_SCORE_CELL_IDX][1]).strip()
        ht_match = _HT_TEXT_RE.search(ht_text)
        ht_h = int(ht_match.group(1)) if ht_match else None
        ht_a = int(ht_match.group(2)) if ht_match else None
        hr, hy = _count_card_gifs(cells[HOME_CELL_IDX][1])
        ar, ay = _count_card_gifs(cells[AWAY_CELL_IDX][1])
        out[sid] = DayHalftimeCards(
            sid=sid,
            ht_home_goals=ht_h,
            ht_away_goals=ht_a,
            home_red_cards=hr,
            away_red_cards=ar,
            home_yellow_cards=hy,
            away_yellow_cards=ay,
        )
    return out


def _unquoted_js_int(text: str, name: str) -> int | None:
    m = re.search(rf"var\s+{name}\s*=\s*(-?\d+)\s*;", text)
    return int(m.group(1)) if m else None


def parse_odds_page_deep(body: bytes) -> dict[str, object]:
    """复用 ``srct.parse_odds_page`` 与 ``srct._js_var`` 提取沉睡字段与 ``cid1129``。"""
    text = srct.decode_odds_js(body)
    base = srct.parse_odds_page(body)
    meta = _as_dict(base.get("meta"))
    game_rows = cast(list[str], base.get("game") or [])
    cid1129 = [row for row in game_rows if row.startswith(f"{JC_REFERENCE_CID}|")]
    schedule_id = meta.get("schedule_id") or _unquoted_js_int(text, "ScheduleID")
    return {
        "home_team_id": _unquoted_js_int(text, "hometeamID")
        or _unquoted_js_int(text, "hometeam_id"),
        "away_team_id": _unquoted_js_int(text, "guestteamID")
        or _unquoted_js_int(text, "guestteam_id"),
        "league_id": _unquoted_js_int(text, "sclassID")
        or _unquoted_js_int(text, "sclassid"),
        "schedule_id": str(schedule_id) if schedule_id is not None else None,
        "home_cn": meta.get("home"),
        "away_cn": meta.get("away"),
        "league_cn": meta.get("league"),
        "home_en": srct._js_var(text, "hometeam"),
        "away_en": srct._js_var(text, "guestteam"),
        "league_en": srct._js_var(text, "matchname"),
        "cid1129_quotes": cid1129,
    }


def parse_analysis_page_deep(
    body: bytes,
    *,
    kickoff_utc: str | None = None,
    captured_at: str | None = None,
) -> dict[str, object]:
    """
    提取分析页积分榜（``homeScoreStr``/``guestScoreStr``）、裁判与未来赛程。

    强制 tz-aware 时间比较：任一缺失、格式非法或为 naive 时间戳均置
    ``is_prematch_safe=False``（绝不抛 ``TypeError``）。
    """
    base = srct.parse_analysis_dispatch(body)
    text = body.decode("utf-8-sig", errors="replace")
    is_prematch_safe = False
    if kickoff_utc and captured_at:
        try:
            dt_cap = datetime.fromisoformat(captured_at)
            dt_ko = datetime.fromisoformat(kickoff_utc)
            if dt_cap.tzinfo is not None and dt_ko.tzinfo is not None:
                is_prematch_safe = dt_cap < dt_ko
        except (ValueError, TypeError):
            is_prematch_safe = False
    referee_match = srct._DETAIL_REFEREE_RE.search(text)
    arrays = _as_dict(base.get("arrays"))
    future = _as_dict(base.get("future_fixtures"))
    home_standings = _as_list(_first_present(arrays, "homeScoreStr", "home_score"))
    away_standings = _as_list(_first_present(arrays, "guestScoreStr", "guest_score"))
    return {
        "meta": base.get("meta"),
        "referee": referee_match.group(1).strip() if referee_match else None,
        "home_standings": home_standings,
        "away_standings": away_standings,
        "standings_rows": len(home_standings) + len(away_standings),
        "home_future_count": len(_as_list(future.get("home"))),
        "away_future_count": len(_as_list(future.get("away"))),
        "is_prematch_safe": is_prematch_safe,
    }


@dataclass
class CoverageReconciliationReport:
    """统计页 15 键深解析 vs 旧 HTML 详情页按 SID 交集覆盖对账报告。"""

    total_sids: int
    detail_lineup_sids: int
    stats_lineup_sids: int
    detail_event_sids: int
    stats_event_sids: int
    missing_lineup_sids: list[str]
    missing_event_sids: list[str]
    lineup_coverage_ok: bool
    event_coverage_ok: bool
    safe_to_retire_detail: bool


def reconcile_stats_vs_detail_coverage(
    stats_by_sid: dict[str, dict[str, Any]],
    detail_by_sid: dict[str, dict[str, Any]],
) -> CoverageReconciliationReport:
    """
    Fail-Closed 按 SID 交集验证统计页主客首发阵容与事件覆盖不低于旧详情页。

    空输入直接判定 ``safe_to_retire_detail=False``，防空集假绿。
    """
    detail_lineup_set: set[str] = set()
    stats_lineup_set: set[str] = set()
    for sid, row in detail_by_sid.items():
        lu = _as_dict(row.get("lineup"))
        need_home = bool(lu.get("home_starters"))
        need_away = bool(lu.get("away_starters"))
        if not (need_home or need_away):
            continue
        detail_lineup_set.add(sid)
        s_lineups = _as_list(_as_dict(stats_by_sid.get(sid)).get("lineups"))
        has_home = any(
            r.get("is_starter") and r.get("side") == "home" for r in s_lineups
        )
        has_away = any(
            r.get("is_starter") and r.get("side") == "away" for r in s_lineups
        )
        # Legacy fixtures may omit `side` when only home starters exist.
        if (
            not has_home
            and not need_away
            and any(r.get("is_starter") and r.get("side") is None for r in s_lineups)
        ):
            has_home = True
        if (not need_home or has_home) and (not need_away or has_away):
            stats_lineup_set.add(sid)
    detail_event_set = {
        sid for sid, row in detail_by_sid.items() if _as_list(row.get("events"))
    }
    stats_event_set = {
        sid for sid, row in stats_by_sid.items() if _as_list(row.get("events"))
    }
    missing_lineups = sorted(detail_lineup_set - stats_lineup_set)
    missing_events = sorted(detail_event_set - stats_event_set)
    non_empty = bool(detail_lineup_set or detail_event_set)
    lineup_ok = non_empty and not missing_lineups
    event_ok = non_empty and not missing_events
    return CoverageReconciliationReport(
        total_sids=len(set(stats_by_sid) | set(detail_by_sid)),
        detail_lineup_sids=len(detail_lineup_set),
        stats_lineup_sids=len(
            {
                sid
                for sid, row in stats_by_sid.items()
                if any(r.get("is_starter") for r in _as_list(row.get("lineups")))
            }
        ),
        detail_event_sids=len(detail_event_set),
        stats_event_sids=len(stats_event_set),
        missing_lineup_sids=missing_lineups,
        missing_event_sids=missing_events,
        lineup_coverage_ok=lineup_ok,
        event_coverage_ok=event_ok,
        safe_to_retire_detail=lineup_ok and event_ok,
    )


@dataclass
class SilverDeepReport:
    """一次零网络源T 深度 Silver 重物化报告（统计页 + 日页 + 欧赔实体 + 分析页）。"""

    sids_scanned: int = 0
    half_stats_rows: int = 0
    events_rows: int = 0
    lineups_rows: int = 0
    injuries_rows: int = 0
    ratings_rows: int = 0
    day_halftime_rows: int = 0
    odds_entities_rows: int = 0
    analysis_deep_rows: int = 0
    mismatch_sids: int = 0
    raw_mtime_fallbacks: int = 0
    parse_failed_sids: list[str] = field(default_factory=list)
    built_at: str = ""


def _resolve_raw_timestamp(
    fetched_map: Mapping[str, str], key: str, raw_file: Path
) -> tuple[str, str]:
    """严格继承原件 ``raw_artifacts.fetched_at``（缺则用 ``raw_mtime``）。"""
    recorded = fetched_map.get(key)
    if recorded:
        return recorded, "raw_artifacts"
    mtime = raw_file.stat().st_mtime
    ts = datetime.fromtimestamp(mtime, tz=UTC).isoformat(timespec="seconds")
    return ts, "raw_mtime"


def _write_deep_meta(
    root: Path,
    *,
    rows: int,
    built_at: str,
    last_raw_rowid: int,
    raw_mtime_fallbacks: int,
) -> None:
    silver.write_dataset_meta(
        root,
        {
            "silver_version": SILVER_DEEP_VERSION,
            "rows": rows,
            "built_at": built_at,
            "last_raw_rowid": last_raw_rowid,
            "raw_mtime_fallbacks": raw_mtime_fallbacks,
        },
    )


def _read_raw_or_quarantine(
    store: CorpusStore,
    dataset: str,
    key: str,
    *,
    ext: str,
    report: SilverDeepReport,
) -> bytes | None:
    try:
        return store.read_raw(srct.SRCT_PROVIDER, dataset, key, ext=ext)
    except (OSError, EOFError, zlib.error) as exc:
        store.quarantine_raw(
            srct.SRCT_PROVIDER,
            dataset,
            key,
            ext=ext,
            reason=f"srct_deep: {type(exc).__name__}: {exc}",
        )
        report.parse_failed_sids.append(
            key if dataset == srct.STATS_DATASET else f"{dataset}:{key}"
        )
        return None


def _stream_stats_deep(
    store: CorpusStore, report: SilverDeepReport, last_raw_rowid: int
) -> None:
    raw_dir = store.raw_dir(srct.SRCT_PROVIDER, srct.STATS_DATASET)
    fetched_map = store.raw_fetched_at_map(srct.SRCT_PROVIDER, srct.STATS_DATASET)
    writers: tuple[tuple[str, silver.StreamingDatasetFile], ...] = (
        (
            HALF_STATS_DATASET,
            silver.StreamingDatasetFile(
                store.silver_path(srct.SRCT_PROVIDER, HALF_STATS_DATASET),
                _HALF_STATS_SCHEMA,
                first_materialized_at=report.built_at,
                stamp_key_columns=("sid", "period"),
            ),
        ),
        (
            EVENTS_DATASET,
            silver.StreamingDatasetFile(
                store.silver_path(srct.SRCT_PROVIDER, EVENTS_DATASET),
                _EVENTS_SCHEMA,
                first_materialized_at=report.built_at,
                stamp_key_columns=("sid", "event_idx"),
            ),
        ),
        (
            LINEUPS_DEEP_DATASET,
            silver.StreamingDatasetFile(
                store.silver_path(srct.SRCT_PROVIDER, LINEUPS_DEEP_DATASET),
                _LINEUPS_SCHEMA,
                first_materialized_at=report.built_at,
                stamp_key_columns=(
                    "sid",
                    "side",
                    "is_starter",
                    "player_id",
                    "player_name",
                ),
            ),
        ),
        (
            INJURIES_DEEP_DATASET,
            silver.StreamingDatasetFile(
                store.silver_path(srct.SRCT_PROVIDER, INJURIES_DEEP_DATASET),
                _INJURIES_SCHEMA,
                first_materialized_at=report.built_at,
                stamp_key_columns=("sid", "side", "player_id", "player_name"),
            ),
        ),
        (
            PLAYER_RATINGS_DATASET,
            silver.StreamingDatasetFile(
                store.silver_path(srct.SRCT_PROVIDER, PLAYER_RATINGS_DATASET),
                _RATINGS_SCHEMA,
                first_materialized_at=report.built_at,
                stamp_key_columns=("sid", "side", "player_id", "player_name"),
            ),
        ),
    )
    half_w, event_w, lineup_w, injury_w, rating_w = (w for _, w in writers)
    try:
        if raw_dir.is_dir():
            for path in sorted(raw_dir.glob("*.html.gz")):
                sid = path.name.removesuffix(".html.gz")
                report.sids_scanned += 1
                fetched_at, provenance = _resolve_raw_timestamp(fetched_map, sid, path)
                if provenance == "raw_mtime":
                    report.raw_mtime_fallbacks += 1
                body = _read_raw_or_quarantine(
                    store, srct.STATS_DATASET, sid, ext=".html", report=report
                )
                if body is None:
                    continue
                try:
                    parsed = parse_stats_deep(
                        body,
                        sid=sid,
                        fetched_at=fetched_at,
                        timestamp_provenance=provenance,
                    )
                except (ValueError, srct.SrctContentError):
                    report.parse_failed_sids.append(sid)
                    continue
                half_w.extend(parsed["half_stats"])
                event_w.extend(parsed["events"])
                lineup_w.extend(parsed["lineups"])
                injury_w.extend(parsed["injuries"])
                rating_w.extend(parsed["player_ratings"])
                if parsed["half_sum_mismatch"]:
                    report.mismatch_sids += 1
        counts: dict[str, int] = {}
        for dataset_name, writer in writers:
            count = writer.close()
            counts[dataset_name] = count
            _write_deep_meta(
                store.silver_path(srct.SRCT_PROVIDER, dataset_name),
                rows=count,
                built_at=report.built_at,
                last_raw_rowid=last_raw_rowid,
                raw_mtime_fallbacks=report.raw_mtime_fallbacks,
            )
    except BaseException:
        for _, writer in writers:
            writer.abort()
        raise
    report.half_stats_rows = counts[HALF_STATS_DATASET]
    report.events_rows = counts[EVENTS_DATASET]
    report.lineups_rows = counts[LINEUPS_DEEP_DATASET]
    report.injuries_rows = counts[INJURIES_DEEP_DATASET]
    report.ratings_rows = counts[PLAYER_RATINGS_DATASET]


def _stream_day_halftime(
    store: CorpusStore, report: SilverDeepReport, last_raw_rowid: int
) -> None:
    root = store.silver_path(srct.SRCT_PROVIDER, DAY_HALFTIME_DATASET)
    writer = silver.StreamingDatasetFile(
        root,
        _DAY_HALFTIME_SCHEMA,
        first_materialized_at=report.built_at,
        stamp_key_columns=("sid", "day_key"),
    )
    raw_dir = store.raw_dir(srct.SRCT_PROVIDER, srct.DAY_DATASET)
    fetched_map = store.raw_fetched_at_map(srct.SRCT_PROVIDER, srct.DAY_DATASET)
    try:
        if raw_dir.is_dir():
            for path in sorted(raw_dir.glob("*.htm.gz")):
                day_key = path.name.removesuffix(".htm.gz")
                fetched_at, provenance = _resolve_raw_timestamp(
                    fetched_map, day_key, path
                )
                if provenance == "raw_mtime":
                    report.raw_mtime_fallbacks += 1
                body = _read_raw_or_quarantine(
                    store, srct.DAY_DATASET, day_key, ext=".htm", report=report
                )
                if body is None:
                    continue
                html = srct.decode_day_page(body)
                for card in parse_day_halftime_cards(html).values():
                    writer.append(
                        {
                            "sid": card.sid,
                            "day_key": day_key,
                            "ht_home_goals": card.ht_home_goals,
                            "ht_away_goals": card.ht_away_goals,
                            "home_red_cards": card.home_red_cards,
                            "away_red_cards": card.away_red_cards,
                            "home_yellow_cards": card.home_yellow_cards,
                            "away_yellow_cards": card.away_yellow_cards,
                            "fetched_at": fetched_at,
                            "timestamp_provenance": provenance,
                        }
                    )
        count = writer.close()
    except BaseException:
        writer.abort()
        raise
    _write_deep_meta(
        root,
        rows=count,
        built_at=report.built_at,
        last_raw_rowid=last_raw_rowid,
        raw_mtime_fallbacks=report.raw_mtime_fallbacks,
    )
    report.day_halftime_rows = count


def _select_best_odds_entity_files(
    raw_dir: Path, fetched_map: Mapping[str, str]
) -> dict[str, tuple[str, Path, str, str]]:
    """按 ``base_sid`` 去重 ``@open``/``@close`` 拍键：裸键优先，否则最新时间戳。"""
    best: dict[str, tuple[tuple[bool, str, str], tuple[str, Path, str, str]]] = {}
    if not raw_dir.is_dir():
        return {}
    for path in sorted(raw_dir.glob("*.js.gz")):
        raw_key = path.name.removesuffix(".js.gz")
        base_sid = raw_key.split("@", 1)[0]
        fetched_at, provenance = _resolve_raw_timestamp(fetched_map, raw_key, path)
        rank = (raw_key == base_sid, fetched_at, raw_key)
        prev = best.get(base_sid)
        if prev is None or rank > prev[0]:
            best[base_sid] = (rank, (raw_key, path, fetched_at, provenance))
    return {sid: info for sid, (_, info) in sorted(best.items())}


def _stream_odds_entities(
    store: CorpusStore, report: SilverDeepReport, last_raw_rowid: int
) -> None:
    root = store.silver_path(srct.SRCT_PROVIDER, ODDS_ENTITIES_DATASET)
    writer = silver.StreamingDatasetFile(
        root,
        _ODDS_ENTITIES_SCHEMA,
        first_materialized_at=report.built_at,
        stamp_key_columns=("sid",),
    )
    raw_dir = store.raw_dir(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
    fetched_map = store.raw_fetched_at_map(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
    selected = _select_best_odds_entity_files(raw_dir, fetched_map)
    try:
        for base_sid, (raw_key, _path, fetched_at, provenance) in selected.items():
            if provenance == "raw_mtime":
                report.raw_mtime_fallbacks += 1
            body = _read_raw_or_quarantine(
                store, srct.ODDS_DATASET, raw_key, ext=".js", report=report
            )
            if body is None:
                continue
            try:
                parsed = parse_odds_page_deep(body)
            except (ValueError, srct.SrctContentError):
                report.parse_failed_sids.append(f"{srct.ODDS_DATASET}:{raw_key}")
                continue
            writer.append(
                {
                    "sid": base_sid,
                    "schedule_id": parsed["schedule_id"],
                    "home_team_id": parsed["home_team_id"],
                    "away_team_id": parsed["away_team_id"],
                    "league_id": parsed["league_id"],
                    "home_cn": parsed["home_cn"],
                    "away_cn": parsed["away_cn"],
                    "league_cn": parsed["league_cn"],
                    "home_en": parsed["home_en"],
                    "away_en": parsed["away_en"],
                    "league_en": parsed["league_en"],
                    "cid1129_json": json.dumps(
                        parsed["cid1129_quotes"], ensure_ascii=False
                    ),
                    "fetched_at": fetched_at,
                    "timestamp_provenance": provenance,
                }
            )
        count = writer.close()
    except BaseException:
        writer.abort()
        raise
    _write_deep_meta(
        root,
        rows=count,
        built_at=report.built_at,
        last_raw_rowid=last_raw_rowid,
        raw_mtime_fallbacks=report.raw_mtime_fallbacks,
    )
    report.odds_entities_rows = count


def _stream_analysis_deep(
    store: CorpusStore, report: SilverDeepReport, last_raw_rowid: int
) -> None:
    root = store.silver_path(srct.SRCT_PROVIDER, ANALYSIS_DEEP_DATASET)
    writer = silver.StreamingDatasetFile(
        root,
        _ANALYSIS_DEEP_SCHEMA,
        first_materialized_at=report.built_at,
        stamp_key_columns=("sid",),
    )
    raw_dir = store.raw_dir(srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET)
    fetched_map = store.raw_fetched_at_map(srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET)
    try:
        if raw_dir.is_dir():
            for path in sorted(raw_dir.glob("*.html.gz")):
                sid = path.name.removesuffix(".html.gz")
                fetched_at, provenance = _resolve_raw_timestamp(fetched_map, sid, path)
                if provenance == "raw_mtime":
                    report.raw_mtime_fallbacks += 1
                body = _read_raw_or_quarantine(
                    store, srct.ANALYSIS_DATASET, sid, ext=".html", report=report
                )
                if body is None:
                    continue
                try:
                    parsed = parse_analysis_page_deep(body, captured_at=fetched_at)
                except (ValueError, srct.SrctContentError):
                    report.parse_failed_sids.append(f"{srct.ANALYSIS_DATASET}:{sid}")
                    continue
                writer.append(
                    {
                        "sid": sid,
                        "referee": parsed["referee"],
                        "standings_rows": parsed["standings_rows"],
                        "home_standings_json": json.dumps(
                            parsed["home_standings"], ensure_ascii=False
                        ),
                        "away_standings_json": json.dumps(
                            parsed["away_standings"], ensure_ascii=False
                        ),
                        "home_future_count": parsed["home_future_count"],
                        "away_future_count": parsed["away_future_count"],
                        "fetched_at": fetched_at,
                        "timestamp_provenance": provenance,
                    }
                )
        count = writer.close()
    except BaseException:
        writer.abort()
        raise
    _write_deep_meta(
        root,
        rows=count,
        built_at=report.built_at,
        last_raw_rowid=last_raw_rowid,
        raw_mtime_fallbacks=report.raw_mtime_fallbacks,
    )
    report.analysis_deep_rows = count


def build_srct_deep_silver(store: CorpusStore) -> SilverDeepReport:
    """
    零网络流式扫描本地 ``srct`` raw `.gz` 原件，产出 8 组深度 Silver Parquet。

    按源数据集逐批流式写出（恒定内存），批量加载 ``fetched_at`` 并去重
    ``@open``/``@close`` 拍键；损坏解压件调用 ``quarantine_raw`` 留证。
    """
    report = SilverDeepReport(built_at=utc_now_iso())
    last_raw_rowid, _ = store.raw_artifacts_high_water(srct.SRCT_PROVIDER)
    _stream_stats_deep(store, report, last_raw_rowid)
    _stream_day_halftime(store, report, last_raw_rowid)
    _stream_odds_entities(store, report, last_raw_rowid)
    _stream_analysis_deep(store, report, last_raw_rowid)
    return report


ALL_DEEP_DATASETS: tuple[str, ...] = (
    HALF_STATS_DATASET,
    EVENTS_DATASET,
    LINEUPS_DEEP_DATASET,
    INJURIES_DEEP_DATASET,
    PLAYER_RATINGS_DATASET,
    DAY_HALFTIME_DATASET,
    ODDS_ENTITIES_DATASET,
    ANALYSIS_DEEP_DATASET,
)


def srct_deep_needs_rebuild(store: CorpusStore) -> bool:
    """Return True if any of the 8 deep Silver datasets is missing or stale."""
    current_rowid, _ = store.raw_artifacts_high_water(srct.SRCT_PROVIDER)
    for dataset_name in ALL_DEEP_DATASETS:
        root = store.silver_path(srct.SRCT_PROVIDER, dataset_name)
        parquet_path = root / "data.parquet"
        meta_path = root / "_meta.json"
        if not parquet_path.is_file() or not meta_path.is_file():
            return True
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if meta.get("silver_version") != SILVER_DEEP_VERSION:
            return True
        if meta.get("last_raw_rowid") != current_rowid:
            return True
    return False
