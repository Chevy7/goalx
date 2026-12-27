"""
Data-owned strict-PIT DuckDB readers for PricingKernel, live research, and confirmation.

Enforces ADR-0008 (all DuckDB SQL on ``odds_change_event``, ``market_quote``,
``jc_sp_change_event``, ``fixture_universe``, ``srct_*``, ``fotmob_*``, and
``prematch_weather_forecast`` stays inside ``goalx_backend.data``) plus two
domain conversion invariants:
- AH line sign: Source T ``LINE_MAP`` uses ``+1.0`` = home gives 1 goal;
  kernel & Jingcai ``HHAD`` use ``-1.0`` = home gives 1 goal (always negate).
- Two-way waters: Source T AH/OU waters are Hong Kong net odds (decimal =
  ``1.0 + water``), validated to a sane overround band ``[0.95, 1.25]``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

import duckdb

from goalx_backend import odds_math as om
from goalx_backend.data import far_rows, sale_clock

DuckCon = duckdb.DuckDBPyConnection

_BEIJING = timezone(timedelta(hours=8))
_MIN_WATER = 0.01
_MIN_OVERROUND = 0.95
_MAX_OVERROUND = 1.25
_PINNACLE_1X2 = frozenset({"177", "srct:1x2:177", "pinnacle"})
_CROWN_1X2 = frozenset({"545", "srct:1x2:545", "crown"})
_SHARP_1X2_IDS = _PINNACLE_1X2 | _CROWN_1X2
_PINNACLE_AH = frozenset({"47", "srct:ah:47", "pinnacle"})
_CROWN_AH = frozenset({"3", "srct:ah:3", "crown"})
_SHARP_AH_IDS = _PINNACLE_AH | _CROWN_AH
_VALID_HAD_LINE_MIN = 1.0001
_MS_PER_SECOND = 1000.0
_MAX_PRIOR_MATCHES = 10


@dataclass(frozen=True)
class Raw1X2Quote:
    """Single bookmaker 1X2 decimal quote at an aware UTC observation time."""

    bookmaker_id: str
    home_odds: float
    draw_odds: float
    away_odds: float
    observed_at: datetime


@dataclass(frozen=True)
class RawLineQuote:
    """Single two-way AH/OU quote in kernel sign convention and decimal odds."""

    bookmaker_id: str
    line: float
    side_a_odds: float
    side_b_odds: float
    observed_at: datetime


@dataclass(frozen=True)
class KernelMarketInputs:
    """Strict-PIT multi-market quotes assembled for one Source T ``sid``."""

    quotes_1x2: tuple[Raw1X2Quote, ...] = ()
    quotes_ah: tuple[RawLineQuote, ...] = ()
    quotes_ou: tuple[RawLineQuote, ...] = ()


@dataclass(frozen=True)
class SharpTimelineTick:
    """One pre-cutoff sharp bookmaker probability or AH line tick."""

    at: datetime
    kind: str  # "pinnacle_1x2" | "crown_1x2" | "pinnacle_ah" | "crown_ah"
    home_prob: float | None = None
    draw_prob: float | None = None
    away_prob: float | None = None
    ah_line: float | None = None


@dataclass(frozen=True)
class LineupEntry:
    """Normalized lineup player row for deep research cards."""

    name: str
    expected_value_eur: float | None = None
    position: str | None = None
    is_starter: bool = True


@dataclass(frozen=True)
class DeepMatchContext:
    """Pre-match rolling H1/H2 npxG, red-card exposure, lineups, injuries, weather."""

    home_h1_npxg: float | None = None
    home_h2_npxg: float | None = None
    away_h1_npxg: float | None = None
    away_h2_npxg: float | None = None
    home_red_minutes: int = 0
    away_red_minutes: int = 0
    lineup_value_drop_pct: float | None = None
    lineup_status: str = "pending_75m"  # "confirmed" | "expected" | "pending_75m"
    home_lineup: tuple[LineupEntry, ...] = ()
    away_lineup: tuple[LineupEntry, ...] = ()
    injuries: tuple[str, ...] = ()
    weather_summary: str | None = None
    effective_precipitation_mm: float | None = None
    effective_wind_gusts_kmh: float | None = None


@dataclass(frozen=True)
class SealedConfirmationMatch:
    """One finished match strictly sliced at pre-``SaleStop`` cutoff."""

    jc_match_id: str
    sid: str
    season_year: int
    kickoff_utc: datetime
    salestop_utc: datetime
    home_goals: int
    away_goals: int
    market_inputs: KernelMarketInputs = field(default_factory=KernelMarketInputs)
    jc_had_odds: tuple[float, float, float] | None = None
    jc_hhad_goal_line: float | None = None
    jc_hhad_odds: tuple[float, float, float] | None = None
    pit_provenance: str = "live_observed_pit"


def _safe_float(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        try:
            val = float(raw)
        except ValueError:
            return None
    else:
        return None
    return val if math.isfinite(val) else None


def hk_water_to_decimal(water: object) -> float | None:
    """Convert Source T Hong Kong net water to decimal odds (``1.0 + water``)."""
    val = _safe_float(water)
    if val is None or val <= _MIN_WATER:
        return None
    return 1.0 + val


def srct_ah_line_to_kernel(line: object) -> float | None:
    """Negate Source T AH line (``+1.0`` home gives 1) to kernel/JC (``-1.0``)."""
    val = _safe_float(line)
    if val is None:
        return None
    return -val if val != 0.0 else 0.0


def _valid_two_way_decimal(a_odds: float | None, b_odds: float | None) -> bool:
    if a_odds is None or b_odds is None:
        return False
    if a_odds <= _VALID_HAD_LINE_MIN or b_odds <= _VALID_HAD_LINE_MIN:
        return False
    overround = (1.0 / a_odds) + (1.0 / b_odds)
    return _MIN_OVERROUND <= overround <= _MAX_OVERROUND


def _ms_to_utc(ms: object) -> datetime | None:
    val = _safe_float(ms)
    if val is None:
        return None
    try:
        return datetime.fromtimestamp(val / _MS_PER_SECOND, tz=UTC)
    except (OSError, OverflowError, ValueError):
        return None


def _utc_to_ms(dt: datetime) -> int:
    aware = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return int(aware.timestamp() * _MS_PER_SECOND)


def _parse_iso_utc(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return (
            raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
        )
    text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (
        parsed.astimezone(UTC)
        if parsed.tzinfo is not None
        else parsed.replace(tzinfo=UTC)
    )


def _parse_beijing_naive_to_utc(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        text = str(raw).strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        return dt.astimezone(UTC)
    return dt.replace(tzinfo=_BEIJING).astimezone(UTC)


def _available_views(duck_con: DuckCon) -> set[str]:
    try:
        return {str(r[0]) for r in duck_con.execute("SHOW TABLES").fetchall()}
    except duckdb.Error:
        return set()


def _table_has_season(duck_con: DuckCon, table_name: str) -> bool:
    try:
        cols = {
            str(r[0]).lower()
            for r in duck_con.execute(f"DESCRIBE {table_name}").fetchall()
        }
        return "season" in cols
    except duckdb.Error:
        return False


def _table_season_filter_clause(
    duck_con: DuckCon, table_name: str, seasons: Sequence[str] | None
) -> tuple[str, list[object]]:
    season_list = sorted({str(s) for s in seasons if s}) if seasons else []
    if season_list and _table_has_season(duck_con, table_name):
        return "AND season IN (SELECT unnest(?))", [season_list]
    return "", []


def _season_filter_clause(
    duck_con: DuckCon, seasons: Sequence[str] | None
) -> tuple[str, list[object]]:
    return _table_season_filter_clause(duck_con, "odds_change_event", seasons)


def _merge_line_quotes(
    primary: Mapping[tuple[str, float], RawLineQuote],
    secondary: Mapping[tuple[str, float], RawLineQuote],
    *,
    prefer_secondary_on_tie: bool = False,
) -> dict[tuple[str, float], RawLineQuote]:
    merged = dict(primary)
    for k, v in secondary.items():
        prev = merged.get(k)
        is_fresher = prev is None or (
            v.observed_at >= prev.observed_at
            if prefer_secondary_on_tie
            else v.observed_at > prev.observed_at
        )
        if is_fresher:
            merged[k] = v
    return merged


def _load_oce_1x2_and_ah(
    duck_con: DuckCon,
    sid_list: list[str],
    cutoff_ms: int,
    q1x2_by_sid: dict[str, list[Raw1X2Quote]],
    qah_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]],
    qou_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]],
    *,
    seasons: Sequence[str] | None = None,
) -> None:
    season_clause, season_params = _season_filter_clause(duck_con, seasons)
    params: list[object] = [
        sid_list,
        cutoff_ms,
        cutoff_ms,
        *season_params,
        _VALID_HAD_LINE_MIN,
        _VALID_HAD_LINE_MIN,
        _VALID_HAD_LINE_MIN,
        _MIN_WATER,
        _MIN_WATER,
        _MIN_OVERROUND,
        _MAX_OVERROUND,
    ]
    rows = duck_con.execute(
        f"""
        SELECT sid, bookmaker_id, market,
               COALESCE(epoch_ms(published_at), epoch_ms(observed_at)) AS eff_ms,
               odds_home, odds_draw, odds_away,
               line, home_water, away_water
        FROM odds_change_event
        WHERE sid IN (SELECT unnest(?))
          AND market IN ('1x2', 'ah', 'ou')
          AND NOT {far_rows.FAR_EVENT_SQL}
          AND epoch_ms(observed_at) <= ?
          AND (published_at IS NULL OR epoch_ms(published_at) <= ?)
          {season_clause}
          AND (
              (
                  market = '1x2'
                  AND odds_home IS NOT NULL
                  AND odds_draw IS NOT NULL
                  AND odds_away IS NOT NULL
                  AND isfinite(CAST(odds_home AS DOUBLE))
                  AND isfinite(CAST(odds_draw AS DOUBLE))
                  AND isfinite(CAST(odds_away AS DOUBLE))
                  AND CAST(odds_home AS DOUBLE) > ?
                  AND CAST(odds_draw AS DOUBLE) > ?
                  AND CAST(odds_away AS DOUBLE) > ?
              )
              OR (
                  market IN ('ah', 'ou')
                  AND line IS NOT NULL
                  AND home_water IS NOT NULL
                  AND away_water IS NOT NULL
                  AND isfinite(CAST(line AS DOUBLE))
                  AND isfinite(CAST(home_water AS DOUBLE))
                  AND isfinite(CAST(away_water AS DOUBLE))
                  AND CAST(home_water AS DOUBLE) > ?
                  AND CAST(away_water AS DOUBLE) > ?
                  AND (
                      (1.0 / (1.0 + CAST(home_water AS DOUBLE)))
                      + (1.0 / (1.0 + CAST(away_water AS DOUBLE)))
                  ) BETWEEN ? AND ?
              )
          )
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY sid, market, bookmaker_id,
                CASE
                    WHEN market = 'ah' THEN round(
                        CASE
                            WHEN CAST(line AS DOUBLE) != 0.0
                            THEN -CAST(line AS DOUBLE)
                            ELSE 0.0
                        END,
                        4
                    )
                    WHEN market = 'ou' THEN round(CAST(line AS DOUBLE), 4)
                    ELSE 0.0
                END
            ORDER BY eff_ms DESC, source_order DESC
        ) = 1
        ORDER BY sid, market, bookmaker_id, eff_ms DESC, source_order DESC, line ASC
        """,  # noqa: S608 constant clauses only; values parameterized
        params,
    ).fetchall()
    seen_1x2: set[tuple[str, str]] = set()
    for row in rows:
        sid = str(row[0])
        book = str(row[1])
        market = str(row[2])
        eff_dt = _ms_to_utc(row[3])
        if eff_dt is None:
            continue
        if market == "1x2":
            key = (sid, book)
            if key in seen_1x2:
                continue
            oh, od, oa = _safe_float(row[4]), _safe_float(row[5]), _safe_float(row[6])
            if (
                oh is not None
                and od is not None
                and oa is not None
                and min(oh, od, oa) > _VALID_HAD_LINE_MIN
            ):
                seen_1x2.add(key)
                q1x2_by_sid.setdefault(sid, []).append(
                    Raw1X2Quote(book, oh, od, oa, eff_dt)
                )
        else:
            k_line = (
                srct_ah_line_to_kernel(row[7])
                if market == "ah"
                else _safe_float(row[7])
            )
            d_h = hk_water_to_decimal(row[8])
            d_a = hk_water_to_decimal(row[9])
            if (
                k_line is not None
                and d_h is not None
                and d_a is not None
                and _valid_two_way_decimal(d_h, d_a)
            ):
                b_key = (book, round(k_line, 4))
                target = qah_by_sid if market == "ah" else qou_by_sid
                bucket = target.setdefault(sid, {})
                if b_key not in bucket:
                    bucket[b_key] = RawLineQuote(book, k_line, d_h, d_a, eff_dt)


def _load_market_quotes_ah_ou(
    duck_con: DuckCon,
    sid_list: list[str],
    cutoff_ms: int,
    qah_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]],
    qou_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]],
    *,
    seasons: Sequence[str] | None = None,
) -> None:
    """Strictly read pre-cutoff ``latest_*`` or ``open_*``; NEVER ``close_*``."""
    season_clause, season_params = _table_season_filter_clause(
        duck_con, "market_quote", seasons
    )
    rows = duck_con.execute(
        f"""
        SELECT sid, market, bookmaker_id,
               epoch_ms(observed_at) AS obs_ms,
               epoch_ms(open_at) AS open_ms,
               COALESCE(latest_phase, 'pre') AS phase,
               latest_line, latest_home_water, latest_away_water,
               open_line, open_home_water, open_away_water
        FROM market_quote
        WHERE sid IN (SELECT unnest(?))
          AND market IN ('ah', 'ou')
          {season_clause}
          AND (
              (epoch_ms(observed_at) <= ? AND COALESCE(latest_phase, 'pre') != 'inplay')
              OR (open_at IS NOT NULL AND epoch_ms(open_at) <= ?)
          )
        ORDER BY sid, market, bookmaker_id, obs_ms DESC
        """,  # noqa: S608 constant clauses only; values parameterized
        [sid_list, *season_params, cutoff_ms, cutoff_ms],
    ).fetchall()
    for row in rows:
        sid = str(row[0])
        market = str(row[1])
        book = str(row[2])
        obs_ms = int(row[3]) if row[3] is not None else None
        open_ms = int(row[4]) if row[4] is not None else None
        phase = str(row[5])
        use_latest = obs_ms is not None and obs_ms <= cutoff_ms and phase != "inplay"
        if use_latest:
            eff_dt = _ms_to_utc(obs_ms)
            raw_line, raw_a, raw_b = row[6], row[7], row[8]
        elif open_ms is not None and open_ms <= cutoff_ms:
            eff_dt = _ms_to_utc(open_ms)
            raw_line, raw_a, raw_b = row[9], row[10], row[11]
        else:
            continue
        if eff_dt is None:
            continue
        k_line = (
            srct_ah_line_to_kernel(raw_line)
            if market == "ah"
            else _safe_float(raw_line)
        )
        d_a = hk_water_to_decimal(raw_a)
        d_b = hk_water_to_decimal(raw_b)
        if (
            k_line is None
            or d_a is None
            or d_b is None
            or not _valid_two_way_decimal(d_a, d_b)
        ):
            continue
        target = qah_by_sid if market == "ah" else qou_by_sid
        bucket = target.setdefault(sid, {})
        b_key = (book, round(k_line, 4))
        prev = bucket.get(b_key)
        if prev is None or eff_dt > prev.observed_at:
            bucket[b_key] = RawLineQuote(book, k_line, d_a, d_b, eff_dt)


def fetch_kernel_market_inputs_bulk(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    as_of_utc: datetime,
    seasons: Sequence[str] | None = None,
) -> dict[str, KernelMarketInputs]:
    """Batch-fetch strict-PIT 1X2/AH/OU quotes for multiple Source T sids."""
    if duck_con is None or not sids:
        return {}
    sid_list = sorted({str(s) for s in sids if s})
    if not sid_list:
        return {}
    views = _available_views(duck_con)
    cutoff_ms = _utc_to_ms(as_of_utc)
    q1x2_by_sid: dict[str, list[Raw1X2Quote]] = {}
    qah_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    qou_by_sid: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    if "odds_change_event" in views:
        _load_oce_1x2_and_ah(
            duck_con,
            sid_list,
            cutoff_ms,
            q1x2_by_sid,
            qah_by_sid,
            qou_by_sid,
            seasons=seasons,
        )
    if "market_quote" in views:
        _load_market_quotes_ah_ou(
            duck_con, sid_list, cutoff_ms, qah_by_sid, qou_by_sid, seasons=seasons
        )
    all_sids = set(q1x2_by_sid) | set(qah_by_sid) | set(qou_by_sid)
    return {
        sid: KernelMarketInputs(
            quotes_1x2=tuple(q1x2_by_sid.get(sid, ())),
            quotes_ah=tuple(qah_by_sid.get(sid, {}).values()),
            quotes_ou=tuple(qou_by_sid.get(sid, {}).values()),
        )
        for sid in all_sids
    }


def fetch_sharp_trajectories_bulk(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    as_of_utc: datetime,
    since_utc: datetime | None = None,
    seasons: Sequence[str] | None = None,
) -> dict[str, list[SharpTimelineTick]]:
    """Fetch pre-cutoff Pinnacle/Crown 1X2 Shin home prob & AH line ticks."""
    if duck_con is None or not sids:
        return {}
    views = _available_views(duck_con)
    if "odds_change_event" not in views:
        return {}
    sid_list = sorted({str(s) for s in sids if s})
    if not sid_list:
        return {}
    cutoff_ms = _utc_to_ms(as_of_utc)
    since_ms = _utc_to_ms(since_utc) if since_utc is not None else 0
    sharp_books = sorted(_SHARP_1X2_IDS | _SHARP_AH_IDS)
    season_clause, season_params = _season_filter_clause(duck_con, seasons)
    params: list[object] = [
        sid_list,
        sharp_books,
        cutoff_ms,
        cutoff_ms,
        since_ms,
        *season_params,
    ]
    rows = duck_con.execute(
        f"""
        SELECT sid, bookmaker_id, market,
               COALESCE(epoch_ms(published_at), epoch_ms(observed_at)) AS eff_ms,
               odds_home, odds_draw, odds_away, line
        FROM odds_change_event
        WHERE sid IN (SELECT unnest(?))
          AND market IN ('1x2', 'ah')
          AND lower(trim(CAST(bookmaker_id AS VARCHAR))) IN (SELECT unnest(?))
          AND NOT {far_rows.FAR_EVENT_SQL}
          AND epoch_ms(observed_at) <= ?
          AND (published_at IS NULL OR epoch_ms(published_at) <= ?)
          AND COALESCE(epoch_ms(published_at), epoch_ms(observed_at)) >= ?
          {season_clause}
        ORDER BY sid, eff_ms ASC, source_order ASC
        """,  # noqa: S608 constant clauses only; values parameterized
        params,
    ).fetchall()
    out: dict[str, list[SharpTimelineTick]] = {}
    for row in rows:
        sid = str(row[0])
        book = str(row[1]).strip().lower()
        market = str(row[2])
        eff_dt = _ms_to_utc(row[3])
        if eff_dt is None:
            continue
        if market == "1x2" and book in _SHARP_1X2_IDS:
            oh, od, oa = _safe_float(row[4]), _safe_float(row[5]), _safe_float(row[6])
            if oh and od and oa and min(oh, od, oa) > _VALID_HAD_LINE_MIN:
                probs = om.shin_implied((oh, od, oa))
                kind = "pinnacle_1x2" if book in _PINNACLE_1X2 else "crown_1x2"
                out.setdefault(sid, []).append(
                    SharpTimelineTick(
                        at=eff_dt,
                        kind=kind,
                        home_prob=round(float(probs[0]), 4),
                        draw_prob=round(float(probs[1]), 4),
                        away_prob=round(float(probs[2]), 4),
                    )
                )
        elif market == "ah" and book in _SHARP_AH_IDS:
            k_line = srct_ah_line_to_kernel(row[7])
            if k_line is not None:
                kind = "pinnacle_ah" if book in _PINNACLE_AH else "crown_ah"
                out.setdefault(sid, []).append(
                    SharpTimelineTick(at=eff_dt, kind=kind, ah_line=round(k_line, 2))
                )
    return out


def _append_team_half_sample(
    h1_list: list[float],
    h2_list: list[float],
    period: str,
    val: float | None,
    red_min: int,
) -> int:
    if val is None:
        return 0
    if period == "first_half" and len(h1_list) < _MAX_PRIOR_MATCHES:
        h1_list.append(val)
        return red_min
    if period == "second_half" and len(h2_list) < _MAX_PRIOR_MATCHES:
        h2_list.append(val)
    return 0


def _rolling_prior_half_npxg(
    duck_con: DuckCon,
    views: set[str],
    *,
    target_sid: str | None,
    home_names: Iterable[str],
    away_names: Iterable[str],
    kickoff_utc: datetime,
    as_of_utc: datetime,
) -> tuple[float | None, float | None, float | None, float | None, int, int]:
    """Compute rolling prior-match H1/H2 npxG & red minutes (zero target leak)."""
    if "srct_half_stats" not in views or "fixture_universe" not in views:
        return None, None, None, None, 0, 0
    names_h = {n.strip() for n in home_names if n and n.strip()}
    names_a = {n.strip() for n in away_names if n and n.strip()}
    all_names = sorted(names_h | names_a)
    if not all_names:
        return None, None, None, None, 0, 0
    rows = duck_con.execute(
        """
        SELECT h.sid, h.period, h.home_npxg, h.away_npxg,
               h.home_red_minutes, h.away_red_minutes, h.fetched_at,
               f.home, f.away,
               epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') AS ko_ms
        FROM srct_half_stats h
        JOIN fixture_universe f ON f.sid = h.sid
        WHERE h.period IN ('first_half', 'second_half')
          AND h.has_xg = TRUE
          AND (f.home IN (SELECT unnest(?)) OR f.away IN (SELECT unnest(?)))
          AND epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') < ?
        ORDER BY ko_ms DESC
        LIMIT 200
        """,
        [all_names, all_names, _utc_to_ms(kickoff_utc)],
    ).fetchall()

    h1_home: list[float] = []
    h2_home: list[float] = []
    h1_away: list[float] = []
    h2_away: list[float] = []
    red_home = 0
    red_away = 0
    for row in rows:
        if target_sid is not None and str(row[0]) == target_sid:
            continue
        fetched = _parse_iso_utc(row[6])
        if fetched is None or fetched > as_of_utc:
            continue
        period = str(row[1])
        hx, ax = _safe_float(row[2]), _safe_float(row[3])
        hr, ar = int(row[4] or 0), int(row[5] or 0)
        f_home, f_away = str(row[7] or "").strip(), str(row[8] or "").strip()
        if f_home in names_h or f_away in names_h:
            is_h = f_home in names_h
            red_home += _append_team_half_sample(
                h1_home, h2_home, period, hx if is_h else ax, hr if is_h else ar
            )
        if f_home in names_a or f_away in names_a:
            is_h = f_home in names_a
            red_away += _append_team_half_sample(
                h1_away, h2_away, period, hx if is_h else ax, hr if is_h else ar
            )

    def _mean(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 3) if xs else None

    return (
        _mean(h1_home),
        _mean(h2_home),
        _mean(h1_away),
        _mean(h2_away),
        red_home,
        red_away,
    )


def _route_side(
    home_l: list[LineupEntry],
    away_l: list[LineupEntry],
    side: object,
    entry: LineupEntry,
) -> None:
    tag = str(side).lower()
    if tag in ("home", "h"):
        home_l.append(entry)
    elif tag in ("away", "a", "guest"):
        away_l.append(entry)


def _read_lineups_srct(
    duck_con: DuckCon, sid: str, as_of_utc: datetime
) -> tuple[list[LineupEntry], list[LineupEntry]]:
    home_l: list[LineupEntry] = []
    away_l: list[LineupEntry] = []
    rows = duck_con.execute(
        "SELECT side, player_name, expected_value, is_starter, fetched_at "
        "FROM srct_lineups_deep WHERE sid = ?",
        [sid],
    ).fetchall()
    for side, name, val, is_starter, fetched_raw in rows:
        fetched = _parse_iso_utc(fetched_raw)
        if fetched is None or fetched > as_of_utc:
            continue
        _route_side(
            home_l,
            away_l,
            side,
            LineupEntry(
                name=str(name or ""),
                expected_value_eur=_safe_float(val),
                is_starter=bool(is_starter),
            ),
        )
    return home_l, away_l


def _read_lineups_fotmob(
    duck_con: DuckCon, sid: str, as_of_utc: datetime
) -> tuple[str, list[LineupEntry], list[LineupEntry]]:
    home_l: list[LineupEntry] = []
    away_l: list[LineupEntry] = []
    any_confirmed = False
    rows = duck_con.execute(
        "SELECT side, player_name, position, is_predicted, observed_at "
        "FROM fotmob_expected_lineups WHERE sid = ?",
        [sid],
    ).fetchall()
    for side, name, pos, is_pred, obs_raw in rows:
        obs = _parse_iso_utc(obs_raw)
        if obs is None or obs > as_of_utc:
            continue
        if not is_pred:
            any_confirmed = True
        _route_side(
            home_l,
            away_l,
            side,
            LineupEntry(
                name=str(name or ""),
                position=str(pos) if pos is not None else None,
                is_starter=True,
            ),
        )
    if not home_l and not away_l:
        return "pending_75m", home_l, away_l
    return ("confirmed" if any_confirmed else "expected"), home_l, away_l


def _read_injuries_rows(
    rows: Sequence[tuple[object, object, object, object]], as_of_utc: datetime
) -> list[str]:
    out: list[str] = []
    for side, name, reason, ts_raw in rows:
        ts = _parse_iso_utc(ts_raw)
        if ts is None or ts > as_of_utc:
            continue
        out.append(f"{side}:{name}" + (f" ({reason})" if reason else ""))
    return out


def _fetch_lineups_and_injuries(
    duck_con: DuckCon,
    views: set[str],
    *,
    sid: str | None,
    as_of_utc: datetime,
) -> tuple[str, tuple[LineupEntry, ...], tuple[LineupEntry, ...], tuple[str, ...]]:
    if sid is None:
        return "pending_75m", (), (), ()
    status = "pending_75m"
    home_l: list[LineupEntry] = []
    away_l: list[LineupEntry] = []
    if "srct_lineups_deep" in views:
        home_l, away_l = _read_lineups_srct(duck_con, sid, as_of_utc)
        if home_l or away_l:
            status = "confirmed"
    if status == "pending_75m" and "fotmob_expected_lineups" in views:
        status, home_l, away_l = _read_lineups_fotmob(duck_con, sid, as_of_utc)
    injuries: list[str] = []
    if "srct_injuries_deep" in views:
        rows = duck_con.execute(
            "SELECT side, player_name, reason, fetched_at "
            "FROM srct_injuries_deep WHERE sid = ?",
            [sid],
        ).fetchall()
        injuries = _read_injuries_rows(rows, as_of_utc)
    if not injuries and "fotmob_injuries" in views:
        rows = duck_con.execute(
            "SELECT side, player_name, reason, observed_at "
            "FROM fotmob_injuries WHERE sid = ?",
            [sid],
        ).fetchall()
        injuries = _read_injuries_rows(rows, as_of_utc)
    return status, tuple(home_l), tuple(away_l), tuple(injuries)


def _format_weather_row(
    stadium: object,
    temp: object,
    eff_rain: object,
    eff_wind: object,
    roof: object,
) -> tuple[str | None, float | None, float | None]:
    parts: list[str] = []
    if stadium:
        parts.append(str(stadium))
    temp_f = _safe_float(temp)
    if temp_f is not None:
        parts.append(f"{temp_f:.1f}°C")
    rain_f = _safe_float(eff_rain)
    if rain_f is not None and rain_f > 0.0:
        parts.append(f"降水{rain_f:.1f}mm")
    wind_f = _safe_float(eff_wind)
    if wind_f is not None and wind_f >= 25.0:  # noqa: PLR2004
        parts.append(f"阵风{wind_f:.0f}km/h")
    if str(roof or "") == "closed":
        parts.append("闭顶球场")
    return (" · ".join(parts) if parts else None), rain_f, wind_f


def _fetch_prematch_weather(
    duck_con: DuckCon,
    views: set[str],
    *,
    fixture_key: str,
    kickoff_utc: datetime,
    as_of_utc: datetime,
) -> tuple[str | None, float | None, float | None]:
    if "prematch_weather_forecast" not in views:
        return None, None, None
    cutoff = min(as_of_utc, kickoff_utc)
    rows = duck_con.execute(
        """
        SELECT stadium_name, temperature_c, effective_precipitation_mm,
               effective_wind_gusts_kmh, roof_type, forecast_issued_at,
               is_prematch_safe
        FROM prematch_weather_forecast
        WHERE fixture_key = ?
        """,
        [fixture_key],
    ).fetchall()
    best: tuple[datetime, str, float | None, float | None] | None = None
    for stadium, temp, eff_rain, eff_wind, roof, issued_raw, safe in rows:
        issued = _parse_iso_utc(issued_raw) if safe else None
        if issued is None or issued > cutoff:
            continue
        summary, rain_f, wind_f = _format_weather_row(
            stadium, temp, eff_rain, eff_wind, roof
        )
        if summary and (best is None or issued > best[0]):
            best = (issued, summary, rain_f, wind_f)
    return (best[1], best[2], best[3]) if best is not None else (None, None, None)


def fetch_deep_match_context(
    duck_con: DuckCon | None,
    *,
    sid: str | None,
    fixture_key: str,
    home_names: Iterable[str],
    away_names: Iterable[str],
    kickoff_utc: datetime,
    as_of_utc: datetime,
) -> DeepMatchContext:
    """Assemble strict-PIT deep context for one fixture research view."""
    if duck_con is None:
        return DeepMatchContext()
    views = _available_views(duck_con)
    h1_h, h2_h, h1_a, h2_a, red_h, red_a = _rolling_prior_half_npxg(
        duck_con,
        views,
        target_sid=sid,
        home_names=home_names,
        away_names=away_names,
        kickoff_utc=kickoff_utc,
        as_of_utc=as_of_utc,
    )
    status, home_l, away_l, injuries = _fetch_lineups_and_injuries(
        duck_con, views, sid=sid, as_of_utc=as_of_utc
    )
    weather_summary, eff_rain, eff_wind = _fetch_prematch_weather(
        duck_con,
        views,
        fixture_key=fixture_key,
        kickoff_utc=kickoff_utc,
        as_of_utc=as_of_utc,
    )
    return DeepMatchContext(
        home_h1_npxg=h1_h,
        home_h2_npxg=h2_h,
        away_h1_npxg=h1_a,
        away_h2_npxg=h2_a,
        home_red_minutes=red_h,
        away_red_minutes=red_a,
        lineup_value_drop_pct=None,
        lineup_status=status,
        home_lineup=home_l,
        away_lineup=away_l,
        injuries=injuries,
        weather_summary=weather_summary,
        effective_precipitation_mm=eff_rain,
        effective_wind_gusts_kmh=eff_wind,
    )


def _fetch_jc_pre_stop_quotes(
    duck_con: DuckCon,
    jc_ids: list[str],
    salestop_by_jc: dict[str, datetime],
) -> tuple[
    dict[str, tuple[float, float, float]],
    dict[str, tuple[float, tuple[float, float, float]]],
    set[str],
]:
    had_out: dict[str, tuple[float, float, float]] = {}
    hhad_out: dict[str, tuple[float, tuple[float, float, float]]] = {}
    hist_mids: set[str] = set()
    rows = duck_con.execute(
        """
        SELECT match_id, playtype, goal_line,
               epoch_ms(published_at) AS pub_ms,
               epoch_ms(observed_at) AS obs_ms,
               odds_h, odds_d, odds_a
        FROM jc_sp_change_event
        WHERE match_id IN (SELECT unnest(?))
          AND playtype IN ('had', 'hhad')
        ORDER BY match_id, playtype, pub_ms DESC, source_order DESC
        """,
        [jc_ids],
    ).fetchall()
    for mid_raw, playtype, gl_raw, pub_ms, obs_ms, oh, od, oa in rows:
        mid = str(mid_raw)
        stop_dt = salestop_by_jc.get(mid)
        if stop_dt is None:
            continue
        stop_ms = _utc_to_ms(stop_dt)
        if pub_ms is None or int(pub_ms) > stop_ms:
            continue
        h, d, a = _safe_float(oh), _safe_float(od), _safe_float(oa)
        if h is None or d is None or a is None or min(h, d, a) <= _VALID_HAD_LINE_MIN:
            continue
        is_hist = obs_ms is None or int(obs_ms) > stop_ms
        if str(playtype) == "had" and mid not in had_out:
            had_out[mid] = (h, d, a)
            if is_hist:
                hist_mids.add(mid)
        elif str(playtype) == "hhad" and mid not in hhad_out:
            gl = _safe_float(gl_raw)
            if gl is not None:
                hhad_out[mid] = (gl, (h, d, a))
                if is_hist:
                    hist_mids.add(mid)
    return had_out, hhad_out, hist_mids


def _load_fixture_meta_by_sid(
    duck_con: DuckCon, sid_list: list[str]
) -> dict[str, tuple[datetime, datetime, int, int]]:
    fx_rows = duck_con.execute(
        """
        SELECT sid, kickoff, home_goals, away_goals
        FROM fixture_universe
        WHERE sid IN (SELECT unnest(?))
          AND kickoff IS NOT NULL
          AND home_goals IS NOT NULL
          AND away_goals IS NOT NULL
        """,
        [sid_list],
    ).fetchall()
    fx_by_sid: dict[str, tuple[datetime, datetime, int, int]] = {}
    for sid_raw, ko_raw, hg, ag in fx_rows:
        ko_utc = _parse_beijing_naive_to_utc(ko_raw)
        if ko_utc is None:
            continue
        stop_ms = sale_clock.sale_stop_ms(int(ko_utc.timestamp() * _MS_PER_SECOND))
        stop_utc = datetime.fromtimestamp(stop_ms / _MS_PER_SECOND, tz=UTC)
        fx_by_sid[str(sid_raw)] = (ko_utc, stop_utc, int(hg), int(ag))
    return fx_by_sid


def _load_oce_rows_by_cut(
    duck_con: DuckCon,
    sid_list: list[str],
    stop_ms_list: list[int],
) -> tuple[
    dict[
        str,
        tuple[
            list[Raw1X2Quote],
            dict[tuple[str, float], RawLineQuote],
            dict[tuple[str, float], RawLineQuote],
        ],
    ],
    set[str],
]:
    rows = duck_con.execute(
        f"""
        SELECT e.sid, e.bookmaker_id, e.market,
               COALESCE(epoch_ms(e.published_at), epoch_ms(e.observed_at)) AS eff_ms,
               epoch_ms(e.observed_at) AS obs_ms,
               cut.stop_ms,
               e.odds_home, e.odds_draw, e.odds_away,
               e.line, e.home_water, e.away_water
        FROM odds_change_event e
        JOIN (SELECT unnest(?) AS sid, unnest(?) AS stop_ms) cut ON cut.sid = e.sid
        WHERE e.market IN ('1x2', 'ah', 'ou')
          AND NOT {far_rows.FAR_EVENT_SQL}
          AND (
              (e.published_at IS NOT NULL AND epoch_ms(e.published_at) <= cut.stop_ms)
              OR (e.published_at IS NULL AND epoch_ms(e.observed_at) <= cut.stop_ms)
          )
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY e.sid, e.market, e.bookmaker_id,
                         CASE WHEN e.market IN ('ah', 'ou') THEN e.line ELSE NULL END
            ORDER BY eff_ms DESC, e.source_order DESC
        ) = 1
        """,  # noqa: S608 constant FAR_EVENT_SQL fragment
        [sid_list, stop_ms_list],
    ).fetchall()
    q1x2: dict[str, list[Raw1X2Quote]] = {}
    qah: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    qou: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    hist_sids: set[str] = set()
    for row in rows:
        sid, book, market = str(row[0]), str(row[1]), str(row[2])
        eff_dt = _ms_to_utc(row[3])
        if eff_dt is None:
            continue
        obs_ms = int(row[4]) if row[4] is not None else None
        stop_ms = int(row[5])
        is_hist = obs_ms is None or obs_ms > stop_ms
        if market == "1x2":
            oh, od, oa = _safe_float(row[6]), _safe_float(row[7]), _safe_float(row[8])
            if (
                oh is not None
                and od is not None
                and oa is not None
                and min(oh, od, oa) > _VALID_HAD_LINE_MIN
            ):
                q1x2.setdefault(sid, []).append(Raw1X2Quote(book, oh, od, oa, eff_dt))
                if is_hist:
                    hist_sids.add(sid)
        else:
            k_line = (
                srct_ah_line_to_kernel(row[9])
                if market == "ah"
                else _safe_float(row[9])
            )
            d_h, d_a = hk_water_to_decimal(row[10]), hk_water_to_decimal(row[11])
            if (
                k_line is not None
                and d_h is not None
                and d_a is not None
                and _valid_two_way_decimal(d_h, d_a)
            ):
                target = qah if market == "ah" else qou
                target.setdefault(sid, {})[(book, round(k_line, 4))] = RawLineQuote(
                    book, k_line, d_h, d_a, eff_dt
                )
                if is_hist:
                    hist_sids.add(sid)
    all_sids = set(q1x2) | set(qah) | set(qou)
    return (
        {
            sid: (q1x2.get(sid, []), qah.get(sid, {}), qou.get(sid, {}))
            for sid in all_sids
        },
        hist_sids,
    )


def _load_mq_rows_by_cut(
    duck_con: DuckCon,
    sid_list: list[str],
    stop_ms_list: list[int],
) -> tuple[
    dict[str, dict[tuple[str, float], RawLineQuote]],
    dict[str, dict[tuple[str, float], RawLineQuote]],
]:
    rows = duck_con.execute(
        """
        SELECT mq.sid, mq.market, mq.bookmaker_id,
               epoch_ms(mq.observed_at) AS obs_ms,
               epoch_ms(mq.open_at) AS open_ms,
               COALESCE(mq.latest_phase, 'pre') AS phase,
               mq.latest_line, mq.latest_home_water, mq.latest_away_water,
               mq.open_line, mq.open_home_water, mq.open_away_water,
               cut.stop_ms
        FROM market_quote mq
        JOIN (SELECT unnest(?) AS sid, unnest(?) AS stop_ms) cut ON cut.sid = mq.sid
        WHERE mq.market IN ('ah', 'ou')
          AND (
              (epoch_ms(mq.observed_at) <= cut.stop_ms
               AND COALESCE(mq.latest_phase, 'pre') != 'inplay')
              OR (mq.open_at IS NOT NULL AND epoch_ms(mq.open_at) <= cut.stop_ms)
          )
        ORDER BY mq.sid, mq.market, mq.bookmaker_id, obs_ms DESC
        """,
        [sid_list, stop_ms_list],
    ).fetchall()
    qah: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    qou: dict[str, dict[tuple[str, float], RawLineQuote]] = {}
    for row in rows:
        sid, market, book = str(row[0]), str(row[1]), str(row[2])
        obs_ms = int(row[3]) if row[3] is not None else None
        open_ms = int(row[4]) if row[4] is not None else None
        phase = str(row[5])
        stop_ms = int(row[12])
        use_latest = obs_ms is not None and obs_ms <= stop_ms and phase != "inplay"
        if use_latest:
            eff_dt = _ms_to_utc(obs_ms)
            raw_line, raw_a, raw_b = row[6], row[7], row[8]
        elif open_ms is not None and open_ms <= stop_ms:
            eff_dt = _ms_to_utc(open_ms)
            raw_line, raw_a, raw_b = row[9], row[10], row[11]
        else:
            continue
        if eff_dt is None:
            continue
        k_line = (
            srct_ah_line_to_kernel(raw_line)
            if market == "ah"
            else _safe_float(raw_line)
        )
        d_a, d_b = hk_water_to_decimal(raw_a), hk_water_to_decimal(raw_b)
        if (
            k_line is None
            or d_a is None
            or d_b is None
            or not _valid_two_way_decimal(d_a, d_b)
        ):
            continue
        target = qah if market == "ah" else qou
        bucket = target.setdefault(sid, {})
        b_key = (book, round(k_line, 4))
        prev = bucket.get(b_key)
        if prev is None or eff_dt > prev.observed_at:
            bucket[b_key] = RawLineQuote(book, k_line, d_a, d_b, eff_dt)
    return qah, qou


def fetch_lineup_confirmed_sids_bulk(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    as_of_utc: datetime,
) -> set[str]:
    """Return subset of ``sids`` with confirmed pre-cutoff lineups."""
    if duck_con is None or not sids:
        return set()
    sid_list = sorted({str(s) for s in sids if s})
    if not sid_list:
        return set()
    views = _available_views(duck_con)
    confirmed: set[str] = set()
    if "srct_lineups_deep" in views:
        rows = duck_con.execute(
            "SELECT sid, fetched_at FROM srct_lineups_deep "
            "WHERE sid IN (SELECT unnest(?))",
            [sid_list],
        ).fetchall()
        for sid_raw, fetched_raw in rows:
            ts = _parse_iso_utc(fetched_raw)
            if ts is not None and ts <= as_of_utc:
                confirmed.add(str(sid_raw))
    if "fotmob_expected_lineups" in views:
        rows = duck_con.execute(
            "SELECT sid, observed_at FROM fotmob_expected_lineups "
            "WHERE sid IN (SELECT unnest(?)) AND NOT is_predicted",
            [sid_list],
        ).fetchall()
        for sid_raw, obs_raw in rows:
            ts = _parse_iso_utc(obs_raw)
            if ts is not None and ts <= as_of_utc:
                confirmed.add(str(sid_raw))
    return confirmed


def fetch_sealed_confirmation_inputs(
    duck_con: DuckCon | None,
    *,
    jc_to_sid: Mapping[str, str],
    swapped_jc_ids: AbstractSet[str] = frozenset(),
    limit: int | None = None,
) -> list[SealedConfirmationMatch]:
    """Load finished matches strictly sliced at pre-``SaleStop`` in bulk SQL."""
    if duck_con is None or not jc_to_sid:
        return []
    views = _available_views(duck_con)
    if not {"fixture_universe", "jc_sp_change_event"}.issubset(views):
        return []
    clean_pairs = [
        (mid, sid)
        for mid, sid in sorted(jc_to_sid.items())
        if mid not in swapped_jc_ids and sid
    ]
    if limit is not None and limit > 0:
        clean_pairs = clean_pairs[:limit]
    if not clean_pairs:
        return []
    fx_by_sid = _load_fixture_meta_by_sid(
        duck_con, sorted({sid for _, sid in clean_pairs})
    )
    active_pairs = [(mid, sid) for mid, sid in clean_pairs if sid in fx_by_sid]
    if not active_pairs:
        return []
    salestop_by_jc = {mid: fx_by_sid[sid][1] for mid, sid in active_pairs}
    had_by_jc, hhad_by_jc, hist_mids = _fetch_jc_pre_stop_quotes(
        duck_con, [m for m, _ in active_pairs], salestop_by_jc
    )
    # Vectorized per-sid SaleStop cut (2 bulk scans instead of N scans).
    cut_by_sid: dict[str, int] = {}
    for _mid, sid in active_pairs:
        stop_ms = _utc_to_ms(fx_by_sid[sid][1])
        prev_ms = cut_by_sid.get(sid)
        cut_by_sid[sid] = stop_ms if prev_ms is None else min(prev_ms, stop_ms)
    cut_sids = sorted(cut_by_sid)
    cut_stops = [cut_by_sid[s] for s in cut_sids]

    oce_by_sid, hist_sids = (
        _load_oce_rows_by_cut(duck_con, cut_sids, cut_stops)
        if "odds_change_event" in views
        else ({}, set())
    )
    mq_ah_by_sid, mq_ou_by_sid = (
        _load_mq_rows_by_cut(duck_con, cut_sids, cut_stops)
        if "market_quote" in views
        else ({}, {})
    )

    out: list[SealedConfirmationMatch] = []
    for mid, sid in active_pairs:
        ko_utc, stop_utc, hg, ag = fx_by_sid[sid]
        q1x2, oce_ah, oce_ou = oce_by_sid.get(sid, ([], {}, {}))
        merged_ah = _merge_line_quotes(
            oce_ah, mq_ah_by_sid.get(sid, {}), prefer_secondary_on_tie=False
        )
        merged_ou = _merge_line_quotes(
            mq_ou_by_sid.get(sid, {}), oce_ou, prefer_secondary_on_tie=True
        )
        market_inputs = KernelMarketInputs(
            quotes_1x2=tuple(q1x2),
            quotes_ah=tuple(merged_ah.values()),
            quotes_ou=tuple(merged_ou.values()),
        )
        hhad_pair = hhad_by_jc.get(mid)
        provenance = (
            "historical_published_cut"
            if (mid in hist_mids or sid in hist_sids)
            else "live_observed_pit"
        )
        out.append(
            SealedConfirmationMatch(
                jc_match_id=mid,
                sid=sid,
                season_year=ko_utc.year,
                kickoff_utc=ko_utc,
                salestop_utc=stop_utc,
                home_goals=hg,
                away_goals=ag,
                market_inputs=market_inputs,
                jc_had_odds=had_by_jc.get(mid),
                jc_hhad_goal_line=hhad_pair[0] if hhad_pair is not None else None,
                jc_hhad_odds=hhad_pair[1] if hhad_pair is not None else None,
                pit_provenance=provenance,
            )
        )
    return out


__all__ = [
    "DeepMatchContext",
    "KernelMarketInputs",
    "LineupEntry",
    "Raw1X2Quote",
    "RawLineQuote",
    "SealedConfirmationMatch",
    "SharpTimelineTick",
    "fetch_deep_match_context",
    "fetch_kernel_market_inputs_bulk",
    "fetch_lineup_confirmed_sids_bulk",
    "fetch_sealed_confirmation_inputs",
    "fetch_sharp_trajectories_bulk",
    "hk_water_to_decimal",
    "srct_ah_line_to_kernel",
]
