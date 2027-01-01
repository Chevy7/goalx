"""
Zero-network, strictly PIT endogenous pre-match features (Ticket 06 / Ex-A6).

Derives two orthogonal feature families strictly from locally archived Silver
views (``fixture_universe`` union ``apac_fixture_universe``, ``srct_analysis_deep``,
``srct_half_stats``, ``srct_match_events``, ``srct_day_halftime``) and a pure
venue coordinate dictionary:

1. **Referee Discipline Profile** — Empirical Bayes shrunk penalties/match and
   red-cards/match for the assigned referee in the target competition, counting
   only completed matches satisfying ``kickoff_utc + 120m <= target_kickoff_utc``.
   When the target referee is unknown/empty or no competition prior exists,
   returns ``None`` (never fills ``0.0``).
2. **Away Travel Distance & Rest Differential** — great-circle Haversine
   distance (km) from the away team's previous actual match venue (the home
   venue of whoever hosted their last completed match) to the target match home
   venue, plus ``min(home_rest_h, MAX_REST_HOURS) - min(away_rest_h, MAX_REST_HOURS)``.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.venues import (
    CANONICAL_VENUES as _CANONICAL_VENUES,
)
from goalx_backend.data.venues import (
    DEFAULT_VENUE_COORDS as VENUE_COORDS,
)
from goalx_backend.db import utc_now_iso

PROVIDER: Final[str] = "srct"
DATASET: Final[str] = "endogenous_match_features"
SILVER_VERSION: Final[str] = "endogenous_features_v1"

_ENDOGENOUS_INPUT_DATASETS: Final[tuple[str, ...]] = (
    "fixture_universe",
    "apac_fixture_universe",
    "srct_analysis_deep",
    "srct_half_stats",
    "srct_match_events",
    "srct_day_halftime",
)

_ENDOGENOUS_SCHEMA: Final[pa.Schema] = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("competition", pa.string()),
        pa.field("kickoff_utc", pa.timestamp("ms", tz="UTC")),
        pa.field("home_team", pa.string()),
        pa.field("away_team", pa.string()),
        pa.field("referee_name", pa.string()),
        pa.field("referee_prior_matches", pa.int32()),
        pa.field("referee_penalties_per_match", pa.float64()),
        pa.field("referee_red_cards_per_match", pa.float64()),
        pa.field("competition_prior_penalties", pa.float64()),
        pa.field("competition_prior_reds", pa.float64()),
        pa.field("away_travel_km", pa.float64()),
        pa.field("rest_diff_hours", pa.float64()),
        pa.field("home_rest_hours", pa.float64()),
        pa.field("away_rest_hours", pa.float64()),
        pa.field("silver_version", pa.string()),
    ]
)

BEIJING: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
MATCH_COMPLETION_BUFFER: Final[timedelta] = timedelta(minutes=120)
DEFAULT_REFEREE_PRIOR_MATCHES: Final[float] = 10.0
MAX_REST_HOURS: Final[float] = 336.0  # 14 days off-season cap
EARTH_RADIUS_KM: Final[float] = 6371.0088

# Pure leaf venue coordinate lookup (lat, lon) aligned with core Euro + APAC clubs.
# Keys are normalized lowercase strings (Chinese and English club aliases).
_RAW_VENUE_COORDS: Final[dict[tuple[str, ...], tuple[float, float]]] = {
    v.aliases: (v.lat, v.lon) for v in _CANONICAL_VENUES if v.aliases
}


@dataclass(frozen=True)
class RefereeDisciplineProfile:
    """PIT Empirical-Bayes-shrunk referee discipline tendency in one competition."""

    referee_name: str
    prior_matches: int
    penalties_per_match: float
    red_cards_per_match: float
    competition_prior_penalties: float
    competition_prior_reds: float


@dataclass(frozen=True)
class TravelAndRestFeatures:
    """PIT away-team travel distance and capped rest differential."""

    away_travel_km: float | None
    rest_diff_hours: float | None
    home_rest_hours: float | None = None
    away_rest_hours: float | None = None


@dataclass(frozen=True)
class EndogenousMatchFeatures:
    """Combined zero-network PIT endogenous feature bundle for one fixture."""

    sid: str
    referee_profile: RefereeDisciplineProfile | None
    travel_and_rest: TravelAndRestFeatures


@dataclass(frozen=True)
class CompletedMatchRecord:
    """Normalized completed match record used by pure PIT feature functions."""

    sid: str
    competition: str
    kickoff_utc: datetime
    home_team: str
    away_team: str
    referee: str | None = None
    penalties: int = 0
    red_cards: int = 0
    referee_fetched_at_utc: datetime | None = None
    referee_materialized_at_utc: datetime | None = None
    referee_has_timestamps: bool = False


@dataclass(frozen=True)
class EndogenousMaterializeReport:
    """Summary of atomic ``endogenous_match_features`` Silver materialization."""

    silver_version: str = SILVER_VERSION
    rows: int = 0
    with_referee_profile: int = 0
    with_away_travel: int = 0
    with_rest_diff: int = 0
    built_at: str = ""
    input_digests: dict[str, str] = field(default_factory=dict)


def _to_utc(ts: object) -> datetime:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=BEIJING).astimezone(UTC)
        return ts.astimezone(UTC)
    parsed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=BEIJING).astimezone(UTC)
    return parsed.astimezone(UTC)


def _table_exists(duck_con: duckdb.DuckDBPyConnection, name: str) -> bool:
    row = duck_con.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1",
        [name],
    ).fetchone()
    return row is not None


def _normalize_optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _normalize_coords(
    venue_coords: Mapping[str, tuple[float, float]] | None,
) -> Mapping[str, tuple[float, float]]:
    if venue_coords is None:
        return VENUE_COORDS
    return {k.strip().lower(): v for k, v in venue_coords.items()}


def lookup_venue_coords(
    team_name: str,
    venue_coords: Mapping[str, tuple[float, float]] | None = None,
) -> tuple[float, float] | None:
    """Return ``(lat, lon)`` for a team's home venue, or ``None`` if unknown."""
    key = team_name.strip().lower()
    if not key:
        return None
    table = _normalize_coords(venue_coords)
    return table.get(key)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


