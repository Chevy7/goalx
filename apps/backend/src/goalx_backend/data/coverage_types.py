"""
覆盖/时点审计的纯数据类型（无任何 ingest 依赖——evaluation/betting 可直接用）。

读口在 :mod:`goalx_backend.data.ingest.coverage_reads`（要解析归档原件，属采集侧）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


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
class ScheduleMember:
    """
    归档日页里的一行赛程成员（带状态）。

    供 evaluation 侧按属性读，免其上翻到 data.ingest（分层契约）。
    """

    sid: str
    league: str
    kickoff_label: str
    home: str
    away: str
    score: str | None
    status: str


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


#: 距开球异常远的默认阈值（天）
DEFAULT_MIN_DAYS = 300
