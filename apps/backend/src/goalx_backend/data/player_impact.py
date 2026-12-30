"""
PIT-clean Source T player on-pitch impact materializer and M4 lineup delta query.

Strictly zero odds, market, or implied-probability inputs anywhere in this module.
Reads only completed matches from Source T deep Silver views (``fixture_universe``,
``srct_lineups_deep``, ``srct_match_events``, ``srct_player_ratings``,
``srct_half_stats``), computes rolling 90-day starter shares and ridge-regularized
on-pitch net npxG/goal impact forward-only outside any SQLite write transaction,
and batch-upserts into the rebuildable ``catalog`` table ``srct_player_impact``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data import news
from goalx_backend.db import atomic, utc_now_iso

SOURCE_VERSION: Final[str] = "srct_player_impact_v1"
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
_XI: Final[int] = 11
_MATCH_COMPLETION_BUFFER: Final[timedelta] = timedelta(minutes=120)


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
class _MatchMeta:
    sid: str
    kickoff_utc: datetime
    home: str
    away: str
    home_goals: int
    away_goals: int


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


def _load_matches(duck_con: duckdb.DuckDBPyConnection) -> list[_MatchMeta]:
    if not _table_exists(duck_con, "fixture_universe"):
        return []
    rows = duck_con.execute(
        """
        SELECT sid, kickoff, home, away, home_goals, away_goals
        FROM fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """
    ).fetchall()
    out = [
        _MatchMeta(
            sid=str(sid),
            kickoff_utc=_to_utc(kickoff),
            home=str(home),
            away=str(away),
            home_goals=int(hg),
            away_goals=int(ag),
        )
        for sid, kickoff, home, away, hg, ag in rows
    ]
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


def _load_events(duck_con: duckdb.DuckDBPyConnection) -> dict[str, _EventWindow]:
    if not _table_exists(duck_con, "srct_match_events"):
        return {}
    rows = duck_con.execute(
        """
        SELECT sid, minute, side, kind, player_id, detail_json
        FROM srct_match_events
        WHERE kind IN ('sub', 'red', 'second_yellow')
        ORDER BY sid, minute, event_idx
        """
    ).fetchall()
    sub_on: dict[str, dict[str, int]] = defaultdict(dict)
    sub_off: dict[str, dict[str, int]] = defaultdict(dict)
    red_off: dict[str, dict[str, int]] = defaultdict(dict)
    home_earliest_red: dict[str, int] = {}
    away_earliest_red: dict[str, int] = {}
    all_sids: set[str] = set()
    for sid, minute, side, kind, pid, detail_json in rows:
        sid_s = str(sid)
        all_sids.add(sid_s)
        ev_min = max(0, min(_FULL_MINUTES, int(minute or 0)))
        kind_s = str(kind or "").strip().lower()
        side_s = str(side or "").strip().lower()
        if kind_s == "sub":
            on_id, off_id = _parse_sub_pair(pid, detail_json)
            if on_id and on_id not in sub_on[sid_s]:
                sub_on[sid_s][on_id] = ev_min
            if off_id and off_id not in sub_off[sid_s]:
                sub_off[sid_s][off_id] = ev_min
        elif kind_s in ("red", "second_yellow"):
            pid_s = str(pid).strip() if pid is not None else ""
            if pid_s and pid_s not in red_off[sid_s]:
                red_off[sid_s][pid_s] = ev_min
            if side_s == "home":
                home_earliest_red[sid_s] = min(
                    home_earliest_red.get(sid_s, _FULL_MINUTES), ev_min
                )
            elif side_s == "away":
                away_earliest_red[sid_s] = min(
                    away_earliest_red.get(sid_s, _FULL_MINUTES), ev_min
                )
    return {
        sid_s: _EventWindow(
            sub_on=sub_on[sid_s],
            sub_off=sub_off[sid_s],
            red_off=red_off[sid_s],
            home_red_min=(
                _FULL_MINUTES - home_earliest_red[sid_s]
                if sid_s in home_earliest_red
                else 0
            ),
            away_red_min=(
                _FULL_MINUTES - away_earliest_red[sid_s]
                if sid_s in away_earliest_red
                else 0
            ),
        )
        for sid_s in all_sids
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


def _emit_match_rows(
    match: _MatchMeta,
    roster: list[_LineupEntry],
    hs: _HalfStats | None,
    ev: _EventWindow | None,
    state: _HistoryState,
) -> list[tuple[object, ...]]:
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
    rows: list[tuple[object, ...]] = []
    pending_player_logs: list[tuple[str, _PlayerMatchLog]] = []
    pending_team_mins: dict[str, int] = defaultdict(int)
    for entry in roster:
        team = match.home if entry.side == "home" else match.away
        red_exp = home_red if entry.side == "home" else away_red
        mins = _derive_minutes(
            entry, state.ratings.get((match.sid, entry.player_id)), ev
        )
        sign = 1.0 if entry.side == "home" else -1.0
        team_eff_min = max(15.0, float(_FULL_MINUTES) - _RED_DISCOUNT * red_exp)
        net_npxg_p90 = sign * raw_net_npxg * (_FULL_MINUTES / team_eff_min)
        net_goals_p90 = sign * raw_net_goals * (_FULL_MINUTES / team_eff_min)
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
        eff_w = float(mins) * (team_eff_min / float(_FULL_MINUTES))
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
    for pid_s, log in pending_player_logs:
        state.player_history[pid_s].append(log)
    for team_name, t_min in pending_team_mins.items():
        state.team_history[team_name].append((match.kickoff_utc, t_min))
    return rows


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
    out_rows: list[tuple[object, ...]] = []
    processed = 0

    for match in matches:
        roster = lineups.get(match.sid)
        if not roster:
            continue
        processed += 1
        out_rows.extend(
            _emit_match_rows(
                match,
                roster,
                half_stats.get(match.sid),
                events.get(match.sid),
                state,
            )
        )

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


def _aggregate_prior_logs(
    rows: list[sqlite3.Row],
) -> tuple[dict[str, tuple[float, float, int]], dict[str, list[str]]]:
    by_player: dict[str, list[_PlayerMatchLog]] = defaultdict(list)
    team_player_mins: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
    for row in rows:
        pid = str(row["player_id"])
        team = str(row["team_name"])
        mins = int(row["minutes_played"])
        started = int(row["started"])
        red_exp = int(row["red_minutes_exposed"])
        team_eff_min = max(15.0, float(_FULL_MINUTES) - _RED_DISCOUNT * red_exp)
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
    player_stats = {pid: _shrink_impact(logs) for pid, logs in by_player.items()}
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
    return player_stats, baselines


def _side_delta(
    squad: list[news.Player],
    baseline_ids: list[str],
    player_stats: dict[str, tuple[float, float, int]],
) -> tuple[float, float, bool, list[str], list[str]]:
    starter_ids = [_player_key(p) for p in squad]
    starter_set = set(starter_ids)
    missing_regulars = [pid for pid in baseline_ids if pid not in starter_set]
    unknown_ids: list[str] = []
    starter_impact = 0.0
    starter_unc_sq = 0.0
    for pid in starter_ids:
        score, unc, prior_min = player_stats.get(pid, (0.0, _BASE_UNCERTAINTY, 0))
        starter_impact += score
        starter_unc_sq += unc * unc
        if prior_min < _MIN_PRIOR_MINUTES:
            unknown_ids.append(pid)
    baseline_impact = sum(
        player_stats.get(pid, (0.0, _BASE_UNCERTAINTY, 0))[0] for pid in baseline_ids
    )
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
    or masked. Starters with insufficient prior minutes explicitly trigger
    ``rookie_or_unknown_prior=True`` with elevated uncertainty.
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
        SELECT player_id, team_name, kickoff_utc, minutes_played, started,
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
    player_stats, baselines = _aggregate_prior_logs(rows)
    home_base = baselines.get(home_team, [])
    away_base = baselines.get(away_team, [])
    h_delta, h_unc, h_rookie, h_unk, h_miss = _side_delta(
        home_squad, home_base, player_stats
    )
    a_delta, a_unc, a_rookie, a_unk, a_miss = _side_delta(
        away_squad, away_base, player_stats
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
