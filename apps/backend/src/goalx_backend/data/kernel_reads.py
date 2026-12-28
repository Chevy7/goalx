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
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

import duckdb

from goalx_backend import odds_math as om
from goalx_backend.data import decision_supply, far_rows, pit, sale_clock
from goalx_backend.data.pit import EvidenceGrade

DuckCon = duckdb.DuckDBPyConnection

_BEIJING = timezone(timedelta(hours=8))
_MIN_WATER = 0.01
_HALVES = 2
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
    source_published_at: datetime | None = None


@dataclass(frozen=True)
class RawLineQuote:
    """Single two-way AH/OU quote in kernel sign convention and decimal odds."""

    bookmaker_id: str
    line: float
    side_a_odds: float
    side_b_odds: float
    observed_at: datetime
    source_published_at: datetime | None = None


@dataclass(frozen=True)
class KernelMarketInputs:
    """Strict-PIT multi-market quotes assembled for one Source T ``sid``."""

    quotes_1x2: tuple[Raw1X2Quote, ...] = ()
    quotes_ah: tuple[RawLineQuote, ...] = ()
    quotes_ou: tuple[RawLineQuote, ...] = ()
    evidence_grade: EvidenceGrade = EvidenceGrade.QUARANTINED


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
    home_red_minutes: int | None = None
    away_red_minutes: int | None = None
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
    evidence_grade: EvidenceGrade = EvidenceGrade.QUARANTINED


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


@dataclass(slots=True)
class _Collected:
    one: list[Raw1X2Quote] = field(default_factory=list)
    ah: dict[tuple[str, float], RawLineQuote] = field(default_factory=dict)
    ou: dict[tuple[str, float], RawLineQuote] = field(default_factory=dict)

    def add_line(
        self,
        book: str,
        market: str,
        prices: Sequence[object],
        at: datetime,
        source_at: datetime | None,
    ) -> None:
        raw_line, h, a = prices
        line = (
            srct_ah_line_to_kernel(raw_line)
            if market == "ah"
            else _safe_float(raw_line)
        )
        side_a, side_b = hk_water_to_decimal(h), hk_water_to_decimal(a)
        if (
            line is None
            or side_a is None
            or side_b is None
            or not _valid_two_way_decimal(side_a, side_b)
        ):
            return
        bucket = self.ah if market == "ah" else self.ou
        key = (book, round(line, 4))
        previous = bucket.get(key)
        if previous is None or at > previous.observed_at:
            bucket[key] = RawLineQuote(book, line, side_a, side_b, at, source_at)


