"""
覆盖/时点审计的语料读口（ADR-0008：DuckDB 视图与语料树的 SQL/读取归 data 包）。

evaluation 侧的 15 项硬验收审计（``evaluation.core15_coverage``）与欧赔时点
审计（``evaluation.odds_time_audit``）只做纯计算；对 fixture_universe /
day_catalog / odds_change_event / match_features 四个语料视图的查询、以及归档
日页的扫描集中在本模块。全部只读。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data import gold
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_odds
from goalx_backend.data.ingest.srct import ScheduleRow

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# （duckdb 无 stub，同 srct_odds/srct_silver 先例）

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
    light_sql = (
        "SELECT count(DISTINCT sid) FROM day_catalog"
        " WHERE league IN (SELECT unnest(?))"
        " AND sid NOT IN (SELECT sid FROM fixture_universe)"
    )
    deep_sql = (
        "SELECT count(*) FROM fixture_universe WHERE sid NOT IN ("
        "SELECT sid FROM day_catalog WHERE league IN (SELECT unnest(?)))"
    )
    light_only = duck_con.execute(light_sql, [scope_labels]).fetchone()
    depth_only = duck_con.execute(deep_sql, [scope_labels]).fetchone()
    return (
        cast("int", light_only[0]) if light_only is not None else 0,
        cast("int", depth_only[0]) if depth_only is not None else 0,
    )


def scan_archived_schedule(store: CorpusStore) -> list[tuple[str, ScheduleRow]]:
    """归档日页全量重解析 → (日页键, 带状态的赛程行)。零网络，逐页读放。"""
    out: list[tuple[str, ScheduleRow]] = []
    for key in store.raw_keys(srct.SRCT_PROVIDER, srct.DAY_DATASET):
        html = srct.decode_day_page(
            store.read_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, key, ext=".htm")
        )
        out.extend((key, row) for row in srct.parse_schedule_rows(html))
    return out


@dataclass(frozen=True)
class OutlierSid:
    """一个 sid 在一个盘口上的远期事件组。"""

    sid: str
    market: str
    competition: str
    far_rows: int
    first_far: datetime
    last_far: datetime
    kickoff: datetime | None


#: 距开球异常远的默认阈值（天）
DEFAULT_MIN_DAYS = 300


def silver_outliers(
    duck_con: duckdb.DuckDBPyConnection, *, min_days: int = DEFAULT_MIN_DAYS
) -> list[OutlierSid]:
    """Silver 里距开球超过 ``min_days`` 天的事件，按 (sid, market) 聚合。"""
    rows = duck_con.execute(
        """
        SELECT sid, market, coalesce(any_value(competition), '') AS competition,
               count(*) AS far_rows,
               min(published_at) AS first_far, max(published_at) AS last_far,
               any_value(kickoff) AS kickoff
        FROM odds_change_event
        WHERE kickoff IS NOT NULL
          AND date_diff('millisecond', published_at, kickoff)
              > CAST(? AS BIGINT) * 86_400_000
        GROUP BY sid, market
        ORDER BY sid, market
        """,
        [min_days],
    ).fetchall()
    return [
        OutlierSid(
            sid=str(sid),
            market=str(market),
            competition=str(competition),
            far_rows=int(far_rows),
            first_far=first_far,
            last_far=last_far,
            kickoff=kickoff,
        )
        for sid, market, competition, far_rows, first_far, last_far, kickoff in rows
    ]


def kickoff_ms_by_sid(
    duck_con: duckdb.DuckDBPyConnection, sids: set[str]
) -> dict[str, int]:
    """这些 sid 在 Silver 里的开球（北京钟面毫秒）；无开球行不入。"""
    sql = (
        "SELECT sid, any_value(kickoff) FROM odds_change_event"
        " WHERE sid IN (SELECT unnest(?)) GROUP BY sid"
    )
    rows = duck_con.execute(sql, [sorted(sids)]).fetchall()
    return {
        str(sid): srct_odds.beijing_ms(kickoff)
        for sid, kickoff in cast("list[tuple[object, datetime | None]]", rows)
        if kickoff is not None
    }


def gold_rows_for_sids(duck_con: duckdb.DuckDBPyConnection, sids: set[str]) -> int:
    """Gold 特征面里落在这些 sid 上的行数（训练特征暴露面）。"""
    if not sids:
        return 0
    sql = "SELECT count(*) FROM match_features WHERE sid IN (SELECT unnest(?))"
    row = duck_con.execute(sql, [sorted(sids)]).fetchone()
    return cast("int", row[0]) if row is not None else 0


def gold_meta(store: CorpusStore) -> dict[str, Any]:
    """Gold 特征面 ``_meta.json``（缺席/坏体=空 dict）。"""
    path = store.gold_path(gold.GOLD_PROVIDER, gold.GOLD_DATASET) / "_meta.json"
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def final_scores_by_sid(
    duck_con: duckdb.DuckDBPyConnection, sids: list[str]
) -> dict[str, tuple[int, int]]:
    """这些 sid 的完场比分（主, 客）；无比分或不在完赛语料的不入。"""
    sql = (
        "SELECT sid, home_goals, away_goals FROM fixture_universe"
        " WHERE sid IN (SELECT unnest(?)) AND home_goals IS NOT NULL"
        " AND away_goals IS NOT NULL"
    )
    return {
        sid: (home, away)
        for sid, home, away in cast(
            "list[tuple[str, int, int]]",
            duck_con.execute(sql, [sids]).fetchall(),
        )
    }


def kickoff_ms_by_sids(
    duck_con: duckdb.DuckDBPyConnection, sids: list[str]
) -> dict[str, int]:
    """这些 sid 的开球（北京墙钟 → epoch 毫秒）；无开球的不入。"""
    sql = (
        "SELECT sid, kickoff FROM fixture_universe"
        " WHERE sid IN (SELECT unnest(?)) AND kickoff IS NOT NULL"
    )
    out: dict[str, int] = {}
    for sid, kickoff in cast(
        "list[tuple[str, datetime]]", duck_con.execute(sql, [sids]).fetchall()
    ):
        moment = _beijing(kickoff)
        if moment is not None:
            out[sid] = int(moment.timestamp() * 1000)
    return out
