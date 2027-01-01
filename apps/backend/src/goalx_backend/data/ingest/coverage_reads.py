"""
覆盖/时点审计的语料读口（DuckDB 视图查询与归档原件扫描）。

要用采集侧的解析器（日页赛程行、1X2 轨迹转换），故住 data.ingest——只有 tasks
这一层调用；纯数据类型在 :mod:`goalx_backend.data.coverage_types`，供 evaluation
按属性读而不必上翻（ADR-0008 分层契约）。全部只读。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import duckdb

from goalx_backend.data import far_rows, gold, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.coverage_types import (
    DEFAULT_MIN_DAYS,
    Member,
    OutlierSid,
    PriceClock,
    ReplayCounts,
    ScheduleMember,
)
from goalx_backend.data.ingest import srct, srct_odds

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# （duckdb 无 stub，同 srct_odds/srct_silver 先例）

_BJ = ZoneInfo("Asia/Shanghai")


def _naive_utc_from_ms(ms: int | float | None) -> datetime | None:
    """Convert DuckDB ``epoch_ms`` into naive UTC datetime (AT TIME ZONE parity)."""
    if ms is None:
        return None
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=UTC).replace(tzinfo=None)


def _beijing(ts: datetime | None) -> datetime | None:
    """DuckDB 取回的时刻 → 北京带时区（完赛语料的开球是北京 naive 墙钟）。"""
    if ts is None:
        return None
    return ts.replace(tzinfo=_BJ) if ts.tzinfo is None else ts.astimezone(_BJ)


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
            first_published=_beijing(_naive_utc_from_ms(published)),
            first_visible=_beijing(_naive_utc_from_ms(visible)),
        )
        for sid, published, visible in _rows(
            duck_con,
            """
            SELECT sid, epoch_ms(min(published_at)),
                   epoch_ms(min(greatest(published_at, observed_at))
                   FILTER (WHERE observed_at IS NOT NULL))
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


def scan_archived_schedule(store: CorpusStore) -> list[tuple[str, ScheduleMember]]:
    """归档日页全量重解析 → (日页键, 带状态的赛程成员)。零网络，逐页读放。"""
    out: list[tuple[str, ScheduleMember]] = []
    for key in store.raw_keys(srct.SRCT_PROVIDER, srct.DAY_DATASET):
        html = srct.decode_day_page(
            store.read_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, key, ext=".htm")
        )
        out.extend(
            (key, ScheduleMember(*(getattr(row, f) for f in _SCHEDULE_FIELDS)))
            for row in srct.parse_schedule_rows(html)
        )
    return out


#: ScheduleMember 的字段序（与 ingest 侧 ScheduleRow 同序同义）
_SCHEDULE_FIELDS: tuple[str, ...] = (
    "sid",
    "league",
    "kickoff_label",
    "home",
    "away",
    "score",
    "status",
)


def silver_outliers(
    duck_con: duckdb.DuckDBPyConnection, *, min_days: int = DEFAULT_MIN_DAYS
) -> list[OutlierSid]:
    """
    Silver 里距开球超过 ``min_days`` 天的事件，按 (sid, market) 聚合。

    远期判据与读侧隔离同一谓词形状（:func:`goalx_backend.data.far_rows.far_predicate`
    ）——审计数出来的，就是读口隔离掉的那一类行。
    """
    far = far_rows.far_predicate(
        "epoch_ms(published_at)",
        "epoch_ms(kickoff)",
        far_ms=min_days * far_rows.MS_PER_DAY,
    )
    rows = duck_con.execute(
        f"""
        SELECT sid, market, coalesce(any_value(competition), '') AS competition,
               count(*) AS far_rows,
               epoch_ms(min(published_at)) AS first_far,
               epoch_ms(max(published_at)) AS last_far,
               epoch_ms(any_value(kickoff)) AS kickoff
        FROM odds_change_event
        WHERE {far}
        GROUP BY sid, market
        ORDER BY sid, market
        """  # noqa: S608 谓词=模块内字面量，阈值=模块常量取整
    ).fetchall()
    return [
        OutlierSid(
            sid=str(sid),
            market=str(market),
            competition=str(competition),
            far_rows=int(far_rows),
            first_far=cast("datetime", _naive_utc_from_ms(first_far)),
            last_far=cast("datetime", _naive_utc_from_ms(last_far)),
            kickoff=_naive_utc_from_ms(kickoff),
        )
        for sid, market, competition, far_rows, first_far, last_far, kickoff in rows
    ]


def silver_kickoff_ms_by_sid(
    duck_con: duckdb.DuckDBPyConnection, sids: set[str]
) -> dict[str, int]:
    """这些 sid 在 Silver 里的开球（北京钟面毫秒）；无开球行不入。"""
    sql = (
        "SELECT sid, epoch_ms(any_value(kickoff)) FROM odds_change_event"
        " WHERE sid IN (SELECT unnest(?)) GROUP BY sid"
    )
    rows = duck_con.execute(sql, [sorted(sids)]).fetchall()
    return {
        str(sid): srct_odds.beijing_ms(cast("datetime", _naive_utc_from_ms(kickoff_ms)))
        for sid, kickoff_ms in rows
        if kickoff_ms is not None
    }


