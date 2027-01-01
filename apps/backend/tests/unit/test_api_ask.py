"""原生 SSE 追问端点测试（v4 Ticket 04）：delta/done/error 帧、降级、熔断与取消。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data.results import record_cost
from goalx_backend.db import connect, migrate
from goalx_backend.llm.store import IntelDraft, insert_intel_observation
from goalx_backend.main import create_app

_KICKOFF = "2026-09-26T19:00:00+00:00"


def _seed_fixture(conn: sqlite3.Connection, fixture_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO competitions (name, tier, created_at)"
        " VALUES ('英超', 'tier1', '2026-09-01T00:00:00+00:00')"
    )
    comp_id = conn.execute(
        "SELECT id FROM competitions WHERE name = '英超'"
    ).fetchone()["id"]
    ids = {}
    for name in (f"主{fixture_id}", f"客{fixture_id}"):
        cur = conn.execute(
            "INSERT INTO teams (canonical_name, created_at)"
            " VALUES (?, '2026-09-01T00:00:00+00:00')",
            (name,),
        )
        ids[name] = cur.lastrowid
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id) VALUES (?, ?, ?, ?, ?)",
        (fixture_id, comp_id, _KICKOFF, ids[f"主{fixture_id}"], ids[f"客{fixture_id}"]),
    )


def _legacy_messages(question: str) -> dict[str, object]:
    return {
        "threadId": "fixture-1",
        "messages": [{"id": "m1", "role": "user", "content": question}],
    }


def _parse_sse_frames(raw: str) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    for block in raw.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                frames.append(json.loads(line[6:]))
    return frames


class _FakeStream:
    def __init__(self, *, hang: bool = False) -> None:
        self._hang = hang
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        yield SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="依据伤停情报，"))],
            usage=None,
        )
        if self._hang:
            await asyncio.sleep(30)
            return
        yield SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content="主队胜率承压。证据弱点：仅一条情报。"
                    )
                )
            ],
            usage=None,
        )
        yield SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        )


@pytest.fixture
def ask_client(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db_path = tmp_path / "ask-test.db"
    conn = connect(db_path)
    migrate(conn)
    _seed_fixture(conn, 1)
    _seed_fixture(conn, 2)
    insert_intel_observation(
        conn,
        1,
        IntelDraft(
            kind="formation",
            text="主队主力中卫伤缺",
            source="okooo formation",
            collected_at="2026-09-26T09:00:00+00:00",
            collector="okooo",
            raw_payload={"side": "home"},
        ),
    )
    conn.commit()
    conn.close()
    settings = Settings(db_path=db_path, glm_api_key="test-key")
    with TestClient(create_app(settings=settings)) as client:
        yield client, db_path


def test_ask_streams_native_sse_and_records_cost(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = ask_client
    import goalx_backend.llm.ask as ask_mod

    holder: dict[str, _FakeStream] = {}

    async def _fake_stream(*args: object, **kwargs: object) -> _FakeStream:
        holder["s"] = _FakeStream()
        return holder["s"]

    monkeypatch.setattr(ask_mod, "_create_completion_stream", _fake_stream)

    with client.stream(
        "POST", "/api/v1/fixtures/1/ask", json={"question": "主队能赢吗？"}
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        frames = _parse_sse_frames("".join(chunk for chunk in resp.iter_text()))
    assert [f["type"] for f in frames] == ["delta", "delta", "done"]
    assert "依据伤停情报，" in str(frames[0]["delta"])
    assert frames[-1]["usage"] == {
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
    }

    conn = connect(db_path)
    row = conn.execute(
        "SELECT units, ROUND(amount_cents / 100.0, 2) AS amount_cny, note, meta "
        "FROM cost_ledger WHERE category = 'llm_call' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None
    assert row["units"] == 150.0
    assert row["note"].endswith("/ask")
    assert "fixture_id" in row["meta"]
    assert holder["s"].closed == 0


def test_ask_accepts_legacy_messages_payload(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = ask_client
    import goalx_backend.llm.ask as ask_mod

    async def _fake_stream(*args: object, **kwargs: object) -> _FakeStream:
        return _FakeStream()

    monkeypatch.setattr(ask_mod, "_create_completion_stream", _fake_stream)
    with client.stream(
        "POST", "/api/v1/fixtures/1/ask", json=_legacy_messages("主队能赢吗？")
    ) as resp:
        assert resp.status_code == 200
        frames = _parse_sse_frames("".join(chunk for chunk in resp.iter_text()))
    assert frames[-1]["type"] == "done"


def test_ask_budget_exceeded_returns_429(tmp_path: Path) -> None:
    db_path = tmp_path / "budget-test.db"
    conn = connect(db_path)
    migrate(conn)
    _seed_fixture(conn, 1)
    insert_intel_observation(
        conn,
        1,
        IntelDraft(
            kind="formation",
            text="伤停情报",
            source="okooo",
            collected_at="2026-09-26T09:00:00+00:00",
            collector="okooo",
            raw_payload={"side": "home"},
        ),
    )
    record_cost(conn, "llm_call", units=1000.0, amount_cny=90.0, note="burn")
    conn.commit()
    conn.close()
    settings = Settings(
        db_path=db_path, glm_api_key="test-key", glm_monthly_budget_cny=100.0
    )
    with TestClient(create_app(settings=settings)) as client:
        resp = client.post("/api/v1/fixtures/1/ask", json={"question": "能赢吗？"})
    assert resp.status_code == 429
    assert resp.json()["error_code"] == "BUDGET_EXCEEDED"


def test_ask_no_intel_degrades_without_model_call(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = ask_client

    async def _fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("无情报场次不得调模型")

    monkeypatch.setattr("goalx_backend.llm.ask._create_completion_stream", _fail)

    with client.stream(
        "POST", "/api/v1/fixtures/2/ask", json={"question": "能赢吗？"}
    ) as resp:
        assert resp.status_code == 200
        frames = _parse_sse_frames("".join(chunk for chunk in resp.iter_text()))
    assert frames[0]["type"] == "delta"
    assert "不装懂" in str(frames[0]["delta"])
    assert frames[1] == {"type": "done", "degraded": "no_intel"}
    conn = connect(db_path)
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM cost_ledger WHERE category = 'llm_call'"
    ).fetchone()["n"]
    conn.close()
    assert n == 0


def test_ask_model_failure_ends_with_error_frame(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = ask_client
    import goalx_backend.llm.ask as ask_mod

    async def _fail_stream(*args: object, **kwargs: object) -> None:
        raise RuntimeError("GLM 不可达")

    monkeypatch.setattr(ask_mod, "_create_completion_stream", _fail_stream)

    with client.stream(
        "POST", "/api/v1/fixtures/1/ask", json={"question": "问题"}
    ) as resp:
        assert resp.status_code == 200
        frames = _parse_sse_frames("".join(chunk for chunk in resp.iter_text()))
    assert len(frames) == 1
    assert frames[0]["type"] == "error"
    assert "GLM 不可达" in str(frames[0]["message"])


def test_ask_validations(ask_client: tuple[TestClient, Path]) -> None:
    client, _ = ask_client
    assert (
        client.post("/api/v1/fixtures/999/ask", json={"question": "q"}).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/fixtures/1/ask",
            json={
                "threadId": "t",
                "messages": [{"id": "m", "role": "assistant", "content": "hi"}],
            },
        ).status_code
        == 422
    )


def test_extract_question_handles_content_parts() -> None:
    from goalx_backend.llm.ask import extract_question

    messages = [
        SimpleNamespace(role="user", content="第一问"),
        SimpleNamespace(role="assistant", content="答"),
        SimpleNamespace(
            role="user",
            content=[
                {"type": "text", "text": "分段"},
                {"type": "text", "text": "提问"},
            ],
        ),
    ]
    assert extract_question(messages) == "分段\n提问"


def test_ask_replay_prompt_excludes_future_intel(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import goalx_backend.llm.ask as ask_mod

    _client, db_path = ask_client
    conn = connect(db_path)
    insert_intel_observation(
        conn,
        1,
        IntelDraft(
            kind="formation",
            text="未来情报：首发已公布",
            source="s",
            collected_at="2099-01-01T00:00:00+00:00",
            collector="s",
            raw_payload={"i": 2},
        ),
    )
    conn.commit()
    captured: list[str] = []

    async def _capture(
        _settings: Settings, _model: str, messages: list[dict[str, object]]
    ) -> _FakeStream:
        captured.append(str(messages[-1]["content"]))
        return _FakeStream()

    monkeypatch.setattr(ask_mod, "_create_completion_stream", _capture)
    try:

        async def _drive() -> None:
            gen = ask_mod.ask_analyst_events(
                conn,
                Settings(db_path=db_path, glm_api_key="test-key"),
                1,
                "问题",
                now="2026-09-26T10:00:00+00:00",
            )
            async for _chunk in gen:
                pass

        asyncio.run(_drive())
    finally:
        conn.close()
    assert "主队主力中卫伤缺" in captured[0]
    assert "未来情报" not in captured[0]


def test_ask_stream_close_cancels_upstream(
    ask_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, db_path = ask_client
    import goalx_backend.llm.ask as ask_mod

    holder: dict[str, _FakeStream] = {}

    async def _fake_stream(*args: object, **kwargs: object) -> _FakeStream:
        holder["s"] = _FakeStream(hang=True)
        return holder["s"]

    monkeypatch.setattr(ask_mod, "_create_completion_stream", _fake_stream)
    conn = connect(db_path)
    settings = Settings(db_path=db_path, glm_api_key="test-key")
    try:

        async def _drive() -> None:
            gen = ask_mod.ask_analyst_events(conn, settings, 1, "问题")
            async for chunk in gen:
                if "依据伤停情报" in chunk:
                    break
            await gen.aclose()

        asyncio.run(_drive())
    finally:
        conn.close()
    assert holder["s"].closed == 1
    conn2 = connect(db_path)
    try:
        n_cost = conn2.execute(
            "SELECT COUNT(*) AS n FROM cost_ledger WHERE category = 'llm_call'"
        ).fetchone()["n"]
    finally:
        conn2.close()
    assert n_cost == 0
