"""
事件触发式结构化情报提炼与强制引用护栏（Ticket 17 / Rule D-2）。

按 D-2 裁决：停用日常全量 LLM 三项概率扫盘，仅在以下三类高杠杆事件下
唤醒结构化 ``EvidenceSummary`` 提炼，并强制要求至少一条带时间与哈希的
``IntelObservation`` 原文引用（拒绝无证据编造）：
1. ``knockout_or_final_round_incentive``：杯赛/瑞士轮末轮或收官轮博弈激励；
2. ``lineup_value_drop_ge_15pct``：开球前 ``-75m`` 官方首发身价折损 ``>= 15%``；
3. ``cross_source_divergence``：定价核与竞彩盘面存在显著异常 ``Divergence``。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from goalx_backend.llm.gate import _JS_ROUTE_THRESHOLD

LINEUP_DROP_TRIGGER_PCT = 15.0
# 复用 gate.py 单源 JS 散度路由阈值（ml vs llm base-2 JS）
JS_DIVERGENCE_THRESHOLD = _JS_ROUTE_THRESHOLD
MAX_HINT_DELTA_S = 0.25
MAX_HINT_DELTA_TAU = 0.30


@dataclass(frozen=True)
class EventTriggerContext:
    """事件触发门控输入上下文。"""

    fixture_id: str
    is_knockout_or_final_round: bool = False
    lineup_value_drop_pct: float | None = None
    cross_source_divergence: float | None = None


@dataclass(frozen=True)
class EventTriggerDecision:
    """事件触发门控结论。"""

    triggered: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class IntelObservationRef:
    """强制引用的底层情报观测凭证（含来源、时间与原文哈希）。"""

    source: str
    observed_at: datetime
    snippet: str
    content_hash: str

    @classmethod
    def from_snippet(
        cls, *, source: str, observed_at: datetime, snippet: str
    ) -> IntelObservationRef:
        """从原始文本构造带 SHA-256 存证的情报引用。"""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("observed_at 必须为带时区时间戳")
        cleaned = snippet.strip()
        if not cleaned:
            raise ValueError("snippet 不能为空")
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        return cls(
            source=source.strip(),
            observed_at=observed_at.astimezone(UTC),
            snippet=cleaned,
            content_hash=digest,
        )


@dataclass(frozen=True)
class EvidenceSummary:
    """结构化事件冲击摘要（未过独立时间外折证明前仅作人工复核提示）。"""

    fixture_id: str
    trigger_reasons: tuple[str, ...]
    citations: tuple[IntelObservationRef, ...]
    suggested_delta_s: float
    suggested_delta_tau: float
    summary_text: str
    live_track_applied: bool = False


def should_trigger_event_intel(ctx: EventTriggerContext) -> EventTriggerDecision:
    """判定是否命中三类高杠杆事件触发门（常规联赛日常场次恒返回 False）。"""
    reasons: list[str] = []
    if ctx.is_knockout_or_final_round:
        reasons.append("knockout_or_final_round_incentive")
    if (
        ctx.lineup_value_drop_pct is not None
        and ctx.lineup_value_drop_pct >= LINEUP_DROP_TRIGGER_PCT
    ):
        reasons.append("lineup_value_drop_ge_15pct")
    if (
        ctx.cross_source_divergence is not None
        and abs(ctx.cross_source_divergence) > JS_DIVERGENCE_THRESHOLD
    ):
        reasons.append("cross_source_divergence")
    return EventTriggerDecision(triggered=bool(reasons), reasons=tuple(reasons))


def build_grounded_evidence_summary(
    ctx: EventTriggerContext,
    citations: Sequence[IntelObservationRef],
    *,
    summary_text: str,
    suggested_delta_s: float = 0.0,
    suggested_delta_tau: float = 0.0,
) -> EvidenceSummary:
    """
    构建强制带原文引用的 ``EvidenceSummary``（无触发或零引用一律拒收）。

    默认 ``live_track_applied=False``：经独立 OOS 验证前绝不自动改写主轨概率。
    """
    decision = should_trigger_event_intel(ctx)
    if not decision.triggered:
        raise ValueError("未命中三类高杠杆事件触发门，拒绝生成例行 LLM 摘要")
    if not citations:
        raise ValueError("缺少强制引用的 IntelObservation，拒绝生成无证据摘要")
    text = summary_text.strip()
    if not text:
        raise ValueError("summary_text 不能为空")
    ds = max(-MAX_HINT_DELTA_S, min(MAX_HINT_DELTA_S, suggested_delta_s))
    dt = max(-MAX_HINT_DELTA_TAU, min(MAX_HINT_DELTA_TAU, suggested_delta_tau))
    return EvidenceSummary(
        fixture_id=ctx.fixture_id,
        trigger_reasons=decision.reasons,
        citations=tuple(citations),
        suggested_delta_s=round(ds, 4),
        suggested_delta_tau=round(dt, 4),
        summary_text=text,
        live_track_applied=False,
    )