def gold_rows_for_sids(duck_con: duckdb.DuckDBPyConnection, sids: set[str]) -> int:
    """Gold 特征面里落在这些 sid 上的行数（训练特征暴露面）。"""
    if not sids:
        return 0
    sql = "SELECT count(*) FROM match_features WHERE sid IN (SELECT unnest(?))"
    row = duck_con.execute(sql, [sorted(sids)]).fetchone()
    return cast("int", row[0]) if row is not None else 0


def standings_sids(
    con: duckdb.DuckDBPyConnection | sqlite3.Connection,
) -> set[str]:
    """运行面 prematch_standings 里有行的 sid（支持标准库 sqlite3 或 DuckDB 读口）。"""
    if isinstance(con, sqlite3.Connection):
        return {
            str(row[0])
            for row in con.execute("SELECT DISTINCT sid FROM prematch_standings")
        }
    return {
        str(sid)
        for (sid,) in _rows(
            con, "SELECT DISTINCT sid FROM goalx_catalog.prematch_standings"
        )
    }


def standings_state(
    con: duckdb.DuckDBPyConnection | sqlite3.Connection,
) -> dict[str, Any] | None:
    """运行面记下的最近一次积分榜派生现态（face_derive_state.stats；从未派生=None）。"""
    if isinstance(con, sqlite3.Connection):
        row = con.execute(
            "SELECT stats FROM face_derive_state WHERE face = 'prematch_standings'"
        ).fetchone()
        if row is None or row[0] is None:
            return None
        loaded_sq: object = json.loads(str(row[0]))
        return (
            cast("dict[str, Any]", loaded_sq) if isinstance(loaded_sq, dict) else None
        )
    rows = _rows(
        con,
        "SELECT stats FROM goalx_catalog.face_derive_state "
        "WHERE face = 'prematch_standings'",
    )
    if not rows or rows[0][0] is None:
        return None
    loaded: object = json.loads(str(rows[0][0]))
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


def gold_meta(store: CorpusStore) -> dict[str, Any]:
    """Gold 特征面 ``_meta.json``（缺席/坏体=空 dict）。"""
    path = store.gold_path(gold.GOLD_PROVIDER, gold.GOLD_DATASET) / "_meta.json"
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def fixture_kickoff_ms_by_sid(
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


def day_catalog_kickoff_ms_by_sid(
    duck_con: duckdb.DuckDBPyConnection, sids: list[str]
) -> dict[str, int]:
    """
    这些 sid 在全赛事日页目录里的开球（北京墙钟 → epoch 毫秒）；无开球的不入。

    quant-data-repair 票 03 全历史对账用：复审「五市全格 69,559」的母体开球取自
    ``day_catalog``（与 ``fixture_kickoff_ms_by_sid`` 的完赛语料开球是两个来源），
    要复现那个数就得用同一个来源。
    """
    sql = (
        "SELECT sid, kickoff FROM day_catalog"
        " WHERE sid IN (SELECT unnest(?)) AND kickoff IS NOT NULL"
    )
    out: dict[str, int] = {}
    for sid, kickoff in cast(
        "list[tuple[str, datetime]]", duck_con.execute(sql, [sids]).fetchall()
    ):
        moment = _beijing(kickoff)
        if moment is not None:
            out[str(sid)] = int(moment.timestamp() * 1000)
    return out


def replay_outlier(
    store: CorpusStore, sids: set[str], kickoffs: dict[str, int]
) -> dict[str, ReplayCounts]:
    """
    这些 sid 的现行 bronze 信封按当前转换重放（一次全文件扫；每 sid 只留最后一封）。

    ``kickoffs`` 给开球毫秒（取不到的 sid 按无锚重放——那就只剩隔离行数有意义）。
    """
    latest: dict[str, dict[str, object]] = {}
    for env in silver.iter_bronze_envelopes_for_sids(
        store,
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        set(sids),
    ):
        latest[str(env["sid"])] = env
    out: dict[str, ReplayCounts] = {}
    for sid in sorted(sids):
        counts = ReplayCounts(envelopes=1 if sid in latest else 0)
        env = latest.get(sid)
        if env is not None:
            report = srct_odds.SilverOddsReport()
            kickoff_ms = kickoffs.get(sid)
            rows = srct_odds.kept_1x2_event_rows(env, kickoff_ms, report)
            counts.events = len(rows)
            counts.undated_rows = report.bad_time_rows
            counts.legacy_rows = report.legacy_rows_1x2
            published = [cast("int", row["published_at"]) for row in rows]
            if kickoff_ms is not None:
                counts.far_rows = sum(
                    1 for ms in published if far_rows.is_far(ms, kickoff_ms)
                )
                counts.post_kickoff_rows = sum(1 for ms in published if ms > kickoff_ms)
        out[sid] = counts
    return out
