"""
源T 欧赔时点审计（quant-data-repair-20261128 票 01/04）。

复审发现：已发布的 1X2 轨迹里有 173 个 sid、1,463 条距开球超过 300 天的变价
事件——旧七列行（无年份）为满足「不晚于开球」被回推一年（1878156：开球后
02:01 的赛后价写成上一年同分的赛前价）。本模块只读回答两问：

1. **现在有多少**：Silver ``odds_change_event`` 里距开球异常远的事件，逐 sid
   列出并点名下游暴露面（冻结基准行、Gold 特征行、各自的数据集版本）。
   语料查询在 :mod:`goalx_backend.data.coverage_reads`。
2. **重放后还剩多少**（``replay_outlier``）：把这些 sid 的现行 bronze 信封按
   当前转换重算一遍，对照修复前后的远期行数、开球后行数与隔离行数。

修复本体在 :mod:`goalx_backend.data.ingest.srct_odds`（v4 源页自述定年）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, cast

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.coverage_reads import DEFAULT_MIN_DAYS, OutlierSid
from goalx_backend.data.ingest import srct, srct_odds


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