def _load_oce_1x2_and_ah(
    duck_con: DuckCon,
    cuts: Mapping[str, datetime],
    result: dict[str, _Collected],
    grade: EvidenceGrade,
    seasons: Sequence[str] | None,
) -> None:
    season_clause, season_params = _season_filter_clause(duck_con, seasons)
    eligible = pit.cutoff_sql(duck_con, "odds_change_event", grade)
    params: list[object] = [
        list(cuts),
        list(cuts.values()),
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
               line, home_water, away_water, observed_at, published_at
        FROM odds_change_event p
        JOIN (SELECT unnest(?) AS event_id, unnest(?) AS t) cut ON p.sid = cut.event_id
        WHERE market IN ('1x2', 'ah', 'ou')
          AND NOT {far_rows.FAR_EVENT_SQL}
          AND {eligible}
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
            ORDER BY eff_ms DESC, observed_at DESC, source_order DESC
        ) = 1
        ORDER BY sid, market, bookmaker_id, eff_ms DESC, source_order DESC, line ASC
        """,  # noqa: S608 constant clauses only; values parameterized
        params,
    ).fetchall()
    for row in rows:
        sid, book, market = str(row[0]), str(row[1]), str(row[2])
        source = pit.utc_time(row[11])
        at = source if grade == EvidenceGrade.SOURCE else pit.utc_time(row[10])
        if at is None:
            continue
        target = result.setdefault(sid, _Collected())
        if market == "1x2":
            target.one.append(
                Raw1X2Quote(
                    book, float(row[4]), float(row[5]), float(row[6]), at, source
                )
            )
        else:
            target.add_line(book, market, row[7:10], at, source)


def _load_market_quotes_ah_ou(
    duck_con: DuckCon,
    cuts: Mapping[str, datetime],
    result: dict[str, _Collected],
    grade: EvidenceGrade,
    seasons: Sequence[str] | None,
) -> None:
    """In B only open_* has a certified source time. A needs the actual page."""
    season_clause, season_params = _table_season_filter_clause(
        duck_con, "market_quote", seasons
    )
    eligible = pit.cutoff_sql(duck_con, "market_quote", grade)
    rows = duck_con.execute(
        f"""
        SELECT sid, market, bookmaker_id, observed_at, open_at, latest_phase,
               latest_line, latest_home_water, latest_away_water,
               open_line, open_home_water, open_away_water
        FROM market_quote p
        JOIN (SELECT unnest(?) AS event_id, unnest(?) AS t) cut ON p.sid = cut.event_id
        WHERE market IN ('ah', 'ou') AND {eligible}
          {season_clause}
        ORDER BY sid, market, bookmaker_id, observed_at DESC, open_at DESC
        """,  # noqa: S608 fixed predicates, parameterized cutoffs
        [list(cuts), list(cuts.values()), *season_params],
    ).fetchall()
    for row in rows:
        sid, market, book = str(row[0]), str(row[1]), str(row[2])
        research = grade == EvidenceGrade.SOURCE
        if not research and row[5] != "pre":
            continue
        at = pit.utc_time(row[4] if research else row[3])
        if at is not None:
            result.setdefault(sid, _Collected()).add_line(
                book,
                market,
                row[9:12] if research else row[6:9],
                at,
                at if research else None,
            )


def _markets_at(
    duck_con: DuckCon,
    cuts: Mapping[str, datetime],
    grade: EvidenceGrade,
    seasons: Sequence[str] | None = None,
) -> dict[str, KernelMarketInputs]:
    if any(pit.utc_time(t) is None for t in cuts.values()):
        raise ValueError("aware decision cutoffs required")
    views = _available_views(duck_con)
    result: dict[str, _Collected] = {}
    if "odds_change_event" in views:
        _load_oce_1x2_and_ah(duck_con, cuts, result, grade, seasons)
    if "market_quote" in views:
        _load_market_quotes_ah_ou(duck_con, cuts, result, grade, seasons)
    return {
        sid: KernelMarketInputs(
            tuple(v.one), tuple(v.ah.values()), tuple(v.ou.values()), grade
        )
        for sid, v in result.items()
        if v.one or v.ah or v.ou
    }


def fetch_kernel_market_inputs_bulk(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    as_of_utc: datetime,
    seasons: Sequence[str] | None = None,
    cutoff_by_sid: Mapping[str, datetime] | None = None,
    evidence_grade: EvidenceGrade = EvidenceGrade.STRICT,
) -> dict[str, KernelMarketInputs]:
    """Latest eligible per-line quotes on the declared clock, prior to any top-k."""
    cuts = {
        sid: min(as_of_utc, (cutoff_by_sid or {}).get(sid, as_of_utc))
        for sid in sorted(set(filter(None, sids)))
    }
    if duck_con is None or not cuts:
        return {}
    return _markets_at(duck_con, cuts, evidence_grade, seasons)


def decision_market_inputs(
    conn: sqlite3.Connection, cuts: dict[int, datetime]
) -> dict[int, KernelMarketInputs]:
    """Read current intraday quotes without splicing older prices."""
    return from_pages(decision_supply.latest(conn, cuts))


def from_pages(
    receipts: dict[int, dict[decision_supply.Market, decision_supply.Page]],
) -> dict[int, KernelMarketInputs]:
    """Reuse exactly the source versions used by the decision reader."""
    result: dict[int, KernelMarketInputs] = {}
    for fid, pages in receipts.items():
        collected = _Collected()
        for market, page in pages.items():
            for price in page.prices:
                if market == "1x2":
                    collected.one.append(
                        Raw1X2Quote(
                            price.bookmaker, *price.values, page.received, price.moved
                        )
                    )
                else:
                    collected.add_line(
                        price.bookmaker,
                        market,
                        price.values,
                        page.received,
                        price.moved,
                    )
        result[fid] = KernelMarketInputs(
            tuple(collected.one),
            tuple(collected.ah.values()),
            tuple(collected.ou.values()),
            EvidenceGrade.STRICT,
        )
    return result


def fetch_sharp_trajectories_bulk(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    as_of_utc: datetime,
    since_utc: datetime | None = None,
    cutoff_by_sid: Mapping[str, datetime] | None = None,
    seasons: Sequence[str] | None = None,
) -> dict[str, list[SharpTimelineTick]]:
    """Fetch pre-cutoff Pinnacle/Crown 1X2 Shin home prob & AH line ticks."""
    if duck_con is None or not sids or pit.utc_time(as_of_utc) is None:
        return {}
    if "odds_change_event" not in _available_views(duck_con):
        return {}
    sid_list = sorted({str(s) for s in sids if s})
    if not sid_list:
        return {}
    eligible = pit.cutoff_sql(duck_con, "odds_change_event", EvidenceGrade.STRICT)
    since_ms = _utc_to_ms(since_utc) if since_utc is not None else 0
    sharp_books = sorted(_SHARP_1X2_IDS | _SHARP_AH_IDS)
    season_clause, season_params = _season_filter_clause(duck_con, seasons)
    params: list[object] = [
        sid_list,
        [min(as_of_utc, (cutoff_by_sid or {}).get(sid, as_of_utc)) for sid in sid_list],
        sharp_books,
        since_ms,
        *season_params,
    ]
    rows = duck_con.execute(
        f"""
        SELECT sid, bookmaker_id, market,
               COALESCE(epoch_ms(published_at), epoch_ms(observed_at)) AS eff_ms,
               odds_home, odds_draw, odds_away, line
        FROM odds_change_event p
        JOIN (SELECT unnest(?) AS event_id, unnest(?) AS t) cut ON p.sid = cut.event_id
        WHERE market IN ('1x2', 'ah')
          AND lower(trim(CAST(bookmaker_id AS VARCHAR))) IN (SELECT unnest(?))
          AND NOT {far_rows.FAR_EVENT_SQL}
          AND {eligible}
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
    red_min: int | None,
    red: list[int | None],
) -> None:
    values = h1_list if period == "first_half" else h2_list
    if val is not None and len(values) < _MAX_PRIOR_MATCHES:
        values.append(val)
        red.append(red_min)


