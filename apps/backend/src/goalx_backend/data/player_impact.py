"""
PIT-clean Source T player on-pitch impact materializer and M4 lineup delta query.

Strictly zero odds, market, or implied-probability inputs anywhere in this module.
Reads only completed matches from Source T deep Silver views (``fixture_universe``,
``srct_lineups_deep``, ``srct_match_events``, ``srct_player_ratings``,
``srct_half_stats``), computes opponent- and venue-adjusted excess residuals over a
forward-only odds-blind M2 dynamic team-strength filter with event-bounded stint
partitioning outside any SQLite write transaction, and batch-upserts into the
rebuildable ``catalog`` table ``srct_player_impact``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data import news
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.modelling import strength

SOURCE_VERSION: Final[str] = "srct_player_impact_v2"
_BEIJING: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_FULL_MINUTES: Final[int] = 90
_MAX_MINUTES: Final[int] = 120
_ROLLING_DAYS: Final[int] = 90
_PRIOR_MINUTES: Final[float] = 450.0
_MIN_PRIOR_MINUTES: Final[int] = 180
_BASE_UNCERTAINTY: Final[float] = 0.45
_NPXG_WEIGHT: Final[float] = 0.65
_GOALS_WEIGHT: Final[float] = 0.35
_RED_DISCOUNT: Final[float] = 0.5
_MIN_EFF_MINUTES: Final[float] = 15.0
_XI: Final[int] = 11
_MATCH_COMPLETION_BUFFER: Final[timedelta] = timedelta(minutes=120)
_DEFAULT_LEAGUE: Final[str] = "default"
_DEFAULT_SEASON: Final[str] = "rolling"
_DEFAULT_ENV: Final[strength.Environment] = strength.Environment(tempo=1.35, drift=0.01)

type PositionTier = Literal["gk", "striker_core", "creative_mid", "rotation_def"]

_POSITION_PENALTIES: Final[dict[PositionTier, float]] = {
    "gk": 0.22,
    "striker_core": 0.18,
    "creative_mid": 0.13,
    "rotation_def": 0.10,
}
_GK_TOKENS: Final[frozenset[str]] = frozenset(
    {"GK", "G", "KEEPER", "GOALKEEPER", "门将"}
)
_FW_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "FW",
        "F",
        "ST",
        "CF",
        "LW",
        "RW",
        "SS",
        "ATT",
        "ATTACKER",
        "FORWARD",
        "STRIKER",
        "前锋",
        "中锋",
        "边锋",
        "影锋",
    }
)
_MF_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "MF",
        "M",
        "MID",
        "MIDFIELDER",
        "CM",
        "AM",
        "CAM",
        "CDM",
        "DM",
        "LM",
        "RM",
        "CMF",
        "WM",
        "中场",
        "前腰",
        "后腰",
        "边前卫",
    }
)


def _position_tier(raw: str) -> PositionTier:
    """Classify a raw lineup position string into one of four replacement tiers."""
    token = raw.strip().upper()
    if token in _GK_TOKENS:
        return "gk"
    if token in _FW_TOKENS:
        return "striker_core"
    if token in _MF_TOKENS:
        return "creative_mid"
    return "rotation_def"


@dataclass(frozen=True)
class MaterializeResult:
    """Summary of one ``srct_player_impact`` materialization run."""

    matches_processed: int
    rows_written: int
    materialized_at: str


@dataclass(frozen=True)
class LineupReplacementDelta:
    """Pre-cutoff M4 confirmed 11v11 starter delta vs trailing 90d regulars."""

    home_delta: float
    away_delta: float
    home_uncertainty: float
    away_uncertainty: float
    home_rookie_or_unknown: bool
    away_rookie_or_unknown: bool
    rookie_or_unknown_prior: bool
    unknown_player_ids: tuple[str, ...]
    home_missing_regular_ids: tuple[str, ...]
    away_missing_regular_ids: tuple[str, ...]
    home_baseline_count: int
    away_baseline_count: int

    def as_features(self) -> tuple[float, ...]:
        """Return bounded numeric feature tuple suitable for M4 residual evaluation."""
        return (
            self.home_delta,
            self.away_delta,
            self.home_uncertainty,
            self.away_uncertainty,
            float(self.home_rookie_or_unknown),
            float(self.away_rookie_or_unknown),
        )


@dataclass(frozen=True)
class _PlayerMatchLog:
    kickoff: datetime
    team: str
    minutes: int
    started: int
    net_npxg_per90: float
    net_goals_per90: float
    eff_weight: float


@dataclass(frozen=True)
class _PlayerPriorStat:
    shrunk_score: float
    uncertainty: float
    total_minutes: int
    eff_weight_sum: float
    obs_mean: float


@dataclass(frozen=True)
class _MatchMeta:
    sid: str
    kickoff_utc: datetime
    home: str
    away: str
    home_goals: int
    away_goals: int
    league: str = _DEFAULT_LEAGUE


@dataclass(frozen=True)
class _HalfStats:
    home_npxg: float | None
    away_npxg: float | None
    home_red_minutes: int
    away_red_minutes: int


@dataclass(frozen=True)
class _LineupEntry:
    side: str
    is_starter: bool
    position: str
    player_id: str


@dataclass(frozen=True)
class _EventWindow:
    sub_on: dict[str, int]
    sub_off: dict[str, int]
    red_off: dict[str, int]
    home_red_min: int
    away_red_min: int
    home_red_minutes: tuple[int, ...] = ()
    away_red_minutes: tuple[int, ...] = ()
    goal_events: tuple[tuple[int, str, str], ...] = ()
    stint_boundaries: tuple[int, ...] = ()


@dataclass(frozen=True)
class _PendingMatch:
    release_utc: datetime
    fixture: strength.Fixture | None
    target: strength.Rates
    player_logs: list[tuple[str, _PlayerMatchLog]]
    team_mins: dict[str, int]
    kickoff_utc: datetime


def _to_utc(ts: object) -> datetime:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=_BEIJING).astimezone(UTC)
        return ts.astimezone(UTC)
    parsed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_BEIJING).astimezone(UTC)
    return parsed.astimezone(UTC)


def _table_exists(duck_con: duckdb.DuckDBPyConnection, name: str) -> bool:
    row = duck_con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1",
        [name],
    ).fetchone()
    return row is not None


def _column_exists(duck_con: duckdb.DuckDBPyConnection, table: str, col: str) -> bool:
    row = duck_con.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = ? AND column_name = ? LIMIT 1",
        [table, col],
    ).fetchone()
    return row is not None


def _parse_sub_pair(
    on_pid: object, detail_json: object
) -> tuple[str | None, str | None]:
    """Extract ``(on_player_id, off_player_id)`` from a ``sub`` event row."""
    on_id = str(on_pid).strip() if on_pid is not None and str(on_pid).strip() else None
    off_id: str | None = None
    if isinstance(detail_json, str) and detail_json:
        try:
            detail = json.loads(detail_json)
        except ValueError:
            detail = None
        if isinstance(detail, dict):
            change = detail.get("changePlayer")
            if isinstance(change, dict):
                off_obj = change.get("offPlayer")
                if isinstance(off_obj, dict) and off_obj.get("id") is not None:
                    off_id = str(off_obj["id"]).strip() or None
                if on_id is None:
                    on_obj = change.get("onPlayer")
                    if isinstance(on_obj, dict) and on_obj.get("id") is not None:
                        on_id = str(on_obj["id"]).strip() or None
    return on_id, off_id


_MATCH_VIEW_QUERIES: dict[str, tuple[str, str]] = {
    "fixture_universe": (
        """
        SELECT sid, kickoff, home, away, home_goals, away_goals, league
        FROM fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
        """
        SELECT sid, kickoff, home, away, home_goals, away_goals, ?
        FROM fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
    ),
    "apac_fixture_universe": (
        """
        SELECT sid, kickoff, home, away, home_goals, away_goals, league
        FROM apac_fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
        """
        SELECT sid, kickoff, home, away, home_goals, away_goals, ?
        FROM apac_fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
    ),
}


def _load_match_rows_from_view(
    duck_con: duckdb.DuckDBPyConnection,
    view_name: str,
) -> list[_MatchMeta]:
    if not _table_exists(duck_con, view_name):
        return []
    queries = _MATCH_VIEW_QUERIES.get(view_name)
    if queries is None:
        raise ValueError(f"Unsupported match universe view: {view_name}")
    sql_with_league, sql_with_default = queries
    has_league = _column_exists(duck_con, view_name, "league")
    rows = (
        duck_con.execute(sql_with_league).fetchall()
        if has_league
        else duck_con.execute(sql_with_default, [_DEFAULT_LEAGUE]).fetchall()
    )
    return [
        _MatchMeta(
            sid=str(sid),
            kickoff_utc=_to_utc(kickoff),
            home=str(home),
            away=str(away),
            home_goals=int(hg),
            away_goals=int(ag),
            league=str(league or _DEFAULT_LEAGUE).strip() or _DEFAULT_LEAGUE,
        )
        for sid, kickoff, home, away, hg, ag, league in rows
    ]


def _load_matches(duck_con: duckdb.DuckDBPyConnection) -> list[_MatchMeta]:
    """Load completed matches from Euro ``fixture_universe`` and APAC universe."""
    by_sid: dict[str, _MatchMeta] = {}
    for view_name in ("fixture_universe", "apac_fixture_universe"):
        for match in _load_match_rows_from_view(duck_con, view_name):
            if match.sid not in by_sid:
                by_sid[match.sid] = match
    out = list(by_sid.values())
    out.sort(key=lambda m: (m.kickoff_utc, m.sid))
    return out


def _load_lineups(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, list[_LineupEntry]]:
    if not _table_exists(duck_con, "srct_lineups_deep"):
        return {}
    rows = duck_con.execute(
        """
        SELECT sid, side, is_starter, position, player_id
        FROM srct_lineups_deep
        WHERE player_id IS NOT NULL AND trim(player_id) <> ''
        """
    ).fetchall()
    by_sid: dict[str, list[_LineupEntry]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for sid, side, is_starter, pos, pid in rows:
        sid_s = str(sid)
        pid_s = str(pid).strip()
        side_s = str(side).strip().lower()
        if side_s not in ("home", "away") or not pid_s or pid_s == "0":
            continue
        if (sid_s, pid_s) in seen:
            continue
        seen.add((sid_s, pid_s))
        by_sid[sid_s].append(
            _LineupEntry(
                side=side_s,
                is_starter=bool(is_starter),
                position=str(pos or "").strip().upper(),
                player_id=pid_s,
            )
        )
    return by_sid


def _load_ratings_minutes(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[tuple[str, str], int]:
    if not _table_exists(duck_con, "srct_player_ratings"):
        return {}
    rows = duck_con.execute(
        """
        SELECT sid, player_id, minutes
        FROM srct_player_ratings
        WHERE player_id IS NOT NULL AND minutes IS NOT NULL
        """
    ).fetchall()
    out: dict[tuple[str, str], int] = {}
    for sid, pid, mins in rows:
        pid_s = str(pid).strip()
        if not pid_s or pid_s == "0":
            continue
        out[(str(sid), pid_s)] = max(0, min(_MAX_MINUTES, int(mins)))
    return out


def _load_half_stats(duck_con: duckdb.DuckDBPyConnection) -> dict[str, _HalfStats]:
    if not _table_exists(duck_con, "srct_half_stats"):
        return {}
    rows = duck_con.execute(
        """
        SELECT sid, home_npxg, away_npxg, home_xg, away_xg,
               home_red_minutes, away_red_minutes
        FROM srct_half_stats
        WHERE period = 'full'
        """
    ).fetchall()
    out: dict[str, _HalfStats] = {}
    for sid, h_npxg, a_npxg, h_xg, a_xg, h_red, a_red in rows:
        hx = h_npxg if h_npxg is not None else h_xg
        ax = a_npxg if a_npxg is not None else a_xg
        out[str(sid)] = _HalfStats(
            home_npxg=float(hx) if hx is not None else None,
            away_npxg=float(ax) if ax is not None else None,
            home_red_minutes=max(0, min(_FULL_MINUTES, int(h_red or 0))),
            away_red_minutes=max(0, min(_FULL_MINUTES, int(a_red or 0))),
        )
    return out


@dataclass
class _EventAccum:
    sub_on: dict[str, int]
    sub_off: dict[str, int]
    red_off: dict[str, int]
    home_reds: list[int]
    away_reds: list[int]
    goals: list[tuple[int, str, str]]
    boundaries: set[int]


def _new_event_accum() -> _EventAccum:
    return _EventAccum(
        sub_on={},
        sub_off={},
        red_off={},
        home_reds=[],
        away_reds=[],
        goals=[],
        boundaries=set(),
    )


def _record_event_row(
    acc: _EventAccum,
    minute: object,
    side: object,
    kind: object,
    pid: object,
    detail_json: object,
) -> None:
    ev_min = max(0, min(_FULL_MINUTES, int(str(minute or 0))))
    kind_s = str(kind or "").strip().lower()
    side_s = str(side or "").strip().lower()
    acc.boundaries.add(ev_min)
    if kind_s == "sub":
        on_id, off_id = _parse_sub_pair(pid, detail_json)
        if on_id and on_id not in acc.sub_on:
            acc.sub_on[on_id] = ev_min
        if off_id and off_id not in acc.sub_off:
            acc.sub_off[off_id] = ev_min
    elif kind_s in ("red", "second_yellow"):
        pid_s = str(pid).strip() if pid is not None else ""
        if pid_s and pid_s not in acc.red_off:
            acc.red_off[pid_s] = ev_min
        if side_s == "home":
            acc.home_reds.append(ev_min)
        elif side_s == "away":
            acc.away_reds.append(ev_min)
    elif kind_s in ("goal", "penalty_goal", "own_goal") and side_s in ("home", "away"):
        acc.goals.append((ev_min, side_s, kind_s))


def _load_events(duck_con: duckdb.DuckDBPyConnection) -> dict[str, _EventWindow]:
    if not _table_exists(duck_con, "srct_match_events"):
        return {}
    rows = duck_con.execute(
        """
        SELECT sid, minute, side, kind, player_id, detail_json
        FROM srct_match_events
        WHERE kind IN (
            'sub', 'red', 'second_yellow', 'goal', 'penalty_goal', 'own_goal'
        )
        ORDER BY sid, minute, event_idx
        """
    ).fetchall()
    by_sid: dict[str, _EventAccum] = defaultdict(_new_event_accum)
    for sid, minute, side, kind, pid, detail_json in rows:
        _record_event_row(by_sid[str(sid)], minute, side, kind, pid, detail_json)
    return {
        sid_s: _EventWindow(
            sub_on=acc.sub_on,
            sub_off=acc.sub_off,
            red_off=acc.red_off,
            home_red_min=_FULL_MINUTES - min(acc.home_reds) if acc.home_reds else 0,
            away_red_min=_FULL_MINUTES - min(acc.away_reds) if acc.away_reds else 0,
            home_red_minutes=tuple(sorted(acc.home_reds)),
            away_red_minutes=tuple(sorted(acc.away_reds)),
            goal_events=tuple(acc.goals),
            stint_boundaries=tuple(sorted(acc.boundaries)),
        )
        for sid_s, acc in by_sid.items()
    }


def _derive_minutes(
    entry: _LineupEntry,
    rating_minutes: int | None,
    ev: _EventWindow | None,
) -> int:
    if rating_minutes is not None:
        return rating_minutes
    sub_on = ev.sub_on if ev is not None else {}
    sub_off = ev.sub_off if ev is not None else {}
    red_off = ev.red_off if ev is not None else {}
    if entry.is_starter:
        end_min = _FULL_MINUTES
        if entry.player_id in sub_off:
            end_min = min(end_min, sub_off[entry.player_id])
        if entry.player_id in red_off:
            end_min = min(end_min, red_off[entry.player_id])
        return max(0, end_min)
    if entry.player_id in sub_on:
        start_min = sub_on[entry.player_id]
        end_min = _FULL_MINUTES
        if entry.player_id in sub_off:
            end_min = min(end_min, sub_off[entry.player_id])
        if entry.player_id in red_off:
            end_min = min(end_min, red_off[entry.player_id])
        return max(0, end_min - start_min)
    return 0


def _resolve_goal_stints(
    match: _MatchMeta,
    ev: _EventWindow | None,
) -> list[tuple[int, str]] | None:
    """
    Validate goal event timestamps against the final scoreline.

    Returns ``(minute, scoring_side)`` tuples when the event ledger reconciles
    with ``(home_goals, away_goals)`` (handling both own-goal side conventions),
    or ``None`` to trigger clean fallback to match-level effective minutes.
    """
    if ev is None:
        return None
    if not ev.goal_events:
        if (
            match.home_goals == 0
            and match.away_goals == 0
            and bool(ev.stint_boundaries)
        ):
            return []
        return None
    for flip_own in (True, False):
        resolved: list[tuple[int, str]] = []
        hg = 0
        ag = 0
        for minute, side, kind in ev.goal_events:
            scorer = (
                ("away" if side == "home" else "home")
                if (kind == "own_goal" and flip_own)
                else side
            )
            if scorer == "home":
                hg += 1
            else:
                ag += 1
            resolved.append((minute, scorer))
        if hg == match.home_goals and ag == match.away_goals:
            return resolved
    return None


@dataclass(frozen=True)
class _StintSlice:
    start: int
    end: int
    excess_goals: float
    excess_npxg: float
    home_eff_min: float
    away_eff_min: float


def _build_stints(
    ev: _EventWindow,
    resolved_goals: list[tuple[int, str]],
    expected_net: float,
    match_excess_npxg: float,
    home_red_fallback: int,
    away_red_fallback: int,
) -> list[_StintSlice]:
    pts = {0, _FULL_MINUTES}
    for m in ev.stint_boundaries:
        if 0 < m < _FULL_MINUTES:
            pts.add(m)
    bounds = sorted(pts)
    home_reds = (
        ev.home_red_minutes
        if ev.home_red_minutes
        else ((_FULL_MINUTES - home_red_fallback,) if home_red_fallback > 0 else ())
    )
    away_reds = (
        ev.away_red_minutes
        if ev.away_red_minutes
        else ((_FULL_MINUTES - away_red_fallback,) if away_red_fallback > 0 else ())
    )
    stints: list[_StintSlice] = []
    n_intervals = len(bounds) - 1
    red_factor = max(_MIN_EFF_MINUTES / float(_FULL_MINUTES), 1.0 - _RED_DISCOUNT)
    for idx in range(n_intervals):
        t0, t1 = bounds[idx], bounds[idx + 1]
        dur = t1 - t0
        if dur <= 0:
            continue
        is_last = idx == n_intervals - 1
        gh_k = 0
        ga_k = 0
        for g_min, scorer in resolved_goals:
            in_bucket = (t0 <= g_min < t1) or (is_last and g_min == _FULL_MINUTES)
            if in_bucket:
                if scorer == "home":
                    gh_k += 1
                else:
                    ga_k += 1
        frac = dur / float(_FULL_MINUTES)
        excess_goals_k = float(gh_k - ga_k) - expected_net * frac
        excess_npxg_k = match_excess_npxg * frac
        h_down = any(r <= t0 for r in home_reds)
        a_down = any(r <= t0 for r in away_reds)
        stints.append(
            _StintSlice(
                start=t0,
                end=t1,
                excess_goals=excess_goals_k,
                excess_npxg=excess_npxg_k,
                home_eff_min=float(dur) * (red_factor if h_down else 1.0),
                away_eff_min=float(dur) * (red_factor if a_down else 1.0),
            )
        )
    return stints


def _player_interval(
    entry: _LineupEntry,
    ev: _EventWindow,
) -> tuple[int, int] | None:
    if entry.is_starter:
        end_min = _FULL_MINUTES
        if entry.player_id in ev.sub_off:
            end_min = min(end_min, ev.sub_off[entry.player_id])
        if entry.player_id in ev.red_off:
            end_min = min(end_min, ev.red_off[entry.player_id])
        return (0, end_min) if end_min > 0 else None
    if entry.player_id in ev.sub_on:
        start_min = ev.sub_on[entry.player_id]
        end_min = _FULL_MINUTES
        if entry.player_id in ev.sub_off:
            end_min = min(end_min, ev.sub_off[entry.player_id])
        if entry.player_id in ev.red_off:
            end_min = min(end_min, ev.red_off[entry.player_id])
        return (start_min, end_min) if end_min > start_min else None
    return None


def _player_excess_rates(
    entry: _LineupEntry,
    mins: int,
    ev: _EventWindow | None,
    stints: list[_StintSlice] | None,
    match_excess_npxg: float,
    match_excess_goals: float,
    team_eff_min: float,
) -> tuple[float, float, float]:
    """Return ``(excess_npxg_p90, excess_goals_p90, eff_weight)`` for one player."""
    if mins <= 0:
        return 0.0, 0.0, 0.0
    sign = 1.0 if entry.side == "home" else -1.0
    if stints is not None and ev is not None:
        interval = _player_interval(entry, ev)
        if interval is not None:
            p_start, p_end = interval
            raw_dur = 0
            eff_dur = 0.0
            sum_npxg = 0.0
            sum_goals = 0.0
            for s in stints:
                if p_start <= s.start and s.end <= p_end:
                    raw_dur += s.end - s.start
                    eff_dur += (
                        s.home_eff_min if entry.side == "home" else s.away_eff_min
                    )
                    sum_npxg += s.excess_npxg
                    sum_goals += s.excess_goals
            if raw_dur > 0 and eff_dur > 0.0:
                denom = max(_MIN_EFF_MINUTES, eff_dur)
                npxg_p90 = sign * sum_npxg * (_FULL_MINUTES / denom)
                goals_p90 = sign * sum_goals * (_FULL_MINUTES / denom)
                eff_w = float(mins) * (eff_dur / float(raw_dur))
                return npxg_p90, goals_p90, eff_w
    npxg_p90 = sign * match_excess_npxg * (_FULL_MINUTES / team_eff_min)
    goals_p90 = sign * match_excess_goals * (_FULL_MINUTES / team_eff_min)
    eff_w = float(mins) * (team_eff_min / float(_FULL_MINUTES))
    return npxg_p90, goals_p90, eff_w


def _make_strength_fixture(
    match: _MatchMeta,
    divisions: dict[str, strength.Environment],
) -> strength.Fixture | None:
    home = match.home.strip()
    away = match.away.strip()
    if not home or not away or home == away:
        return None
    league = match.league.strip() or _DEFAULT_LEAGUE
    if league not in divisions:
        divisions[league] = _DEFAULT_ENV
    return strength.Fixture(
        sid=match.sid,
        home=strength.Club(team=home, division=league),
        away=strength.Club(team=away, division=league),
        kickoff=match.kickoff_utc,
        league=league,
        season=_DEFAULT_SEASON,
    )


def _strength_target(match: _MatchMeta, hs: _HalfStats | None) -> strength.Rates:
    hg = float(max(0, match.home_goals))
    ag = float(max(0, match.away_goals))
    if (
        hs is not None
        and hs.home_npxg is not None
        and hs.away_npxg is not None
        and math.isfinite(hs.home_npxg)
        and math.isfinite(hs.away_npxg)
    ):
        hx = max(0.0, float(hs.home_npxg))
        ax = max(0.0, float(hs.away_npxg))
        return ((hg + hx) / 2.0, (ag + ax) / 2.0)
    return (hg, ag)


def _shrink_impact(
    logs: list[_PlayerMatchLog],
) -> tuple[float, float, int]:
    """Return ``(impact_score, uncertainty, total_minutes)`` via ridge shrinkage."""
    total_min = sum(log.minutes for log in logs)
    if total_min <= 0:
        return 0.0, _BASE_UNCERTAINTY, 0
    w_sum = sum(log.eff_weight for log in logs)
    net_npxg = sum(log.eff_weight * log.net_npxg_per90 for log in logs) / (
        w_sum + _PRIOR_MINUTES
    )
    net_goals = sum(log.eff_weight * log.net_goals_per90 for log in logs) / (
        w_sum + _PRIOR_MINUTES
    )
    score = _NPXG_WEIGHT * net_npxg + _GOALS_WEIGHT * net_goals
    uncertainty = _BASE_UNCERTAINTY / math.sqrt(1.0 + w_sum / _PRIOR_MINUTES)
    return score, uncertainty, total_min


@dataclass(frozen=True)
class _HistoryState:
    player_history: dict[str, list[_PlayerMatchLog]]
    team_history: dict[str, list[tuple[datetime, int]]]
    ratings: dict[tuple[str, str], int]
    window: timedelta
    built_at: str


def _flush_pending(
    pending: list[_PendingMatch],
    up_to: datetime,
    state: _HistoryState,
    strength_filter: strength.OnlineFilter,
    divisions: dict[str, strength.Environment],
) -> None:
    while pending and pending[0].release_utc <= up_to:
        item = pending.pop(0)
        if item.fixture is not None:
            strength_filter.update(item.fixture, divisions, item.target, 1)
        for pid_s, log in item.player_logs:
            state.player_history[pid_s].append(log)
        for team_name, t_min in item.team_mins.items():
            state.team_history[team_name].append((item.kickoff_utc, t_min))


def _emit_match_rows(
    match: _MatchMeta,
    roster: list[_LineupEntry],
    hs: _HalfStats | None,
    ev: _EventWindow | None,
    state: _HistoryState,
    *,
    expected_net: float,
    fixture: strength.Fixture | None,
) -> tuple[list[tuple[object, ...]], _PendingMatch]:
    cutoff = match.kickoff_utc - state.window
    kickoff_iso = match.kickoff_utc.isoformat()
    home_red = hs.home_red_minutes if hs is not None else (ev.home_red_min if ev else 0)
    away_red = hs.away_red_minutes if hs is not None else (ev.away_red_min if ev else 0)
    raw_net_goals = float(match.home_goals - match.away_goals)
    raw_net_npxg = (
        float(hs.home_npxg - hs.away_npxg)
        if hs is not None and hs.home_npxg is not None and hs.away_npxg is not None
        else raw_net_goals
    )
    match_excess_goals = raw_net_goals - expected_net
    match_excess_npxg = raw_net_npxg - expected_net
    resolved_goals = _resolve_goal_stints(match, ev)
    stints = (
        _build_stints(
            ev,
            resolved_goals,
            expected_net,
            match_excess_npxg,
            home_red,
            away_red,
        )
        if ev is not None and resolved_goals is not None
        else None
    )
    rows: list[tuple[object, ...]] = []
    pending_player_logs: list[tuple[str, _PlayerMatchLog]] = []
    pending_team_mins: dict[str, int] = defaultdict(int)
    for entry in roster:
        team = match.home if entry.side == "home" else match.away
        red_exp = home_red if entry.side == "home" else away_red
        mins = _derive_minutes(
            entry, state.ratings.get((match.sid, entry.player_id)), ev
        )
        team_eff_min = max(
            _MIN_EFF_MINUTES, float(_FULL_MINUTES) - _RED_DISCOUNT * red_exp
        )
        net_npxg_p90, net_goals_p90, eff_w = _player_excess_rates(
            entry,
            mins,
            ev,
            stints,
            match_excess_npxg,
            match_excess_goals,
            team_eff_min,
        )
        prior_logs = [
            log
            for log in state.player_history[entry.player_id]
            if cutoff <= log.kickoff < match.kickoff_utc
        ]
        prior_score, prior_unc, prior_min = _shrink_impact(prior_logs)
        prior_starter_min = sum(log.minutes for log in prior_logs if log.started)
        team_prior_min = sum(
            m for dt, m in state.team_history[team] if cutoff <= dt < match.kickoff_utc
        )
        starter_share = (
            min(1.0, max(0.0, prior_starter_min / team_prior_min))
            if team_prior_min > 0
            else 0.0
        )
        rows.append(
            (
                match.sid,
                entry.player_id,
                team,
                entry.side,
                entry.position,
                kickoff_iso,
                mins,
                1 if entry.is_starter else 0,
                round(net_npxg_p90, 6),
                round(net_goals_p90, 6),
                len(prior_logs),
                prior_min,
                prior_starter_min,
                round(starter_share, 6),
                round(prior_score, 6),
                round(prior_unc, 6),
                1 if prior_min < _MIN_PRIOR_MINUTES else 0,
                red_exp,
                SOURCE_VERSION,
                state.built_at,
            )
        )
        pending_player_logs.append(
            (
                entry.player_id,
                _PlayerMatchLog(
                    kickoff=match.kickoff_utc,
                    team=team,
                    minutes=mins,
                    started=1 if entry.is_starter else 0,
                    net_npxg_per90=net_npxg_p90,
                    net_goals_per90=net_goals_p90,
                    eff_weight=eff_w,
                ),
            )
        )
        if entry.is_starter:
            pending_team_mins[team] = max(pending_team_mins[team], _FULL_MINUTES)
    pending = _PendingMatch(
        release_utc=match.kickoff_utc + _MATCH_COMPLETION_BUFFER,
        fixture=fixture,
        target=_strength_target(match, hs),
        player_logs=pending_player_logs,
        team_mins=pending_team_mins,
        kickoff_utc=match.kickoff_utc,
    )
    return rows, pending


def materialize_player_impact(
    duck_con: duckdb.DuckDBPyConnection,
    catalog_conn: sqlite3.Connection,
    *,
    lookback_days: int = _ROLLING_DAYS,
    now: datetime | None = None,
) -> MaterializeResult:
    """
    Materialize PIT-clean ``srct_player_impact`` rows into ``catalog``.

    All DuckDB reads and forward-only Python calculations complete before a single
    short ``atomic(catalog_conn)`` upsert transaction is opened.
    """
    matches = _load_matches(duck_con)
    lineups = _load_lineups(duck_con)
    half_stats = _load_half_stats(duck_con)
    events = _load_events(duck_con)

    built_at = utc_now_iso() if now is None else now.astimezone(UTC).isoformat()
    state = _HistoryState(
        player_history=defaultdict(list),
        team_history=defaultdict(list),
        ratings=_load_ratings_minutes(duck_con),
        window=timedelta(days=lookback_days),
        built_at=built_at,
    )
    strength_filter = strength.OnlineFilter()
    divisions: dict[str, strength.Environment] = {}
    pending: list[_PendingMatch] = []
    out_rows: list[tuple[object, ...]] = []
    processed = 0

    for match in matches:
        roster = lineups.get(match.sid)
        if not roster:
            continue
        _flush_pending(pending, match.kickoff_utc, state, strength_filter, divisions)
        fixture = _make_strength_fixture(match, divisions)
        # Strictly emit pre-match expected rates BEFORE queuing this match's update.
        if fixture is not None:
            exp_h, exp_a = strength_filter.forecast(fixture, divisions)
            expected_net = exp_h - exp_a
        else:
            expected_net = 0.0
        processed += 1
        match_rows, pending_item = _emit_match_rows(
            match,
            roster,
            half_stats.get(match.sid),
            events.get(match.sid),
            state,
            expected_net=expected_net,
            fixture=fixture,
        )
        out_rows.extend(match_rows)
        pending.append(pending_item)

    with atomic(catalog_conn):
        catalog_conn.executemany(
            """
            INSERT INTO srct_player_impact (
                sid, player_id, team_name, side, position, kickoff_utc,
                minutes_played, started, on_pitch_net_npxg_per90,
                on_pitch_net_goals_per90, rolling_90d_matches,
                rolling_90d_minutes, rolling_90d_starter_minutes,
                rolling_90d_starter_share, impact_score, impact_uncertainty,
                rookie_or_unknown_prior, red_minutes_exposed,
                source_version, materialized_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            ON CONFLICT(sid, player_id) DO UPDATE SET
                team_name = excluded.team_name,
                side = excluded.side,
                position = excluded.position,
                kickoff_utc = excluded.kickoff_utc,
                minutes_played = excluded.minutes_played,
                started = excluded.started,
                on_pitch_net_npxg_per90 = excluded.on_pitch_net_npxg_per90,
                on_pitch_net_goals_per90 = excluded.on_pitch_net_goals_per90,
                rolling_90d_matches = excluded.rolling_90d_matches,
                rolling_90d_minutes = excluded.rolling_90d_minutes,
                rolling_90d_starter_minutes = excluded.rolling_90d_starter_minutes,
                rolling_90d_starter_share = excluded.rolling_90d_starter_share,
                impact_score = excluded.impact_score,
                impact_uncertainty = excluded.impact_uncertainty,
                rookie_or_unknown_prior = excluded.rookie_or_unknown_prior,
                red_minutes_exposed = excluded.red_minutes_exposed,
                source_version = excluded.source_version,
                materialized_at = excluded.materialized_at
            """,
            out_rows,
        )
    return MaterializeResult(
        matches_processed=processed,
        rows_written=len(out_rows),
        materialized_at=built_at,
    )


def _player_key(player: news.Player) -> str:
    stable = (player.stable_id or "").strip()
    if stable.startswith("srct:"):
        return stable.removeprefix("srct:")
    return player.raw_id.strip()


def _prior_stat(logs: list[_PlayerMatchLog]) -> _PlayerPriorStat:
    """Aggregate excess-residual logs into shrinkage and raw mean summaries."""
    total_min = sum(log.minutes for log in logs)
    if total_min <= 0:
        return _PlayerPriorStat(0.0, _BASE_UNCERTAINTY, 0, 0.0, 0.0)
    w_sum = sum(log.eff_weight for log in logs)
    weighted_sum = sum(
        log.eff_weight
        * (_NPXG_WEIGHT * log.net_npxg_per90 + _GOALS_WEIGHT * log.net_goals_per90)
        for log in logs
    )
    obs_mean = (weighted_sum / w_sum) if w_sum > 0.0 else 0.0
    shrunk = weighted_sum / (w_sum + _PRIOR_MINUTES)
    uncertainty = _BASE_UNCERTAINTY / math.sqrt(1.0 + w_sum / _PRIOR_MINUTES)
    return _PlayerPriorStat(shrunk, uncertainty, total_min, w_sum, obs_mean)


def _aggregate_prior_logs(
    rows: list[sqlite3.Row],
) -> tuple[
    dict[str, _PlayerPriorStat],
    dict[str, list[str]],
    dict[str, str],
]:
    by_player: dict[str, list[_PlayerMatchLog]] = defaultdict(list)
    team_player_mins: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
    player_positions: dict[str, str] = {}
    for row in rows:
        pid = str(row["player_id"])
        team = str(row["team_name"])
        pos = str(row["position"] or "").strip()
        if pos:
            player_positions[pid] = pos
        mins = int(row["minutes_played"])
        started = int(row["started"])
        red_exp = int(row["red_minutes_exposed"])
        team_eff_min = max(
            _MIN_EFF_MINUTES, float(_FULL_MINUTES) - _RED_DISCOUNT * red_exp
        )
        eff_w = float(mins) * (team_eff_min / float(_FULL_MINUTES))
        by_player[pid].append(
            _PlayerMatchLog(
                kickoff=_to_utc(row["kickoff_utc"]),
                team=team,
                minutes=mins,
                started=started,
                net_npxg_per90=float(row["on_pitch_net_npxg_per90"]),
                net_goals_per90=float(row["on_pitch_net_goals_per90"]),
                eff_weight=eff_w,
            )
        )
        prev_st, prev_tot = team_player_mins[team].get(pid, (0, 0))
        team_player_mins[team][pid] = (
            prev_st + (mins if started else 0),
            prev_tot + mins,
        )
    player_stats = {pid: _prior_stat(logs) for pid, logs in by_player.items()}
    baselines = {
        team: [
            pid
            for pid, _ in sorted(
                counts.items(),
                key=lambda item: (-item[1][0], -item[1][1], item[0]),
            )[:_XI]
        ]
        for team, counts in team_player_mins.items()
    }
    return player_stats, baselines, player_positions


def _match_missing_regular(
    tier: PositionTier,
    available_missing: list[str],
    player_positions: dict[str, str],
) -> str | None:
    if not available_missing:
        return None
    for idx, miss_id in enumerate(available_missing):
        if _position_tier(player_positions.get(miss_id, "")) == tier:
            return available_missing.pop(idx)
    return available_missing.pop(0)


def _side_delta(
    squad: list[news.Player],
    baseline_ids: list[str],
    player_stats: dict[str, _PlayerPriorStat],
    player_positions: dict[str, str],
) -> tuple[float, float, bool, list[str], list[str]]:
    starter_ids = [_player_key(p) for p in squad]
    starter_set = set(starter_ids)
    missing_regulars = [pid for pid in baseline_ids if pid not in starter_set]

    tier_scores: dict[PositionTier, list[float]] = defaultdict(list)
    all_base_scores: list[float] = []
    for pid in baseline_ids:
        b_stat = player_stats.get(pid)
        b_score = b_stat.shrunk_score if b_stat is not None else 0.0
        b_tier = _position_tier(player_positions.get(pid, ""))
        tier_scores[b_tier].append(b_score)
        all_base_scores.append(b_score)
    team_regular_mean = (
        sum(all_base_scores) / len(all_base_scores) if all_base_scores else 0.0
    )

    available_missing = list(missing_regulars)
    unknown_ids: list[str] = []
    starter_impact = 0.0
    starter_unc_sq = 0.0
    for player, pid in zip(squad, starter_ids, strict=True):
        stat = player_stats.get(pid)
        prior_min = stat.total_minutes if stat is not None else 0
        if prior_min < _MIN_PRIOR_MINUTES:
            unknown_ids.append(pid)
            tier = _position_tier(player.role or player_positions.get(pid, ""))
            bucket = tier_scores.get(tier)
            tier_base = sum(bucket) / len(bucket) if bucket else team_regular_mean
            matched_missing = _match_missing_regular(
                tier, available_missing, player_positions
            )
            if matched_missing is not None:
                m_stat = player_stats.get(matched_missing)
                m_score = m_stat.shrunk_score if m_stat is not None else 0.0
                anchor = min(tier_base, m_score)
            else:
                anchor = tier_base
            prior_score = anchor - _POSITION_PENALTIES[tier]
            w_sum = stat.eff_weight_sum if stat is not None else 0.0
            if w_sum <= 0.0 or stat is None:
                score = prior_score
                unc = _BASE_UNCERTAINTY
            else:
                score = (_PRIOR_MINUTES * prior_score + w_sum * stat.obs_mean) / (
                    _PRIOR_MINUTES + w_sum
                )
                unc = stat.uncertainty
        else:
            score = stat.shrunk_score if stat is not None else 0.0
            unc = stat.uncertainty if stat is not None else _BASE_UNCERTAINTY
        starter_impact += score
        starter_unc_sq += unc * unc
    baseline_impact = sum(all_base_scores)
    delta = (starter_impact - baseline_impact) if baseline_ids else 0.0
    uncertainty = math.sqrt(starter_unc_sq / max(1, len(starter_ids)))
    return delta, uncertainty, bool(unknown_ids), unknown_ids, missing_regulars


def query_lineup_replacement_delta(
    catalog_conn: sqlite3.Connection,
    sheet: news.Sheet,
    cutoff_utc: datetime,
    *,
    effective_salestop_utc: datetime | None = None,
    lookback_days: int = _ROLLING_DAYS,
) -> LineupReplacementDelta | None:
    """
    Compute PIT-clean M4 11v11 starter replacement delta vs trailing 90d regulars.

    Strictly masks any lineup received or readable after
    ``min(cutoff_utc, effective_salestop_utc)``. Returns ``None`` when unconfirmed
    or masked. Starters with insufficient prior minutes are anchored to the team's
    same-position regular baseline (falling back to team regular mean) minus a
    non-negative positional replacement penalty, with ``rookie_or_unknown_prior=True``
    and elevated uncertainty.
    """
    if cutoff_utc.utcoffset() is None:
        raise ValueError("cutoff_utc must be timezone-aware")
    if (
        effective_salestop_utc is not None
        and effective_salestop_utc.utcoffset() is None
    ):
        raise ValueError("effective_salestop_utc must be timezone-aware")
    effective_cut = (
        min(cutoff_utc, effective_salestop_utc)
        if effective_salestop_utc is not None
        else cutoff_utc
    )
    if not sheet.confirmed or not sheet.visible(effective_cut) or sheet.kickoff is None:
        return None
    history_end = (
        min(effective_cut, sheet.kickoff).astimezone(UTC) - _MATCH_COMPLETION_BUFFER
    )
    history_start = history_end - timedelta(days=lookback_days)
    home_squad = [p for p in sheet.players if p.side == "home"]
    away_squad = [p for p in sheet.players if p.side == "away"]
    home_team = home_squad[0].team.strip()
    away_team = away_squad[0].team.strip()
    starter_ids = [_player_key(p) for p in sheet.players]
    placeholders = ",".join("?" for _ in starter_ids)
    rows = catalog_conn.execute(
        f"""
        SELECT player_id, team_name, position, kickoff_utc, minutes_played, started,
               on_pitch_net_npxg_per90, on_pitch_net_goals_per90,
               red_minutes_exposed
        FROM srct_player_impact
        WHERE kickoff_utc >= ? AND kickoff_utc < ?
          AND (team_name IN (?, ?) OR player_id IN ({placeholders}))
        ORDER BY kickoff_utc, sid, player_id
        """,  # noqa: S608 - literal table name, parameterized values
        (
            history_start.isoformat(),
            history_end.isoformat(),
            home_team,
            away_team,
            *starter_ids,
        ),
    ).fetchall()
    player_stats, baselines, player_positions = _aggregate_prior_logs(rows)
    home_base = baselines.get(home_team, [])
    away_base = baselines.get(away_team, [])
    h_delta, h_unc, h_rookie, h_unk, h_miss = _side_delta(
        home_squad, home_base, player_stats, player_positions
    )
    a_delta, a_unc, a_rookie, a_unk, a_miss = _side_delta(
        away_squad, away_base, player_stats, player_positions
    )
    unknown_all = tuple(sorted(set(h_unk) | set(a_unk)))
    return LineupReplacementDelta(
        home_delta=round(h_delta, 6),
        away_delta=round(a_delta, 6),
        home_uncertainty=round(h_unc, 6),
        away_uncertainty=round(a_unc, 6),
        home_rookie_or_unknown=h_rookie,
        away_rookie_or_unknown=a_rookie,
        rookie_or_unknown_prior=h_rookie or a_rookie,
        unknown_player_ids=unknown_all,
        home_missing_regular_ids=tuple(h_miss),
        away_missing_regular_ids=tuple(a_miss),
        home_baseline_count=len(home_base),
        away_baseline_count=len(away_base),
    )
