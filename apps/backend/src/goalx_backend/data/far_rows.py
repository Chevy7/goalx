"""
「远期行」判据与读侧隔离记账（quant-data-repair 票 01）。

复审在已发布的 1X2 轨迹里查出 173 个 sid、1,463 条距开球超过 300 天的变价
事件：旧七列行（无年份）为满足「不晚于开球」被回推一年，开球后的赛后价成了
上一年同分的「赛前价」。修复本体是全量重定年（``srct_odds`` v4），但读侧此前
没有护栏——同类异常再进入 Silver 时，赛前 as-of 读口照常把它当赛前价取用，
补数只会扩大回测污染。本模块是读侧隔离的单一出处（data 叶子，零依赖）：

- **判据**（:data:`FAR_MS` / :func:`is_far` / :func:`far_predicate`）：源发布
  时刻早于开球 ``coverage_types.DEFAULT_MIN_DAYS`` 天以上；与审计口
  ``data.ingest.coverage_reads.silver_outliers`` 同一把尺。
- **记账**（:func:`isolation_ledger` / :func:`note_isolated`）：被隔离的行数
  与 sid 具名带出——读口默认隔离，但绝不无声吞掉；没有报告接住时至少留一条
  告警日志。

隔离只看这一件事。开球缺行（孤儿场）或发布时刻缺行都判不了，按不隔离处理
（不凭空造缺席）。修复后的正常形态——赛后价落在开球之后——不触发：它们的
``published_at`` 晚于开球，本就过不了赛前资格线。

消费读口（都默认隔离）：Silver as-of 四口（``quote_evidence``）、青铜重放
（``ingest.srct_asof``）、Gold 轨迹收盘与切片（``gold``）、门②锚价
（``corpus_gate``）、书商收盘对齐件（``close_alignment``）。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from loguru import logger

from goalx_backend.data.coverage_types import DEFAULT_MIN_DAYS

#: 一天的毫秒数
MS_PER_DAY = 86_400_000
#: 远期阈值（毫秒）：published 早于 kickoff 超过它即隔离
FAR_MS = DEFAULT_MIN_DAYS * MS_PER_DAY
#: 报告里逐 sid 留名的上限（总数另计——列表有界，计数不截断）
MAX_REPORT_SIDS = 50

#: ``isolated_far`` 报告的键集（数量 + sid 总数 + 有界 sid 清单）
ISOLATED_FAR = "isolated_far"


def is_far(published_ms: int | None, kickoff_ms: int | None) -> bool:
    """青铜重放行（毫秒）的远期判定；任一侧缺席=判不了=不隔离。"""
    if published_ms is None or kickoff_ms is None:
        return False
    return kickoff_ms - published_ms > FAR_MS


def far_predicate(
    published_ms_sql: str, kickoff_ms_sql: str, *, far_ms: int = FAR_MS
) -> str:
    """
    DuckDB 远期谓词；两个入参是**毫秒**的 SQL 表达式（如 ``epoch_ms(published_at)``）。

    判不了（任一侧 NULL）恒为 FALSE——调用方用 ``NOT <谓词>`` 保留行时，
    三值逻辑下 NULL 会被滤掉，孤儿场会整场消失，故这里把 NULL 压成 FALSE。
    ``far_ms`` 供审计口按自定阈值复用同一谓词形状。两个入参只接受模块内
    字面量（列名/CTE 列），不拼用户输入。
    """
    return (
        f"({kickoff_ms_sql} IS NOT NULL"
        f" AND coalesce({kickoff_ms_sql} - {published_ms_sql} > {int(far_ms)}, FALSE))"
    )


#: Silver 事件表上的远期谓词（行自带的冗余 kickoff 列）
FAR_EVENT_SQL = far_predicate("epoch_ms(published_at)", "epoch_ms(kickoff)")


@dataclass
class IsolationLedger:
    """
    一次读取范围内被隔离的远期行：行数与逐 sid 行数。

    ``parent``=外层账本（嵌套时逐笔上报，外层看到的是各内层的合计）。
    """

    rows: int = 0
    by_sid: dict[str, int] = field(default_factory=dict)
    parent: IsolationLedger | None = field(default=None, repr=False, compare=False)

    def note(self, sid: str | None, rows: int) -> None:
        """记一笔（``rows<=0`` 不记：零隔离不产生噪声条目）。"""
        if rows <= 0:
            return
        self.rows += rows
        if sid is not None:
            self.by_sid[sid] = self.by_sid.get(sid, 0) + rows
        if self.parent is not None:
            self.parent.note(sid, rows)

    def report(self) -> dict[str, object]:
        """``isolated_far`` 报告体（零隔离也给显式的 0——「查过为零」≠「没查」）。"""
        return {
            "rows": self.rows,
            "sids_total": len(self.by_sid),
            "sids": sorted(self.by_sid)[:MAX_REPORT_SIDS],
        }


_ledger: ContextVar[IsolationLedger | None] = ContextVar(
    "far_isolation_ledger", default=None
)


@contextmanager
def isolation_ledger() -> Generator[IsolationLedger]:
    """
    接住这段读取里各读口的隔离记账（报告面用）。

    上下文变量而非显式参数：读口嵌在 ``eu_consensus_asof`` 之类四五层深的
    调用链里，逐层穿参会动一串公开签名；上下文变量按线程/任务隔离，API 线程
    池里各请求互不串账。没有活跃账本时读口只留告警日志。嵌套时内层账本
    逐笔上报外层（外层=各内层合计）。
    """
    ledger = IsolationLedger(parent=_ledger.get())
    token = _ledger.set(ledger)
    try:
        yield ledger
    finally:
        _ledger.reset(token)


def note_isolated(sid: str | None, rows: int, *, where: str) -> None:
    """读口隔离了 ``rows`` 行远期行：入账本（如有）并留告警（恒留）。"""
    if rows <= 0:
        return
    ledger = _ledger.get()
    if ledger is not None:
        ledger.note(sid, rows)
    logger.warning(
        "读侧隔离远期行 isolated_far：where={} sid={} rows={}"
        + "（published_at 早于开球 {} 天以上）",
        where,
        sid,
        rows,
        DEFAULT_MIN_DAYS,
    )
