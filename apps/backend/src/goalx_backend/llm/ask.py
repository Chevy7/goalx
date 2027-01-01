r"""
追问 analyst（v4 Ticket 04）：原生 AsyncOpenAI 流式 SSE 帧（只引已存证情报）。

SSE JSON 帧契约：
- ``data: {"type":"delta","delta":"..."}\n\n``
- ``data: {"type":"done",...}\n\n``
- ``data: {"type":"error","message":"..."}\n\n``

无情报场次不调模型，直接走诚实降级话术（零成本）；断开/失败路径 usage 未定
不记账。追问不落任何预测/证据工件（advisory 层）。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import cast

import anyio
from loguru import logger
from openai.types.chat import ChatCompletionMessageParam

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.results import record_cost
from goalx_backend.llm.client import (
    COST_CATEGORY,
    Purpose,
    async_openai_client,
    estimate_cost_cny,
    resolve_ask_model,
)
from goalx_backend.llm.store import intel_for_fixture

_ASK_MAX_TOKENS = 3000
_ASK_TEMPERATURE = 0.3
_NO_INTEL_MESSAGE = (
    "本场暂无已存证情报——我不能引用不存在的信息回答概率问题（不装懂）。"
    "可以先看研究页的赔率与共识数字；等 scout 采集到情报后再来追问。"
)


def _sse_frame(payload: dict[str, object]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _message_text(content: object) -> str:
    """Extract plain text from string or segmented message content."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in cast(list[object], content):
            part = cast(dict[str, object], item) if isinstance(item, dict) else None
            if part is None:
                continue
            text = part.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        return "\n".join(parts).strip()
    return ""


def extract_question(messages: Sequence[object]) -> str:
    """Extract the last user message text from legacy ``messages`` payloads."""
    for message in reversed(list(messages)):
        role = (
            message.get("role")
            if isinstance(message, dict)
            else getattr(message, "role", None)
        )
        if role == "user":
            content = (
                message.get("content")
                if isinstance(message, dict)
                else getattr(message, "content", None)
            )
            return _message_text(content)
    return ""


def _intel_lines(intels: list[sqlite3.Row]) -> list[str]:
    return [
        "- [{}] {}（来源 {}，采集 {}）".format(
            r["kind"], r["text"], r["source"], r["collected_at"]
        )
        for r in intels
    ]


def _user_prompt(info: sqlite3.Row, intels: list[sqlite3.Row], question: str) -> str:
    lines = [
        "场次：{} {} vs {}，开球 {}".format(
            info["competition_name"],
            info["home_name"],
            info["away_name"],
            info["kickoff_utc"],
        ),
        "该场已存证情报（只能引用这些，回答时带来源与时点）：",
        *_intel_lines(intels),
        "",
        f"用户问题：{question}",
    ]
    return "\n".join(lines)


_ASK_SYSTEM_PROMPT = (
    "你是足球量化系统的高级分析师 analyst，回答用户对某场比赛的追问。"
    "证据边界：只引用给定情报清单里的内容，引用时带来源与采集时点；"
    "情报之外的任何事实不得编造。回答用中文：先给结论，再给依据，"
    "最后明确指出当前证据的弱点（覆盖面/时点新鲜度/可信度）。"
)


async def _create_completion_stream(
    settings: Settings,
    model_name: str,
    messages: list[ChatCompletionMessageParam],
) -> object:
    client = async_openai_client(settings)
    return await client.chat.completions.create(
        model=model_name,
        messages=messages,
        max_tokens=_ASK_MAX_TOKENS,
        temperature=_ASK_TEMPERATURE,
        stream=True,
        stream_options={"include_usage": True},
    )


async def _consume_completion_stream(
    stream: object,
    fixture_id: int,
    usage_out: dict[str, int],
) -> AsyncIterator[str]:
    completed = False
    try:
        async for chunk in cast("AsyncIterator[object]", stream):
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                usage_out["prompt_tokens"] = int(
                    getattr(usage, "prompt_tokens", 0) or 0
                )
                usage_out["completion_tokens"] = int(
                    getattr(usage, "completion_tokens", 0) or 0
                )
            choices = getattr(chunk, "choices", None) or []
            if choices:
                delta_obj = getattr(choices[0], "delta", None)
                content = getattr(delta_obj, "content", None)
                if isinstance(content, str) and content:
                    yield _sse_frame({"type": "delta", "delta": content})
        completed = True
    finally:
        if not completed:
            close_fn = getattr(stream, "close", None)
            if callable(close_fn):
                res = close_fn()
                if hasattr(res, "__await__"):
                    await res
            logger.warning(
                "ask-analyst 流中断：上游生成已取消（fixture={}）", fixture_id
            )


async def ask_analyst_events(
    conn: sqlite3.Connection,
    settings: Settings,
    fixture_id: int,
    question: str,
    *,
    thread_id: str | None = None,
    model_name: str | None = None,
    now: str | None = None,
) -> AsyncIterator[str]:
    """Stream SSE JSON frames (``delta`` / ``done`` / ``error``) for one question."""
    del thread_id
    moment = now or datetime.now(UTC).isoformat(timespec="seconds")
    try:
        intels = await anyio.to_thread.run_sync(
            lambda: intel_for_fixture(conn, fixture_id, as_of=moment)
        )
        if not intels:
            yield _sse_frame({"type": "delta", "delta": _NO_INTEL_MESSAGE})
            yield _sse_frame({"type": "done", "degraded": "no_intel"})
            return

        resolved_model = model_name or await anyio.to_thread.run_sync(
            resolve_ask_model, conn, settings
        )
        info = await anyio.to_thread.run_sync(
            fx_store.fixture_team_info, conn, fixture_id
        )
        if info is None:
            raise ValueError(f"fixture {fixture_id} 无对阵信息")

        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": _ASK_SYSTEM_PROMPT},
            {"role": "user", "content": _user_prompt(info, intels, question)},
        ]
        stream = await _create_completion_stream(settings, resolved_model, messages)
        usage_out = {"prompt_tokens": 0, "completion_tokens": 0}
        async for frame in _consume_completion_stream(stream, fixture_id, usage_out):
            yield frame

        prompt_tokens = usage_out["prompt_tokens"]
        completion_tokens = usage_out["completion_tokens"]
        total_tokens = prompt_tokens + completion_tokens

        def _persist_cost() -> None:
            record_cost(
                conn,
                COST_CATEGORY,
                units=float(total_tokens),
                amount_cny=estimate_cost_cny(
                    resolved_model, prompt_tokens, completion_tokens
                ),
                note=f"{resolved_model}/coding/{Purpose.ASK.value}",
                meta={
                    "model": resolved_model,
                    "surface": "coding",
                    "purpose": Purpose.ASK.value,
                    "fixture_id": fixture_id,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                },
            )
            conn.commit()

        await anyio.to_thread.run_sync(_persist_cost)
        yield _sse_frame(
            {
                "type": "done",
                "recorded_at": moment,
                "model": resolved_model,
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
            }
        )
    except Exception as exc:
        yield _sse_frame({"type": "error", "message": f"追问失败：{exc}"})