def _red_total(values: list[int | None]) -> int | None:
    if not values or None in values:
        return None
    return sum(x for x in values if x is not None)


def _rolling_prior_half_npxg(
    duck_con: DuckCon,
    views: set[str],
    *,
    target_sid: str | None,
    home_names: Iterable[str],
    away_names: Iterable[str],
    kickoff_utc: datetime,
    as_of_utc: datetime,
) -> tuple[
    float | None, float | None, float | None, float | None, int | None, int | None
]:
    """Compute rolling prior-match H1/H2 npxG & red minutes (zero target leak)."""
    if "srct_half_stats" not in views or "fixture_universe" not in views:
        return None, None, None, None, None, None
    names_h = {n.strip() for n in home_names if n and n.strip()}
    names_a = {n.strip() for n in away_names if n and n.strip()}
    all_names = sorted(names_h | names_a)
    if not all_names:
        return None, None, None, None, None, None
    rows = duck_con.execute(
        """
        SELECT h.sid, h.period, h.home_npxg, h.away_npxg,
               h.home_red_minutes, h.away_red_minutes, h.fetched_at,
               f.home, f.away,
               epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') AS ko_ms,
               count(distinct h.period) filter (h.period!='full')
                 over(partition by h.sid, try_cast(h.fetched_at AS TIMESTAMPTZ))
        FROM srct_half_stats h
        JOIN fixture_universe f ON f.sid = h.sid
        WHERE h.period IN ('first_half', 'second_half','full')
          AND (f.home IN (SELECT unnest(?)) OR f.away IN (SELECT unnest(?)))
          AND epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') < ?
          AND try_cast(h.fetched_at AS TIMESTAMPTZ) <= ?
        QUALIFY dense_rank() OVER (PARTITION BY h.sid
             ORDER BY try_cast(h.fetched_at AS TIMESTAMPTZ) DESC)=1
            AND count(*) OVER (PARTITION BY h.sid,h.period,
             try_cast(h.fetched_at AS TIMESTAMPTZ))=1
            AND h.period != 'full' AND h.has_xg = TRUE
        ORDER BY ko_ms DESC, h.sid, h.period
        LIMIT 200
        """,
        [all_names, all_names, _utc_to_ms(min(kickoff_utc, as_of_utc)), as_of_utc],
    ).fetchall()

    h1_home: list[float] = []
    h2_home: list[float] = []
    h1_away: list[float] = []
    h2_away: list[float] = []
    red_home: list[int | None] = []
    red_away: list[int | None] = []
    for row in rows:
        if target_sid is not None and str(row[0]) == target_sid:
            continue
        fetched = _parse_iso_utc(row[6])
        if fetched is None or fetched > as_of_utc:
            continue
        period = str(row[1])
        hx, ax = _safe_float(row[2]), _safe_float(row[3])
        hr, ar = (row[4], row[5]) if row[10] == _HALVES else (None, None)
        f_home, f_away = str(row[7] or "").strip(), str(row[8] or "").strip()
        if f_home in names_h or f_away in names_h:
            is_h = f_home in names_h
            _append_team_half_sample(
                h1_home,
                h2_home,
                period,
                hx if is_h else ax,
                hr if is_h else ar,
                red_home,
            )
        if f_home in names_a or f_away in names_a:
            is_h = f_home in names_a
            _append_team_half_sample(
                h1_away,
                h2_away,
                period,
                hx if is_h else ax,
                hr if is_h else ar,
                red_away,
            )

    def _mean(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 3) if xs else None

    return (
        _mean(h1_home),
        _mean(h2_home),
        _mean(h1_away),
        _mean(h2_away),
        _red_total(red_home),
        _red_total(red_away),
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
    duck_con: DuckCon, cuts: Mapping[str, datetime], grade: EvidenceGrade
) -> tuple[
    dict[str, tuple[float, float, float]],
    dict[str, tuple[float, tuple[float, float, float]]],
]:
    had_out: dict[str, tuple[float, float, float]] = {}
    hhad_out: dict[str, tuple[float, tuple[float, float, float]]] = {}
    eligible = pit.cutoff_sql(duck_con, "jc_sp_change_event", grade)
    rows = duck_con.execute(
        f"""
        SELECT match_id, playtype, goal_line, odds_h, odds_d, odds_a
        FROM jc_sp_change_event p
        JOIN (SELECT unnest(?) AS event_id, unnest(?) AS t) cut ON match_id=cut.event_id
        WHERE playtype IN ('had','hhad') AND {eligible}
        QUALIFY row_number() OVER (
            PARTITION BY match_id,playtype
            ORDER BY published_at DESC NULLS LAST, observed_at DESC, source_order DESC
        )=1
        """,  # noqa: S608 fixed predicate, values parameterized
        [list(cuts), list(cuts.values())],
    ).fetchall()
    for mid_raw, playtype, gl_raw, oh, od, oa in rows:
        mid = str(mid_raw)
        h, d, a = _safe_float(oh), _safe_float(od), _safe_float(oa)
        if h is None or d is None or a is None or min(h, d, a) <= _VALID_HAD_LINE_MIN:
            continue
        if playtype == "had":
            had_out[mid] = (h, d, a)
        elif (gl := _safe_float(gl_raw)) is not None and gl.is_integer():
            hhad_out[mid] = (gl, (h, d, a))
    return had_out, hhad_out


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
    evidence_grade: EvidenceGrade = EvidenceGrade.STRICT,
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
    if not clean_pairs:
        return []
    fx_by_sid = _load_fixture_meta_by_sid(
        duck_con, sorted({sid for _, sid in clean_pairs})
    )
    active_pairs = [(mid, sid) for mid, sid in clean_pairs if sid in fx_by_sid]
    if not active_pairs:
        return []
    salestop_by_jc = {mid: fx_by_sid[sid][1] for mid, sid in active_pairs}
    had_by_jc, hhad_by_jc = _fetch_jc_pre_stop_quotes(
        duck_con, salestop_by_jc, evidence_grade
    )
    markets = _markets_at(
        duck_con, {sid: fx_by_sid[sid][1] for _, sid in active_pairs}, evidence_grade
    )
    out: list[SealedConfirmationMatch] = []
    for mid, sid in active_pairs:
        ko_utc, stop_utc, hg, ag = fx_by_sid[sid]
        market_inputs = markets.get(sid)
        hhad_pair = hhad_by_jc.get(mid)
        if market_inputs is None or (hhad_pair is None and mid not in had_by_jc):
            continue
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
                evidence_grade=evidence_grade,
            )
        )
    return out[:limit] if limit is not None and limit > 0 else out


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