@dataclass(frozen=True)
class _DisciplineTotals:
    matches: int
    penalties: int
    red_cards: int


def _shrink_referee_counts(
    referee_name: str,
    ref_totals: _DisciplineTotals,
    comp_totals: _DisciplineTotals,
    *,
    m_prior: float,
) -> RefereeDisciplineProfile | None:
    if comp_totals.matches <= 0:
        return None
    comp_prior_pen = comp_totals.penalties / comp_totals.matches
    comp_prior_red = comp_totals.red_cards / comp_totals.matches
    denom = ref_totals.matches + m_prior
    if denom <= 0.0:
        return None
    shrunk_pen = (ref_totals.penalties + m_prior * comp_prior_pen) / denom
    shrunk_red = (ref_totals.red_cards + m_prior * comp_prior_red) / denom
    return RefereeDisciplineProfile(
        referee_name=referee_name,
        prior_matches=ref_totals.matches,
        penalties_per_match=shrunk_pen,
        red_cards_per_match=shrunk_red,
        competition_prior_penalties=comp_prior_pen,
        competition_prior_reds=comp_prior_red,
    )


def compute_referee_discipline_profile(
    referee_name: str | None,
    competition: str,
    target_kickoff_utc: datetime,
    history_records: Sequence[CompletedMatchRecord],
    *,
    m_prior: float = DEFAULT_REFEREE_PRIOR_MATCHES,
) -> RefereeDisciplineProfile | None:
    """
    Compute PIT Empirical Bayes referee discipline profile for one fixture.

    Strictly requires ``kickoff_utc + 120m <= target_kickoff_utc``.
    Returns ``None`` when ``referee_name`` is missing/blank or no prior
    completed matches exist for ``competition``.
    """
    clean_ref = _normalize_optional_text(referee_name)
    if clean_ref is None:
        return None
    clean_comp = competition.strip()
    target_utc = _to_utc(target_kickoff_utc)
    cutoff = target_utc - MATCH_COMPLETION_BUFFER

    comp_n = comp_pen = comp_red = 0
    ref_n = ref_pen = ref_red = 0
    for rec in history_records:
        if rec.competition.strip() != clean_comp:
            continue
        if rec.kickoff_utc > cutoff:
            continue
        comp_n += 1
        comp_pen += rec.penalties
        comp_red += rec.red_cards
        if rec.referee is not None and rec.referee.strip() == clean_ref:
            ref_n += 1
            ref_pen += rec.penalties
            ref_red += rec.red_cards
    return _shrink_referee_counts(
        clean_ref,
        _DisciplineTotals(ref_n, ref_pen, ref_red),
        _DisciplineTotals(comp_n, comp_pen, comp_red),
        m_prior=m_prior,
    )


