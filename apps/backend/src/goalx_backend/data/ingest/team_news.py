"""A bounded request yields one immutable roster and one source-specific injury log."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from goalx_backend.data import news
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_deep

type Resolve = Callable[[list[str], datetime], dict[str, str]]


@dataclass(frozen=True)
class Context:
    """Binding and clock of an ingestion attempt."""

    sid: str
    kickoff: datetime | None
    received: datetime
    digest: str
    source: Literal["fotmob", "srct"]


def raw_key(identifier: str, at: datetime, body: bytes) -> str:
    """External ID and capture bucket remain recoverable during raw replay."""
    return f"{identifier}--{news.bucket(at)}--{hashlib.sha256(body).hexdigest()}"


def _native_srct_stable_id(pid: str) -> str | None:
    cleaned = pid.strip()
    if cleaned.isdigit() and int(cleaned) > 0:
        return f"srct:{cleaned}"
    return None


def normalize(
    ctx: Context,
    payload: Mapping[str, Any],
    links: Mapping[str, str],
    *,
    allow_srct_native: bool = False,
) -> news.Sheet:
    """
    Provider keys are never guessed from player text or a shirt number.

    When ``allow_srct_native=True`` and ``ctx.source == "srct"``, validated positive
    numeric Source T player IDs fall back to ``srct:{pid}`` for APAC / non-TM leagues.
    """
    players = []
    injuries = []
    official = payload.get("official") is True
    for person in payload.get("lineups", payload.get("expected_lineups", ())):
        if not person.get("is_starter", True):
            continue
        if person.get("is_predicted") is True:
            official = False
        pid = str(person.get("player_id") or "").strip()
        stable_id = links.get(pid)
        if stable_id is None and allow_srct_native and ctx.source == "srct":
            stable_id = _native_srct_stable_id(pid)
        players.append(
            news.Player(
                team=str(person.get("team_id") or ""),
                name=str(person.get("player_name") or ""),
                role=str(person.get("position") or "").strip().upper(),
                side=person["side"],
                raw_id=pid,
                stable_id=stable_id,
                value=person.get("expected_value"),
            )
        )
    for i in payload["injuries"]:
        state = i.get("state")
        injuries.append(
            news.Absence(
                team=str(i.get("team_id") or i["side"]),
                name=str(i.get("player_name") or ""),
                raw_id=str(i.get("player_id") or ""),
                reason=str(i.get("reason") or ""),
                state="recovered"
                if state == "recovered"
                else "confirmed"
                if state == "confirmed"
                else "reported",
            )
        )
    return news.Sheet(
        sid=ctx.sid,
        source=ctx.source,
        received=ctx.received,
        kickoff=ctx.kickoff,
        digest=ctx.digest,
        official=official,
        players=tuple(players),
        absences=tuple(injuries),
    )


def capture_srct(
    store: CorpusStore,
    ctx: Context,
    body: bytes,
    resolve: Resolve | None,
    clock: Callable[[], datetime],
    *,
    allow_srct_native: bool = False,
) -> news.Sheet:
    """Dedicated keys keep pre-match versions out of post-match stat materialization."""
    key = raw_key(ctx.sid, ctx.received, body)
    ref = store.ingest_raw(
        srct.SRCT_PROVIDER, "prematch_team_news", key, body, ext=".html"
    )
    if ctx.digest != ref.sha256:
        raise ValueError("source T content mismatch")
    payload = srct_deep.parse_stats_deep(
        body, sid=ctx.sid, fetched_at=ctx.received.isoformat()
    )
    ids = [str(p["player_id"]) for p in payload["lineups"] if p.get("player_id")]
    links = resolve(ids, ctx.received) if resolve else {}
    sheet = normalize(ctx, payload, links, allow_srct_native=allow_srct_native)
    news.publish(store, sheet, clock=clock)
    return sheet
