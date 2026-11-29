"""
源T 欧赔时点审计（quant-data-repair-20261128 票 01/04）。

复审发现：已发布的 1X2 轨迹里有 173 个 sid、1,463 条距开球超过 300 天的变价
事件——旧七列行（无年份）为满足「不晚于开球」被回推一年（1878156：开球后
02:01 的赛后价写成上一年同分的赛前价）。本模块只读回答两问：

1. **现在有多少**：Silver ``odds_change_event`` 里距开球异常远的事件，逐 sid
   列出并点名下游暴露面（冻结基准行、Gold 特征行、各自的数据集版本）。
   语料查询在 :mod:`goalx_backend.data.coverage_reads`。
2. **重放后还剩多少**（``data.coverage_reads.replay_outlier``）：把这些 sid 的
   现行 bronze 信封按当前转换重算一遍，对照修复前后的远期行数、开球后行数与
   隔离行数。

修复本体在 :mod:`goalx_backend.data.ingest.srct_odds`（v4 源页自述定年）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from goalx_backend.data.coverage_types import (
    OutlierSid,
    ReplayCounts,
)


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