def _travel_and_rest_from_last(
    home_team: str,
    target_utc: datetime,
    last_home: CompletedMatchRecord | None,
    last_away: CompletedMatchRecord | None,
    *,
    venue_coords: Mapping[str, tuple[float, float]],
    max_rest_hours: float,
) -> TravelAndRestFeatures:
    home_rest: float | None = None
    away_rest: float | None = None
    if last_home is not None:
        home_rest = max(
            0.0, (target_utc - last_home.kickoff_utc).total_seconds() / 3600.0
        )
    if last_away is not None:
        away_rest = max(
            0.0, (target_utc - last_away.kickoff_utc).total_seconds() / 3600.0
        )

    rest_diff: float | None = None
    if home_rest is not None and away_rest is not None:
        rest_diff = min(home_rest, max_rest_hours) - min(away_rest, max_rest_hours)

    away_travel_km: float | None = None
    if last_away is not None:
        prev_coords = lookup_venue_coords(last_away.home_team, venue_coords)
        target_coords = lookup_venue_coords(home_team, venue_coords)
        if prev_coords is not None and target_coords is not None:
            away_travel_km = haversine_km(
                prev_coords[0],
                prev_coords[1],
                target_coords[0],
                target_coords[1],
            )
    return TravelAndRestFeatures(
        away_travel_km=away_travel_km,
        rest_diff_hours=rest_diff,
        home_rest_hours=home_rest,
        away_rest_hours=away_rest,
    )


def compute_travel_and_rest(
    home_team: str,
    away_team: str,
    target_kickoff_utc: datetime,
    completed_matches: Sequence[CompletedMatchRecord],
    *,
    venue_coords: Mapping[str, tuple[float, float]] | None = None,
    max_rest_hours: float = MAX_REST_HOURS,
) -> TravelAndRestFeatures:
    """
    Compute away Haversine travel distance (km) and capped rest differential (hours).

    Strictly filters prior completed matches to
    ``prev_kickoff_utc + 120m <= target_kickoff_utc``.
    """
    target_utc = _to_utc(target_kickoff_utc)
    cutoff = target_utc - MATCH_COMPLETION_BUFFER
    home_key = home_team.strip()
    away_key = away_team.strip()

    last_home: CompletedMatchRecord | None = None
    last_away: CompletedMatchRecord | None = None
    for rec in completed_matches:
        if rec.kickoff_utc > cutoff:
            continue
        if home_key in (rec.home_team.strip(), rec.away_team.strip()) and (
            last_home is None or rec.kickoff_utc >= last_home.kickoff_utc
        ):
            last_home = rec
        if away_key in (rec.home_team.strip(), rec.away_team.strip()) and (
            last_away is None or rec.kickoff_utc >= last_away.kickoff_utc
        ):
            last_away = rec

    coords_map = _normalize_coords(venue_coords)
    return _travel_and_rest_from_last(
        home_key,
        target_utc,
        last_home,
        last_away,
        venue_coords=coords_map,
        max_rest_hours=max_rest_hours,
    )


