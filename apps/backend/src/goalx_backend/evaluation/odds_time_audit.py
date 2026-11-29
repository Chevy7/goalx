"""
源T 欧赔时点审计（quant-data-repair-20261128 票 01/04）。

复审发现：已发布的 1X2 轨迹里有 173 个 sid、1,463 条距开球超过 300 天的变价
事件——旧七列行（无年份）为满足「不晚于开球」被回推一年（1878156：开球后
02:01 的赛后价写成上一年同分的赛前价）。本模块只读回答两问：

1. **现在有多少**：Silver ``odds_change_event`` 里距开球异常远的事件，逐 sid
   列出并点名下游暴露面（冻结基准行、Gold 特征行、各自的数据集版本）。
2. **重放后还剩多少**（``replay``）：把这些 sid 的现行 bronze 信封按当前转换
   重算一遍，对照修复前后的远期行数、开球后行数与隔离行数。

修复本体在 :mod:`goalx_backend.data.ingest.srct_odds`（v4 源页自述定年）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, cast

import duckdb

from goalx_backend.data import gold, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_odds

DEFAULT_MIN_DAYS = 300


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


@dataclass
class ReplayCounts:
    """一个 sid 按当前转换重放后的计数。"""

    events: int = 0
    far_rows: int = 0
    post_kickoff_rows: int = 0
    undated_rows: int = 0
    legacy_rows: int = 0
    envelopes: int = 0


@dataclass
class OddsTimeAudit:
    """一次时点审计（纯数据；``to_dict`` 出报告）。"""

    snapshot_at: str
    min_days: int
    silver_version: str
    silver_built_at: str
    outliers: list[OutlierSid] = field(default_factory=list)
    downstream: dict[str, Any] = field(default_factory=dict)
    replay: dict[str, ReplayCounts] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """报告字典（附异常 sid 数与行数两个汇总）。"""
        out: dict[str, Any] = {
            **asdict(self),
            "outlier_sids": len({row.sid for row in self.outliers}),
            "outlier_rows": sum(row.far_rows for row in self.outliers),
        }
        return out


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
                    1
                    for ms in published
                    if kickoff_ms - ms > DEFAULT_MIN_DAYS * 86_400_000
                )
                counts.post_kickoff_rows = sum(1 for ms in published if ms > kickoff_ms)
        out[sid] = counts
    return out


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
