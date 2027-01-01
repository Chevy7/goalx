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
    # EPL
    ("arsenal", "阿森纳"): (51.5549, -0.1084),
    ("liverpool", "利物浦"): (53.4308, -2.9608),
    ("manchester city", "曼彻斯特城", "曼城"): (53.4831, -2.2004),
    ("manchester united", "曼彻斯特联", "曼联"): (53.4631, -2.2913),
    ("chelsea", "切尔西"): (51.4817, -0.1910),
    ("tottenham", "spurs", "托特纳姆热刺", "热刺"): (51.6042, -0.0662),
    ("aston villa", "阿斯顿维拉"): (52.5092, -1.8848),
    ("newcastle united", "纽卡斯尔联"): (54.9756, -1.6217),
    ("everton", "埃弗顿"): (53.4279, -3.0040),
    ("crystal palace", "水晶宫"): (51.3983, -0.0855),
    ("west ham", "west ham united", "西汉姆联"): (51.5387, -0.0166),
    ("wolves", "wolverhampton", "伍尔弗汉普顿", "狼队"): (52.5902, -2.1304),
    ("brighton", "布莱顿"): (50.8618, -0.0837),
    ("bournemouth", "伯恩茅斯"): (50.7352, -1.8383),
    ("brentford", "布伦特福德"): (51.4907, -0.2886),
    ("fulham", "富勒姆"): (51.4749, -0.2217),
    ("nottingham forest", "诺丁汉森林"): (52.9400, -1.1329),
    ("ipswich", "ipswich town", "伊普斯维奇"): (52.0551, 1.1449),
    ("leicester city", "莱斯特城"): (52.6204, -1.1422),
    ("southampton", "南安普敦"): (50.9058, -1.3910),
    ("leeds united", "利兹联"): (53.7778, -1.5722),
    ("sunderland", "桑德兰"): (54.9144, -1.3883),
    ("burnley", "伯恩利"): (53.7890, -2.2302),
    # Core Euro Big-5 + Eredivisie + Primeira Liga
    ("real madrid", "皇家马德里", "皇马"): (40.4531, -3.6883),
    ("barcelona", "巴塞罗那"): (41.3809, 2.1228),
    ("atletico madrid", "马德里竞技"): (40.4362, -3.5995),
    ("bayern munich", "拜仁慕尼黑", "拜仁"): (48.2188, 11.6247),
    ("borussia dortmund", "多特蒙德"): (51.4926, 7.4518),
    ("leverkusen", "勒沃库森"): (51.0383, 7.0022),
    ("rb leipzig", "莱比锡红牛"): (51.3458, 12.3482),
    ("ac milan", "inter milan", "ac米兰", "国际米兰"): (45.4781, 9.1240),
    ("juventus", "尤文图斯"): (45.1096, 7.6413),
    ("roma", "lazio", "罗马", "拉齐奥"): (41.9341, 12.4547),
    ("napoli", "那不勒斯"): (40.8280, 14.1930),
    ("psg", "paris saint-germain", "巴黎圣日耳曼"): (48.8414, 2.2530),
    ("marseille", "马赛"): (43.2698, 5.3959),
    ("lyon", "里昂"): (45.7652, 4.9821),
    ("ajax", "阿贾克斯"): (52.3144, 4.9419),
    ("feyenoord", "费耶诺德"): (51.8939, 4.5232),
    ("psv", "埃因霍温"): (51.4417, 5.4675),
    ("benfica", "本菲卡"): (38.7527, -9.1847),
    ("sporting cp", "里斯本竞技", "葡萄牙体育"): (38.7613, -9.1608),
    ("porto", "fc porto", "波尔图"): (41.1618, -8.5836),
    ("braga", "布拉加"): (41.5624, -8.4310),
    # J1 / J2 League (Japan)
    ("urawa reds", "浦和红钻"): (35.9031, 139.7176),
    ("kawasaki frontale", "川崎前锋"): (35.5858, 139.6527),
    ("yokohama f. marinos", "横滨水手"): (35.5100, 139.6064),
    ("fc tokyo", "fc东京", "东京fc"): (35.6642, 139.5272),
    ("kashima antlers", "鹿岛鹿角"): (35.9919, 140.6404),
    ("kashiwa reysol", "柏太阳神"): (35.8486, 139.9756),
    ("gamba osaka", "大阪钢巴"): (34.8026, 135.5382),
    ("cerezo osaka", "大阪樱花"): (34.6143, 135.5186),
    ("vissel kobe", "神户胜利船"): (34.6567, 135.1695),
    ("sanfrecce hiroshima", "广岛三箭"): (34.4008, 132.4547),
    ("nagoya grampus", "名古屋鲸鱼", "名古屋鲸八"): (35.0844, 137.1709),
    ("machida zelvia", "町田泽维亚"): (35.5924, 139.4385),
    ("tokyo verdy", "东京绿茵"): (35.6642, 139.5272),
    ("avispa fukuoka", "福冈黄蜂"): (33.5859, 130.4608),
    ("shimizu s-pulse", "清水心跳"): (34.9847, 138.4813),
    ("jubilo iwata", "磐田喜悦"): (34.7253, 137.8787),
    ("hokkaido consadole sapporo", "札幌冈萨多"): (43.0151, 141.4098),
    ("albirex niigata", "新泻天鹅"): (37.8825, 139.0592),
    ("kyoto sanga", "京都不死鸟"): (35.0169, 135.5853),
    ("shonan bellmare", "湘南海洋"): (35.3436, 139.3413),
    ("sagan tosu", "鸟栖砂岩"): (33.3717, 130.5200),
    ("vegalta sendai", "仙台七夕"): (38.3191, 140.8819),
    ("fagiano okayama", "冈山绿雉"): (34.6806, 133.9178),
    # K League 1 (South Korea)
    ("jeonbuk hyundai", "jeonbuk", "全北现代"): (35.8682, 127.0644),
    ("ulsan hd", "ulsan", "蔚山现代", "蔚山hd"): (35.5353, 129.2597),
    ("fc seoul", "首尔fc", "fc首尔"): (37.5683, 126.8973),
    ("pohang steelers", "浦项制铁"): (35.9977, 129.3844),
    ("incheon united", "仁川联"): (37.4662, 126.6431),
    ("daegu fc", "大邱fc"): (35.8813, 128.5882),
    ("gangwon fc", "江原fc"): (37.8856, 127.6908),
    ("gwangju fc", "光州fc"): (35.1310, 126.8749),
    ("suwon fc", "水原fc"): (37.2977, 127.0113),
    ("jeju united", "jeju sk", "济州联", "济州sk"): (33.2462, 126.5094),
    ("daejeon hana citizen", "大田市民", "大田韩亚市民"): (36.3652, 127.3249),
    # A-League (Australia / New Zealand)
    ("melbourne city", "墨尔本城", "melbourne victory", "墨尔本胜利"): (
        -37.8251,
        144.9838,
    ),
    ("adelaide united", "阿德莱德联"): (-34.9073, 138.5692),
    ("sydney fc", "悉尼fc"): (-33.8891, 151.2254),
    ("brisbane roar", "布里斯班狮吼"): (-27.4648, 153.0096),
    ("western sydney", "西悉尼漫步者"): (-33.8080, 150.9999),
    ("central coast mariners", "中央海岸水手"): (-33.4281, 151.3374),
    ("perth glory", "珀斯光荣"): (-31.9457, 115.8700),
    ("auckland fc", "奥克兰fc"): (-36.9182, 174.8127),
    ("wellington phoenix", "惠灵顿凤凰"): (-41.2731, 174.7859),
    ("macarthur fc", "麦克阿瑟fc"): (-34.0517, 150.8342),
    ("newcastle jets", "纽卡斯尔喷气机"): (-32.9189, 151.7266),
    # ACLE East clubs
    ("shanghai port", "上海海港"): (31.2397, 121.6085),
    ("shanghai shenhua", "上海申花"): (31.1833, 121.4375),
    ("shandong taishan", "山东泰山"): (36.6476, 117.1072),
    ("buriram united", "武里南联"): (14.9660, 103.0942),
    ("johor darul ta'zim", "柔佛新山", "柔佛dt"): (1.4936, 103.6194),
}

VENUE_COORDS: Final[dict[str, tuple[float, float]]] = {
    alias.strip().lower(): coords
    for aliases, coords in _RAW_VENUE_COORDS.items()
    for alias in aliases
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
        f"""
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
        FROM {DATASET}
        WHERE sid = ?
        LIMIT 1
        """,  # noqa: S608 DATASET is module Final constant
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