def _parse_optional_utc(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return _to_utc(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class _RefereeEntry:
    name: str
    fetched_at_utc: datetime | None
    materialized_at_utc: datetime | None
    has_timestamp_cols: bool


def _is_target_referee_visible(
    fetched_at_utc: datetime | None,
    materialized_at_utc: datetime | None,
    *,
    has_timestamp_cols: bool,
    target_kickoff_utc: datetime,
    cutoff_utc: datetime | None = None,
) -> bool:
    if not has_timestamp_cols:
        return True
    effective_cutoff = (
        min(target_kickoff_utc, _to_utc(cutoff_utc))
        if cutoff_utc is not None
        else target_kickoff_utc
    )
    if fetched_at_utc is None or fetched_at_utc > effective_cutoff:
        return False
    return not (
        cutoff_utc is not None
        and materialized_at_utc is not None
        and materialized_at_utc > _to_utc(cutoff_utc)
    )


def _view_columns(duck_con: duckdb.DuckDBPyConnection, name: str) -> set[str]:
    try:
        return {
            str(r[0]).lower() for r in duck_con.execute(f"DESCRIBE {name}").fetchall()
        }
    except duckdb.Error:
        return set()


def _analysis_deep_columns(duck_con: duckdb.DuckDBPyConnection) -> set[str]:
    return _view_columns(duck_con, "srct_analysis_deep")


def _load_referee_entries(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, _RefereeEntry]:
    if not _table_exists(duck_con, "srct_analysis_deep"):
        return {}
    cols = _analysis_deep_columns(duck_con)
    has_fetched = "fetched_at" in cols
    has_mat = "first_materialized_at" in cols
    fetched_expr = "fetched_at" if has_fetched else "NULL"
    mat_expr = "first_materialized_at" if has_mat else "NULL"
    rows = duck_con.execute(
        f"""
        SELECT sid, referee, {fetched_expr}, {mat_expr}
        FROM srct_analysis_deep
        WHERE referee IS NOT NULL AND trim(referee) <> ''
        """  # noqa: S608 column names inspected against schema metadata
    ).fetchall()
    out: dict[str, _RefereeEntry] = {}
    for sid, ref, fetched_raw, mat_raw in rows:
        clean = str(ref).strip()
        if not clean:
            continue
        out[str(sid)] = _RefereeEntry(
            name=clean,
            fetched_at_utc=_parse_optional_utc(fetched_raw) if has_fetched else None,
            materialized_at_utc=_parse_optional_utc(mat_raw) if has_mat else None,
            has_timestamp_cols=has_fetched,
        )
    return out


def _load_target_referee_for_sid(
    duck_con: duckdb.DuckDBPyConnection,
    sid: str,
    *,
    target_kickoff_utc: datetime,
    cutoff_utc: datetime | None = None,
) -> str | None:
    if not _table_exists(duck_con, "srct_analysis_deep"):
        return None
    cols = _analysis_deep_columns(duck_con)
    has_fetched = "fetched_at" in cols
    has_mat = "first_materialized_at" in cols
    fetched_expr = "fetched_at" if has_fetched else "NULL"
    mat_expr = "first_materialized_at" if has_mat else "NULL"
    row = duck_con.execute(
        f"""
        SELECT referee, {fetched_expr}, {mat_expr}
        FROM srct_analysis_deep
        WHERE sid = ? AND referee IS NOT NULL AND trim(referee) <> ''
        LIMIT 1
        """,  # noqa: S608
        [sid],
    ).fetchone()
    if row is None:
        return None
    clean = str(row[0]).strip()
    if not clean:
        return None
    fetched_dt = _parse_optional_utc(row[1]) if has_fetched else None
    mat_dt = _parse_optional_utc(row[2]) if has_mat else None
    if not _is_target_referee_visible(
        fetched_dt,
        mat_dt,
        has_timestamp_cols=has_fetched,
        target_kickoff_utc=target_kickoff_utc,
        cutoff_utc=cutoff_utc,
    ):
        return None
    return clean


def _load_half_stats_penalties(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, int]:
    penalties: dict[str, int] = {}
    if not _table_exists(duck_con, "srct_half_stats"):
        return penalties
    hs_cols = _view_columns(duck_con, "srct_half_stats")
    if not {"sid", "period", "home_penalties", "away_penalties"}.issubset(hs_cols):
        return penalties
    rows = duck_con.execute(
        """
        SELECT sid, home_penalties, away_penalties
        FROM srct_half_stats
        WHERE period = 'full'
          AND (home_penalties IS NOT NULL OR away_penalties IS NOT NULL)
        """
    ).fetchall()
    for sid, hp, ap in rows:
        penalties[str(sid)] = int(hp or 0) + int(ap or 0)
    return penalties


def _load_discipline_counts(
    duck_con: duckdb.DuckDBPyConnection,
) -> tuple[dict[str, int], dict[str, int]]:
    penalties = _load_half_stats_penalties(duck_con)
    reds: dict[str, int] = {}
    event_sids: set[str] = set()
    if _table_exists(duck_con, "srct_match_events") and {"sid", "kind"}.issubset(
        _view_columns(duck_con, "srct_match_events")
    ):
        ev_rows = duck_con.execute(
            """
            SELECT sid,
                   SUM(
                       CASE
                           WHEN kind IN ('penalty_goal', 'penalty_missed') THEN 1
                           ELSE 0
                       END
                   ),
                   SUM(
                       CASE
                           WHEN kind IN ('red', 'second_yellow') THEN 1
                           ELSE 0
                       END
                   )
            FROM srct_match_events
            GROUP BY sid
            """
        ).fetchall()
        for sid, ev_pen, ev_red in ev_rows:
            sid_s = str(sid)
            event_sids.add(sid_s)
            reds[sid_s] = int(ev_red or 0)
            if sid_s not in penalties:
                penalties[sid_s] = int(ev_pen or 0)

    if _table_exists(duck_con, "srct_day_halftime") and {
        "sid",
        "home_red_cards",
        "away_red_cards",
    }.issubset(_view_columns(duck_con, "srct_day_halftime")):
        ht_rows = duck_con.execute(
            """
            SELECT sid, home_red_cards, away_red_cards
            FROM srct_day_halftime
            WHERE home_red_cards IS NOT NULL OR away_red_cards IS NOT NULL
            """
        ).fetchall()
        for sid, hr, ar in ht_rows:
            sid_s = str(sid)
            if sid_s not in event_sids:
                reds[sid_s] = int(hr or 0) + int(ar or 0)

    return penalties, reds


_COMPLETED_MATCH_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "fixture_universe",
        """
        SELECT sid, league, kickoff, home, away
        FROM fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
    ),
    (
        "apac_fixture_universe",
        """
        SELECT sid, league, kickoff, home, away
        FROM apac_fixture_universe
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
        ORDER BY kickoff, sid
        """,
    ),
)


def load_completed_match_records(
    duck_con: duckdb.DuckDBPyConnection,
) -> list[CompletedMatchRecord]:
    """Load union of Euro ``fixture_universe`` and ``apac_fixture_universe`` records."""
    referee_entries = _load_referee_entries(duck_con)
    penalties, reds = _load_discipline_counts(duck_con)
    by_sid: dict[str, CompletedMatchRecord] = {}
    for view_name, query in _COMPLETED_MATCH_QUERIES:
        if not _table_exists(duck_con, view_name):
            continue
        rows = duck_con.execute(query).fetchall()
        for sid, league, kickoff, home, away in rows:
            sid_s = str(sid)
            if sid_s in by_sid:
                continue
            ref_entry = referee_entries.get(sid_s)
            by_sid[sid_s] = CompletedMatchRecord(
                sid=sid_s,
                competition=str(league or "").strip(),
                kickoff_utc=_to_utc(kickoff),
                home_team=str(home or "").strip(),
                away_team=str(away or "").strip(),
                referee=ref_entry.name if ref_entry is not None else None,
                penalties=penalties.get(sid_s, 0),
                red_cards=reds.get(sid_s, 0),
                referee_fetched_at_utc=(
                    ref_entry.fetched_at_utc if ref_entry is not None else None
                ),
                referee_materialized_at_utc=(
                    ref_entry.materialized_at_utc if ref_entry is not None else None
                ),
                referee_has_timestamps=(
                    ref_entry.has_timestamp_cols if ref_entry is not None else False
                ),
            )
    records = list(by_sid.values())
    records.sort(key=lambda r: (r.kickoff_utc, r.sid))
    return records


def _compute_endogenous_with_records(
    history: Sequence[CompletedMatchRecord],
    targets: Sequence[CompletedMatchRecord],
    *,
    venue_coords: Mapping[str, tuple[float, float]] | None = None,
    m_prior: float = DEFAULT_REFEREE_PRIOR_MATCHES,
    max_rest_hours: float = MAX_REST_HOURS,
) -> dict[str, EndogenousMatchFeatures]:
    sorted_targets = sorted(targets, key=lambda r: (r.kickoff_utc, r.sid))
    coords_map = _normalize_coords(venue_coords)

    comp_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    ref_totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    last_team_match: dict[str, CompletedMatchRecord] = {}
    hist_idx = 0
    hist_len = len(history)
    out: dict[str, EndogenousMatchFeatures] = {}

    for target in sorted_targets:
        cutoff = target.kickoff_utc - MATCH_COMPLETION_BUFFER
        while hist_idx < hist_len and history[hist_idx].kickoff_utc <= cutoff:
            rec = history[hist_idx]
            hist_idx += 1
            c_acc = comp_totals[rec.competition]
            c_acc[0] += 1
            c_acc[1] += rec.penalties
            c_acc[2] += rec.red_cards
            if rec.referee is not None:
                r_acc = ref_totals[(rec.competition, rec.referee)]
                r_acc[0] += 1
                r_acc[1] += rec.penalties
                r_acc[2] += rec.red_cards
            last_team_match[rec.home_team] = rec
            last_team_match[rec.away_team] = rec

        ref_profile: RefereeDisciplineProfile | None = None
        clean_ref = _normalize_optional_text(target.referee)
        if clean_ref is not None and _is_target_referee_visible(
            target.referee_fetched_at_utc,
            target.referee_materialized_at_utc,
            has_timestamp_cols=target.referee_has_timestamps,
            target_kickoff_utc=target.kickoff_utc,
        ):
            c_acc = comp_totals[target.competition]
            r_acc = ref_totals[(target.competition, clean_ref)]
            ref_profile = _shrink_referee_counts(
                clean_ref,
                _DisciplineTotals(r_acc[0], r_acc[1], r_acc[2]),
                _DisciplineTotals(c_acc[0], c_acc[1], c_acc[2]),
                m_prior=m_prior,
            )
        travel_rest = _travel_and_rest_from_last(
            target.home_team,
            target.kickoff_utc,
            last_team_match.get(target.home_team),
            last_team_match.get(target.away_team),
            venue_coords=coords_map,
            max_rest_hours=max_rest_hours,
        )
        out[target.sid] = EndogenousMatchFeatures(
            sid=target.sid,
            referee_profile=ref_profile,
            travel_and_rest=travel_rest,
        )
    return out


def build_endogenous_features(
    duck_con: duckdb.DuckDBPyConnection,
    *,
    target_matches: Sequence[CompletedMatchRecord] | None = None,
    venue_coords: Mapping[str, tuple[float, float]] | None = None,
    m_prior: float = DEFAULT_REFEREE_PRIOR_MATCHES,
    max_rest_hours: float = MAX_REST_HOURS,
) -> dict[str, EndogenousMatchFeatures]:
    """
    Compute PIT endogenous features in O(N log N) over a lock-free DuckDB connection.

    When ``target_matches`` is ``None``, computes features for every completed
    match in ``fixture_universe ∪ apac_fixture_universe`` strictly from prior
    matches satisfying ``prev_kickoff_utc + 120m <= target_kickoff_utc``.
    """
    history = load_completed_match_records(duck_con)
    targets = list(target_matches) if target_matches is not None else list(history)
    return _compute_endogenous_with_records(
        history,
        targets,
        venue_coords=venue_coords,
        m_prior=m_prior,
        max_rest_hours=max_rest_hours,
    )


def _endogenous_input_digests(store: CorpusStore) -> dict[str, str]:
    return {
        ds: silver.dataset_digest(store.silver_path(PROVIDER, ds))
        for ds in _ENDOGENOUS_INPUT_DATASETS
    }


def endogenous_stale_reason(store: CorpusStore) -> str | None:
    """Return rebuild reason if ``endogenous_match_features`` is missing or stale."""
    root = store.silver_path(PROVIDER, DATASET)
    if not (root / "data.parquet").is_file():
        return "missing_parquet"
    meta = silver.read_dataset_meta(root)
    if meta.get("silver_version") != SILVER_VERSION:
        return "version_mismatch"
    if meta.get("input_digests") != _endogenous_input_digests(store):
        return "inputs_changed"
    return None


def materialize_endogenous_features(
    store: CorpusStore,
    duck_con: duckdb.DuckDBPyConnection,
) -> EndogenousMaterializeReport:
    """
    Batch-materialize standalone Silver ``endogenous_match_features`` Parquet dataset.

    Strictly isolated from ``gold_features_v5`` / ``match_features`` so cutover
    fingerprints remain untouched.
    """
    history = load_completed_match_records(duck_con)
    computed = _compute_endogenous_with_records(history, history)
    rows: list[dict[str, object]] = []
    with_ref = with_travel = with_rest = 0
    for rec in history:
        feat = computed[rec.sid]
        prof = feat.referee_profile
        tr = feat.travel_and_rest
        if prof is not None:
            with_ref += 1
        if tr.away_travel_km is not None:
            with_travel += 1
        if tr.rest_diff_hours is not None:
            with_rest += 1
        rows.append(
            {
                "sid": rec.sid,
                "competition": rec.competition,
                "kickoff_utc": rec.kickoff_utc,
                "home_team": rec.home_team,
                "away_team": rec.away_team,
                "referee_name": prof.referee_name if prof is not None else None,
                "referee_prior_matches": (
                    prof.prior_matches if prof is not None else None
                ),
                "referee_penalties_per_match": (
                    prof.penalties_per_match if prof is not None else None
                ),
                "referee_red_cards_per_match": (
                    prof.red_cards_per_match if prof is not None else None
                ),
                "competition_prior_penalties": (
                    prof.competition_prior_penalties if prof is not None else None
                ),
                "competition_prior_reds": (
                    prof.competition_prior_reds if prof is not None else None
                ),
                "away_travel_km": tr.away_travel_km,
                "rest_diff_hours": tr.rest_diff_hours,
                "home_rest_hours": tr.home_rest_hours,
                "away_rest_hours": tr.away_rest_hours,
                "silver_version": SILVER_VERSION,
            }
        )
    root = store.silver_path(PROVIDER, DATASET)
    silver.write_dataset_file(root, rows, _ENDOGENOUS_SCHEMA)
    built_at = utc_now_iso()
    digests = _endogenous_input_digests(store)
    silver.write_dataset_meta(
        root,
        {
            "silver_version": SILVER_VERSION,
            "built_at": built_at,
            "rows": len(rows),
            "with_referee_profile": with_ref,
            "with_away_travel": with_travel,
            "with_rest_diff": with_rest,
            "input_digests": digests,
        },
    )
    return EndogenousMaterializeReport(
        silver_version=SILVER_VERSION,
        rows=len(rows),
        with_referee_profile=with_ref,
        with_away_travel=with_travel,
        with_rest_diff=with_rest,
        built_at=built_at,
        input_digests=digests,
    )


def _lookup_materialized_endogenous_row(
    duck_con: duckdb.DuckDBPyConnection, sid: str
) -> EndogenousMatchFeatures | None:
    if not _table_exists(duck_con, DATASET):
        return None
    row = duck_con.execute(
        """
        SELECT referee_name,
               referee_prior_matches,
               referee_penalties_per_match,
               referee_red_cards_per_match,
               competition_prior_penalties,
               competition_prior_reds,
               away_travel_km,
               rest_diff_hours,
               home_rest_hours,
               away_rest_hours
        FROM endogenous_match_features
        WHERE sid = ?
        LIMIT 1
        """,
        [sid],
    ).fetchone()
    if row is None:
        return None
    ref_profile: RefereeDisciplineProfile | None = None
    if row[0] is not None and row[1] is not None:
        ref_profile = RefereeDisciplineProfile(
            referee_name=str(row[0]),
            prior_matches=int(row[1]),
            penalties_per_match=float(row[2]),
            red_cards_per_match=float(row[3]),
            competition_prior_penalties=float(row[4]),
            competition_prior_reds=float(row[5]),
        )
    return EndogenousMatchFeatures(
        sid=sid,
        referee_profile=ref_profile,
        travel_and_rest=TravelAndRestFeatures(
            away_travel_km=float(row[6]) if row[6] is not None else None,
            rest_diff_hours=float(row[7]) if row[7] is not None else None,
            home_rest_hours=float(row[8]) if row[8] is not None else None,
            away_rest_hours=float(row[9]) if row[9] is not None else None,
        ),
    )


def lookup_materialized_endogenous_row(
    duck_con: duckdb.DuckDBPyConnection, sid: str
) -> EndogenousMatchFeatures | None:
    """Read a materialized ``endogenous_match_features`` row by Source T ``sid``."""
    return _lookup_materialized_endogenous_row(duck_con, sid)


def query_endogenous_match_features(  # noqa: PLR0913 - keyword-only public query API
    duck_con: duckdb.DuckDBPyConnection,
    *,
    sid: str,
    competition: str,
    home_team: str,
    away_team: str,
    target_kickoff_utc: datetime,
    referee_name: str | None = None,
    cutoff_utc: datetime | None = None,
    venue_coords: Mapping[str, tuple[float, float]] | None = None,
    m_prior: float = DEFAULT_REFEREE_PRIOR_MATCHES,
    max_rest_hours: float = MAX_REST_HOURS,
) -> EndogenousMatchFeatures:
    """Query strictly PIT endogenous features for a single target fixture."""
    if (
        referee_name is None
        and cutoff_utc is None
        and venue_coords is None
        and m_prior == DEFAULT_REFEREE_PRIOR_MATCHES
        and max_rest_hours == MAX_REST_HOURS
    ):
        cached = _lookup_materialized_endogenous_row(duck_con, sid)
        if cached is not None:
            return cached
    target_utc = _to_utc(target_kickoff_utc)
    resolved_ref = _normalize_optional_text(referee_name)
    if referee_name is None:
        resolved_ref = _load_target_referee_for_sid(
            duck_con,
            sid,
            target_kickoff_utc=target_utc,
            cutoff_utc=cutoff_utc,
        )
    target = CompletedMatchRecord(
        sid=sid,
        competition=competition.strip(),
        kickoff_utc=target_utc,
        home_team=home_team.strip(),
        away_team=away_team.strip(),
        referee=resolved_ref,
    )
    return build_endogenous_features(
        duck_con,
        target_matches=[target],
        venue_coords=venue_coords,
        m_prior=m_prior,
        max_rest_hours=max_rest_hours,
    )[sid]
