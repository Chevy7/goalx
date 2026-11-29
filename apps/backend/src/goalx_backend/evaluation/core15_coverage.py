"""
15 项赛事硬验收审计（quant-data-repair-20261128「15 项赛事硬验收」节）。

只读计量，三个分母各按自己的键计：

- **赛历母体**：深度完赛语料（fixture_universe）∪ 归档日页里的非完赛成员
  （推迟/腰斩/中断——完赛解析在轻量与深度两层都只收「完」，这些场在母体里
  原本不可见；瑞超 1211376 腰斩 0–0 后行政判 0–3 即实例）。
- **源T 赛前欧赔**：同场同书商一场完整的胜平负三价（有限且 >1），源时钟早于
  实际开球；另报名义停售锚前的源时钟/本机可见两种口径。
- **官方销售 ID 同场确认**：体彩 Bronze 身份面 × 研究目录，逐 ID 给去向。

口径沿用 11-28 根因审计（``.scratch/quant-data-repair-20261128/research/
core15-gap-census.py``）：复审冻结数字 52,021 / 43,900 / 32,766 / 25,555 /
306 / 153 应能由本模块在同一输入上重现。本模块不写任何库。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct
from goalx_backend.data.ingest.srct import ScheduleRow, scope_label
from goalx_backend.data.jc_srct_identity import JC_LEAGUE_TO_SCOPE
from goalx_backend.evaluation.replay_clock import sale_stop_ms

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# （duckdb 无 stub，同 srct_odds/srct_silver 先例）

#: 官方 ID 逐键去向（顺序即判定优先级）
REASON_IDENTITY_PENDING = "identity_pending"
REASON_PHASE_TO_VALIDATE = "phase_or_competition_to_validate"
REASON_MISSING_FIXTURE = "missing_deep_fixture"
REASON_MISSING_PRICE = "missing_source_t_pre_kick_1x2"
REASON_CONFIRMED = "confirmed_same_match_priced"
OFFICIAL_REASONS: tuple[str, ...] = (
    REASON_IDENTITY_PENDING,
    REASON_PHASE_TO_VALIDATE,
    REASON_MISSING_FIXTURE,
    REASON_MISSING_PRICE,
    REASON_CONFIRMED,
)

NONFINISHED_STATUSES: tuple[str, ...] = ("推迟", "腰斩", "中断", "取消")

# catalog_detail_rows 的列位（表列序）：只取判定要用的五列
_CATALOG_SID = 1
_CATALOG_LEAGUE_JC = 2
_CATALOG_LEAGUE_SRCT = 3
_CATALOG_LAST_CHANGE = 9
_CATALOG_CAUSE = 14
_CATALOG_SCORE_CHECK = 15
_CATALOG_STRICT = 16

_BJ = ZoneInfo("Asia/Shanghai")


def _beijing(ts: datetime | None) -> datetime | None:
    """DuckDB 取回的时刻 → 北京带时区（完赛语料的开球是北京 naive 墙钟）。"""
    if ts is None:
        return None
    return ts.replace(tzinfo=_BJ) if ts.tzinfo is None else ts.astimezone(_BJ)


@dataclass(frozen=True)
class Member:
    """赛程母体里的一场（深度或轻量）。"""

    league: str
    season: str
    kickoff: datetime | None
    day: str
    stage: str | None


@dataclass(frozen=True)
class PriceClock:
    """
    一场 1X2 的最早完整三价。

    ``first_published``=源时钟；``first_visible``=本机可见（max(published,
    observed)）——Silver 只保留最新观测时，后者对老锚读不出是常态。
    """

    first_published: datetime | None
    first_visible: datetime | None


@dataclass(frozen=True)
class OfficialId:
    """研究目录里的一个官方销售 ID（身份面投影；不从 Bronze 整装，内存有界）。"""

    match_id: str
    league_jc: str
    last_change: str


def official_ids_from_catalog(catalog: dict[str, tuple[Any, ...]]) -> list[OfficialId]:
    """目录行 → 官方 ID 投影（目录未收录的新售 ID 不在面内——如实少计，不补猜）。"""
    return [
        OfficialId(
            match_id=match_id,
            league_jc=str(row[_CATALOG_LEAGUE_JC] or ""),
            last_change=str(row[_CATALOG_LAST_CHANGE] or ""),
        )
        for match_id, row in catalog.items()
    ]


@dataclass
class CoverageInputs:
    """一次审计的全部输入（纯内存映射；各装载函数见下）。"""

    finished: dict[str, Member]
    light: dict[str, Member]
    prices: dict[str, PriceClock]
    catalog: dict[str, tuple[Any, ...]]
    jc_face: list[OfficialId]
    schedule: list[tuple[str, ScheduleRow]]
    catalog_built_at: str = ""


@dataclass
class Core15Coverage:
    """一次 15 项覆盖审计的结果（纯数据；``to_dict`` 出报告）。"""

    snapshot_at: str
    catalog_built_at: str
    finished_sids: int = 0
    priced_sids: int = 0
    by_competition: dict[str, dict[str, int]] = field(default_factory=dict)
    official_ids: int = 0
    official_reasons: dict[str, int] = field(default_factory=dict)
    nominal_stop: dict[str, int] = field(default_factory=dict)
    nonfinished: dict[str, int] = field(default_factory=dict)
    light_only_sids: int = 0
    depth_only_sids: int = 0
    gaps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, include_gaps: bool = False) -> dict[str, Any]:
        """报告字典；``include_gaps`` 带逐键去向（体量大，缺省只给行数）。"""
        out: dict[str, Any] = {
            "snapshot_at": self.snapshot_at,
            "catalog_built_at": self.catalog_built_at,
            "finished_sids": self.finished_sids,
            "priced_sids": self.priced_sids,
            "by_competition": self.by_competition,
            "official_ids": self.official_ids,
            "official_reasons": self.official_reasons,
            "nominal_stop": self.nominal_stop,
            "nonfinished": self.nonfinished,
            "light_only_sids": self.light_only_sids,
            "depth_only_sids": self.depth_only_sids,
            "gap_rows": len(self.gaps),
        }
        if include_gaps:
            out["gaps"] = self.gaps
        return out


def _rows(
    duck_con: duckdb.DuckDBPyConnection, sql: str, params: list[object] | None = None
) -> list[tuple[Any, ...]]:
    """DuckDB 查询 → 元组行（无 stub 的 fetchall 收窄）。"""
    cur = duck_con.execute(sql, params) if params is not None else duck_con.execute(sql)
    return cur.fetchall()


def load_finished(duck_con: duckdb.DuckDBPyConnection) -> dict[str, Member]:
    """深度完赛语料 → sid → 成员（开球为北京 naive 墙钟）。"""
    return {
        str(sid): Member(
            league=str(league),
            season=str(season),
            kickoff=_beijing(kickoff),
            day=str(day),
            stage=stage,
        )
        for sid, league, season, kickoff, day, stage in _rows(
            duck_con,
            "SELECT sid, league, season, kickoff, day, stage FROM fixture_universe",
        )
    }


def load_light_sids(
    duck_con: duckdb.DuckDBPyConnection, sids: list[str]
) -> dict[str, Member]:
    """轻量赛程里指定 sid 的行（阶段归属核对；只取目录认领的 sid，免整表入内存）。"""
    return {
        str(sid): Member(
            league=str(league),
            season="",
            kickoff=_beijing(kickoff),
            day=str(day),
            stage=stage,
        )
        for sid, league, kickoff, day, stage in _rows(
            duck_con,
            """
            SELECT sid, league, kickoff, day, stage FROM day_catalog
            WHERE sid IN (SELECT unnest(?))
            """,
            [sids],
        )
    }


def load_price_clock(duck_con: duckdb.DuckDBPyConnection) -> dict[str, PriceClock]:
    """每场 1X2 的最早完整三价（两口径时刻）。"""
    return {
        str(sid): PriceClock(
            first_published=_beijing(published), first_visible=_beijing(visible)
        )
        for sid, published, visible in _rows(
            duck_con,
            """
            SELECT sid, min(published_at),
                   min(greatest(published_at, observed_at))
                   FILTER (WHERE observed_at IS NOT NULL)
            FROM odds_change_event
            WHERE market = '1x2' AND published_at IS NOT NULL
              AND odds_home > 1 AND odds_draw > 1 AND odds_away > 1
              AND isfinite(odds_home) AND isfinite(odds_draw) AND isfinite(odds_away)
            GROUP BY sid
            """,
        )
    }


def count_schedule_only_sids(
    duck_con: duckdb.DuckDBPyConnection, scope_labels: list[str]
) -> tuple[int, int]:
    """（范围内只在轻量赛程的 sid 数，只在深度完赛的 sid 数）。"""
    row = _rows(
        duck_con,
        """
        WITH scoped AS (
            SELECT DISTINCT sid FROM day_catalog
            WHERE league IN (SELECT unnest(?))
        )
        SELECT
            (SELECT count(*) FROM scoped
                WHERE sid NOT IN (SELECT sid FROM fixture_universe)),
            (SELECT count(*) FROM fixture_universe
                WHERE sid NOT IN (SELECT sid FROM scoped))
        """,
        [scope_labels],
    )[0]
    return int(row[0]), int(row[1])


def scan_archived_schedule(store: CorpusStore) -> list[tuple[str, ScheduleRow]]:
    """归档日页全量重解析 → (日页键, 带状态的赛程行)。零网络，逐页读放。"""
    out: list[tuple[str, ScheduleRow]] = []
    for key in store.raw_keys(srct.SRCT_PROVIDER, srct.DAY_DATASET):
        html = srct.decode_day_page(
            store.read_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, key, ext=".htm")
        )
        out.extend((key, row) for row in srct.parse_schedule_rows(html))
    return out


def _priced_before(
    prices: dict[str, PriceClock], sid: str, kickoff: datetime | None
) -> bool:
    first = prices[sid].first_published if sid in prices else None
    return bool(kickoff and first and first < kickoff)


def _at_nominal_stop(
    prices: dict[str, PriceClock], sid: str, kickoff: datetime
) -> tuple[bool, bool]:
    """（源时钟有价在名义停售前，本机可见有价在名义停售前）。"""
    stop = sale_stop_ms(int(kickoff.timestamp() * 1000))
    clock = prices.get(sid, PriceClock(None, None))
    published_ms = (
        int(clock.first_published.timestamp() * 1000) if clock.first_published else None
    )
    visible_ms = (
        int(clock.first_visible.timestamp() * 1000) if clock.first_visible else None
    )
    return (
        published_ms is not None and published_ms <= stop,
        visible_ms is not None and visible_ms <= stop,
    )


def classify_official(
    official: OfficialId,
    catalog_row: tuple[Any, ...],
    light: dict[str, Member],
    finished: dict[str, Member],
    prices: dict[str, PriceClock],
) -> tuple[str, str | None]:
    """一个官方 ID → (去向, 源T sid)。catalog_row 为 catalog_detail_rows 的列序。"""
    sid = (
        str(catalog_row[_CATALOG_SID])
        if catalog_row[_CATALOG_SID] is not None
        else None
    )
    if not catalog_row[_CATALOG_STRICT] or sid is None:
        return REASON_IDENTITY_PENDING, sid
    declared = (
        light[sid].league
        if sid in light
        else str(catalog_row[_CATALOG_LEAGUE_SRCT] or "")
    )
    if scope_label(declared) != JC_LEAGUE_TO_SCOPE.get(official.league_jc):
        return REASON_PHASE_TO_VALIDATE, sid
    if sid not in finished:
        return REASON_MISSING_FIXTURE, sid
    if not _priced_before(prices, sid, finished[sid].kickoff):
        return REASON_MISSING_PRICE, sid
    return REASON_CONFIRMED, sid


def scan_nonfinished(
    schedule: list[tuple[str, ScheduleRow]], finished: dict[str, Member]
) -> dict[str, dict[str, Any]]:
    """
    归档日页里的范围内非完赛成员（sid 去重，取最早日页）。

    ``later_finished``：同一 sid 之后以「完」出现在完赛语料——推迟后改期完赛
    的场据此核销；仍为 False 的才是母体真缺（未核销的推迟/中止场）。
    """
    out: dict[str, dict[str, Any]] = {}
    for page_day, row in schedule:
        label = scope_label(row.league)
        if row.status not in NONFINISHED_STATUSES or label is None:
            continue
        if row.sid in out and str(out[row.sid]["page_day"]) <= page_day:
            continue
        out[row.sid] = {
            "sid": row.sid,
            "league": label,
            "kickoff_label": row.kickoff_label,
            "home": row.home,
            "away": row.away,
            "score": row.score,
            "status": row.status,
            "page_day": page_day,
            "later_finished": row.sid in finished,
        }
    return out


def _cell() -> dict[str, int]:
    return {"finished": 0, "priced": 0, "official_ids": 0, "official_confirmed": 0}


def build_core15_coverage(
    inputs: CoverageInputs, *, now: datetime | None = None
) -> Core15Coverage:
    """纯计算：三个分母 + 逐键去向（不读任何库）。"""
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    report = Core15Coverage(snapshot_at=stamp, catalog_built_at=inputs.catalog_built_at)
    report.finished_sids = len(inputs.finished)
    stop_clock: Counter[tuple[bool, bool]] = Counter()
    for sid, member in inputs.finished.items():
        competition = scope_label(member.league) or member.league
        cell = report.by_competition.setdefault(competition, _cell())
        cell["finished"] += 1
        priced = _priced_before(inputs.prices, sid, member.kickoff)
        report.priced_sids += priced
        cell["priced"] += priced
        if member.kickoff is not None:
            stop_clock[_at_nominal_stop(inputs.prices, sid, member.kickoff)] += 1
        if not priced:
            report.gaps.append(
                {
                    "key": "sid",
                    "sid": sid,
                    "league": competition,
                    "season": member.season,
                    "kickoff": member.kickoff.isoformat() if member.kickoff else None,
                    "day": member.day,
                    "phase": member.stage,
                    "reason": (
                        "no_pre_kick_complete_silver"
                        if sid in inputs.prices
                        else "no_silver_rows"
                    ),
                }
            )
    report.nominal_stop = {
        "both": stop_clock[(True, True)],
        "source_clock_only": stop_clock[(True, False)],
        "neither": stop_clock[(False, False)],
    }
    reasons: Counter[str] = Counter()
    for official in inputs.jc_face:
        competition = JC_LEAGUE_TO_SCOPE.get(official.league_jc)
        if competition is None:
            continue
        report.official_ids += 1
        row = inputs.catalog[official.match_id]
        reason, sid = classify_official(
            official, row, inputs.light, inputs.finished, inputs.prices
        )
        reasons[reason] += 1
        cell = report.by_competition.setdefault(competition, _cell())
        cell["official_ids"] += 1
        cell["official_confirmed"] += reason == REASON_CONFIRMED
        if reason != REASON_CONFIRMED:
            report.gaps.append(
                {
                    "key": "jc",
                    "jc_match_id": official.match_id,
                    "league": official.league_jc,
                    "last_change": official.last_change,
                    "reason": reason,
                    "catalog_cause": row[_CATALOG_CAUSE],
                    "score_check": row[_CATALOG_SCORE_CHECK],
                    "sid": sid,
                }
            )
    report.official_reasons = {reason: reasons[reason] for reason in OFFICIAL_REASONS}
    counts: Counter[str] = Counter()
    for row in scan_nonfinished(inputs.schedule, inputs.finished).values():
        counts[f"{row['status']}|later_finished={row['later_finished']}"] += 1
        report.gaps.append({"key": "nonfinished", **row})
    report.nonfinished = dict(sorted(counts.items()))
    return report