@dataclass(frozen=True)
class DeepProcess:
    day: str
    home: str
    away: str
    home_npxg: float
    away_npxg: float
    home_xgot: float | None
    away_xgot: float | None
    origin: str


def read_deep_process(con: DuckCon, league: str, at: datetime) -> list[DeepProcess]:
    """Read current v3. Fetch time alone cannot prove historical publication."""
    if not {"fixture_universe", "srct_half_stats"} <= _available_views(con):
        return []
    try:
        rows = con.execute(
            """
            WITH versions AS (
              SELECT (f.kickoff AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'UTC' AS ko,
                     f.home,f.away,h.*,try_cast(h.fetched_at AS TIMESTAMPTZ) AS seen
              FROM srct_half_stats h JOIN fixture_universe f ON h.sid=f.sid
              WHERE h.period='full' AND f.league=? AND seen<=?
              QUALIFY dense_rank() over(partition by h.sid
                 order by try_cast(h.fetched_at AS TIMESTAMPTZ) desc)=1
                 AND count(*) over(partition by h.sid,
                  try_cast(h.fetched_at AS TIMESTAMPTZ))=1
            )
            SELECT cast(ko as date),home,away,home_npxg,away_npxg,home_xgot,away_xgot,
                   home_npxg_source,away_npxg_source
            FROM versions
            WHERE timestamp_provenance='raw_artifacts'
              AND seen >= (ko AT TIME ZONE 'UTC') + interval '90 minutes'
              AND NOT half_sum_mismatch AND NOT npxg_clamped
              AND home_npxg_source IN ('native','estimated')
              AND away_npxg_source IN ('native','estimated')
            QUALIFY count(*) over(partition by cast(ko as date),home,away)=1
            ORDER BY ko,home,away
        """,
            [league, at],
        ).fetchall()
    except duckdb.BinderException:  # An older schema is insufficient provenance.
        return []
    data = []
    for day, h, a, hx, ax, hot, aot, hs, asrc in rows:
        if (
            hx is None
            or ax is None
            or any(
                v is not None and (v < 0 or not math.isfinite(v))
                for v in (hx, ax, hot, aot)
            )
        ):
            continue
        data.append(
            DeepProcess(
                str(day),
                str(h),
                str(a),
                hx,
                ax,
                hot,
                aot,
                hs if hs == asrc else "mixed",
            )
        )
    return data
