"""
SQLite FTS5 retrieval for guardian articles and lesson deduplication (v4 Ticket 04).

Replaces ``fastembed`` + DuckDB vector scans with a pure SQLite FTS5 virtual
table (``rag_fts``) using ``unicode61 tokenchars '-_'`` plus CJK character
spacing normalization so exact Chinese phrases (e.g. ``"伤病"``, ``"2串1"``)
and hyphenated tokens (e.g. ``"U-23"``, ``"T-60m"``) match deterministically
with zero ONNX downloads or DuckDB dual-libsqlite3 ATTACH risks.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import atomic
from goalx_backend.evaluation import lessons

#: 命名空间①：卫报语料（篇级 item_id=文章 sid）
NAMESPACE_GUARDIAN = "guardian_article"
#: 命名空间②：教训条目（item_id=L-NN）
NAMESPACE_LESSON = "lesson"
#: FTS5 索引批大小（逐批落库，中途崩溃已落批不回退）
INDEX_BATCH = 512
#: 教训 FTS5 词元重合近邻阈值（归一化命中分 ∈ [0, 1]）
LESSON_SIMILAR_THRESHOLD = 0.55

_CJK_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff])")
_TOKEN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]|[A-Za-z0-9][A-Za-z0-9_-]*")
_WS_RE = re.compile(r"\s+")
_GUARDIAN_PROVIDER = "guardian"
_GUARDIAN_DATASET = "news_article"


def namespace_model_id(namespace: str) -> str:
    """Return the deterministic FTS5 tokenizer identity (zero model downloads)."""
    del namespace
    return f"fts5-unicode61@sqlite-{sqlite3.sqlite_version}"


def current_model_id() -> str:
    """Backward-compatible alias for the current retrieval index identity."""
    return namespace_model_id(NAMESPACE_LESSON)


def normalize_fts_text(text: str) -> str:
    """Space CJK characters while keeping hyphenated ASCII tokens intact."""
    spaced = text if text.isascii() else _CJK_RE.sub(r" \1 ", text)
    return _WS_RE.sub(" ", spaced).strip()


def _tokenize_set(text: str) -> frozenset[str]:
    return frozenset(tok.lower() for tok in _TOKEN_RE.findall(text))


def build_fts_query(query: str, *, mode: str = "phrase") -> str:
    """
    Build a safe quoted FTS5 MATCH query from arbitrary user text.

    - ``mode='phrase'``: exact adjacent phrase match (safe for ``"2串1"``,
      ``"T-60m"``, ``"U-23"``, ``"伤病"``).
    - ``mode='any'``: OR-joined token query for recall-oriented dedupe.
    """
    tokens = _TOKEN_RE.findall(query)
    if not tokens:
        return ""
    if mode == "any":
        deduped: list[str] = []
        seen: set[str] = set()
        for tok in tokens:
            low = tok.lower()
            if low not in seen:
                seen.add(low)
                escaped = tok.replace('"', '""')
                deduped.append(f'"{escaped}"')
        return " OR ".join(deduped)
    phrase = " ".join(tokens).replace('"', '""')
    return f'"{phrase}"'


def ensure_rag_fts(conn: sqlite3.Connection) -> None:
    """Ensure the ``rag_fts`` virtual table exists on ``conn``."""
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(
            namespace UNINDEXED,
            item_id UNINDEXED,
            content_hash UNINDEXED,
            search_tokens,
            tokenize = "unicode61 tokenchars '-_'"
        )
        """
    )


@dataclass(frozen=True)
class RagHit:
    """一条检索命中（引用纪律：item_id 必带——文章 sid/条目 L-NN）。"""

    namespace: str
    item_id: str
    score: float


def content_hash(text: str) -> str:
    """索引文本 sha256（增量幂等判据）。"""
    return hashlib.sha256(text.encode()).hexdigest()


def _existing_entries(
    conn: sqlite3.Connection, namespace: str
) -> dict[str, tuple[str, list[int]]]:
    """Return ``item_id -> (content_hash, [rowid, ...])`` for ``namespace``."""
    try:
        rows = conn.execute(
            "SELECT rowid, item_id, content_hash FROM rag_fts WHERE namespace = ?",
            (namespace,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return {}
        raise
    entries: dict[str, tuple[str, list[int]]] = {}
    for row in rows:
        item_id = str(row[1])
        prev = entries.get(item_id)
        if prev is not None:
            prev[1].append(int(row[0]))
        else:
            entries[item_id] = (str(row[2]), [int(row[0])])
    return entries


def _is_entry_current(prev: tuple[str, list[int]] | None, digest: str) -> bool:
    return prev is not None and len(prev[1]) == 1 and prev[0] == digest


def _flush_batch(
    conn: sqlite3.Connection,
    namespace: str,
    batch: list[tuple[str, str, str, tuple[int, ...]]],
    stats: dict[str, int],
) -> None:
    delete_params = [
        (rid, namespace, item_id) for item_id, _, _, rids in batch for rid in rids
    ]
    insert_params = [
        (namespace, item_id, digest, normalize_fts_text(text))
        for item_id, text, digest, _ in batch
    ]
    with atomic(conn):
        if delete_params:
            conn.executemany(
                "DELETE FROM rag_fts WHERE rowid = ? AND namespace = ? AND item_id = ?",
                delete_params,
            )
        if insert_params:
            conn.executemany(
                """
                INSERT INTO rag_fts (namespace, item_id, content_hash, search_tokens)
                VALUES (?, ?, ?, ?)
                """,
                insert_params,
            )
    stats["indexed"] += len(batch)
    batch.clear()


def index_pending(
    conn: sqlite3.Connection,
    *,
    namespace: str,
    items: Iterable[tuple[str, str]],
    batch_size: int = INDEX_BATCH,
    max_new: int | None = None,
) -> dict[str, int]:
    """
    Incremental idempotent FTS5 indexing; skips rows with unchanged ``content_hash``.

    Deletes changed/duplicate entries by FTS5 ``rowid`` primary key rather than
    unindexed ``(namespace, item_id)`` scans so cold rebuilds stay O(N).
    Returns ``{"seen": ..., "indexed": ..., "skipped": ...}``.
    """
    ensure_rag_fts(conn)
    stats = {"seen": 0, "indexed": 0, "skipped": 0}
    known = _existing_entries(conn, namespace)
    seen_ids: set[str] = set()
    batch: list[tuple[str, str, str, tuple[int, ...]]] = []

    def flush() -> None:
        if batch:
            _flush_batch(conn, namespace, batch, stats)

    new_count = 0
    for item_id, text in items:
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        stats["seen"] += 1
        digest = content_hash(text)
        prev = known.get(item_id)
        if _is_entry_current(prev, digest):
            stats["skipped"] += 1
            continue
        if max_new is not None and new_count >= max_new:
            flush()
            break
        old_rowids = tuple(prev[1]) if prev is not None else ()
        batch.append((item_id, text, digest, old_rowids))
        new_count += 1
        if len(batch) >= batch_size:
            flush()
    flush()
    return stats


def search_fts(
    conn: sqlite3.Connection,
    *,
    namespace: str,
    query: str,
    top_k: int = 10,
    only_ids: Collection[str] | None = None,
    mode: str = "phrase",
) -> list[RagHit]:
    """
    Query ``rag_fts`` deterministically with safe quoted phrase or OR matching.

    ``only_ids`` filters inside SQL (active lessons only); empty collection
    returns ``[]``. Score is positive BM25 relevance (higher = stronger match).
    """
    if top_k <= 0:
        return []
    if only_ids is not None and not only_ids:
        return []
    match_expr = build_fts_query(query, mode=mode)
    if not match_expr:
        return []
    params: list[object] = [match_expr, namespace]
    ids_clause = ""
    if only_ids is not None:
        placeholders = ",".join("?" for _ in only_ids)
        ids_clause = f"AND item_id IN ({placeholders})"
        params.extend(sorted(only_ids))
    params.append(top_k)
    try:
        rows = conn.execute(
            f"""
            SELECT item_id, -bm25(rag_fts) AS score
            FROM rag_fts
            WHERE rag_fts MATCH ? AND namespace = ?
            {ids_clause}
            ORDER BY score DESC, item_id ASC
            LIMIT ?
            """,  # noqa: S608
            params,
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    return [
        RagHit(namespace=namespace, item_id=str(row[0]), score=float(row[1]))
        for row in rows
    ]


# ---- 索引源②：教训条目 ----


def lesson_texts(directory: Path | None = None) -> list[tuple[str, str]]:
    """Return active lesson entries as ``(lesson_id, indexed_text)`` pairs."""
    loaded = lessons.load_lessons(directory)
    return [
        (
            lesson.id,
            "摘要："
            + "；".join(lesson.triggers)
            + "——"
            + lesson.cause
            + "\n触发："
            + "；".join(lesson.triggers)
            + "\n死因："
            + lesson.cause
            + "\n正文："
            + lesson.body,
        )
        for lesson in loaded
        if lesson.status == "active"
    ]


def active_lesson_ids(directory: Path | None = None) -> frozenset[str]:
    """Return the active lesson ID snapshot used for SQL-level dedupe filtering."""
    return frozenset(
        lesson.id
        for lesson in lessons.load_lessons(directory)
        if lesson.status == "active"
    )


# ---- 索引源①：卫报语料 ----


class GuardianArticleStream:
    """Stream guardian bronze lines with poison-line and truncated-gzip tolerance."""

    def __init__(self, store: CorpusStore, *, limit: int | None = None) -> None:
        self._store = store
        self._limit = limit
        self.bad_lines = 0
        self.truncated = False

    def __iter__(self) -> Iterator[tuple[str, str]]:
        """Yield ``(sid, title+body)`` pairs while counting poison lines."""
        self.bad_lines = 0
        self.truncated = False
        seen: set[str] = set()
        produced = 0
        try:
            for line in self._store.iter_bronze_lines(
                _GUARDIAN_PROVIDER, _GUARDIAN_DATASET
            ):
                if self._limit is not None and produced >= self._limit:
                    break
                try:
                    row: dict[str, Any] = json.loads(line)
                except ValueError:
                    self.bad_lines += 1
                    continue
                payload = row.get("payload") or {}
                item_id = str(row.get("sid") or payload.get("id") or "")
                title = str(payload.get("webTitle") or "")
                body = str(payload.get("bodyText") or "")
                if (
                    not item_id
                    or item_id in seen
                    or not title.strip()
                    or not body.strip()
                ):
                    continue
                seen.add(item_id)
                produced += 1
                yield item_id, f"{title}\n\n{body}"
        except (OSError, EOFError) as exc:
            self.truncated = True
            logger.error(
                "guardian bronze 流损坏止读（{}）：已产 {} 行 / 残行 {}",
                exc,
                produced,
                self.bad_lines,
            )


def guardian_article_texts(
    store: CorpusStore, *, limit: int | None = None
) -> GuardianArticleStream:
    """Return a streaming iterator over guardian bronze articles."""
    return GuardianArticleStream(store, limit=limit)


# ---- 周批查重缝：教训索引 FTS5 近邻 ----


@dataclass(frozen=True)
class LessonDeduper:
    """
    Active-lesson duplicate detector backed by SQLite FTS5 + token overlap scoring.

    Retrieves candidate active lessons via ``rag_fts`` OR query, then scores
    by normalized query-token coverage in ``[0, 1]`` for deterministic threshold
    gating with zero external model dependencies.
    """

    conn: sqlite3.Connection
    active_ids: frozenset[str]
    threshold: float = LESSON_SIMILAR_THRESHOLD

    def _index_ready(self) -> bool:
        try:
            row = self.conn.execute(
                "SELECT 1 FROM rag_fts WHERE namespace = ? LIMIT 1",
                (NAMESPACE_LESSON,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return False
            raise
        return row is not None

    def nearest(self, statement: str) -> RagHit | None:
        """Return the highest-overlap active lesson meeting ``threshold``."""
        if not self.active_ids or not self._index_ready():
            return None
        q_tokens = _tokenize_set(statement)
        if not q_tokens:
            return None
        match_expr = build_fts_query(statement, mode="any")
        if not match_expr:
            return None
        placeholders = ",".join("?" for _ in self.active_ids)
        rows = self.conn.execute(
            f"""
            SELECT item_id, search_tokens
            FROM rag_fts
            WHERE rag_fts MATCH ? AND namespace = ?
              AND item_id IN ({placeholders})
            ORDER BY bm25(rag_fts) ASC, item_id ASC
            LIMIT 10
            """,  # noqa: S608
            [match_expr, NAMESPACE_LESSON, *sorted(self.active_ids)],
        ).fetchall()
        best: RagHit | None = None
        for row in rows:
            doc_tokens = _tokenize_set(str(row[1]))
            overlap = len(q_tokens & doc_tokens) / len(q_tokens)
            if overlap >= self.threshold and (
                best is None
                or overlap > best.score
                or (overlap == best.score and str(row[0]) < best.item_id)
            ):
                best = RagHit(
                    namespace=NAMESPACE_LESSON,
                    item_id=str(row[0]),
                    score=float(overlap),
                )
        return best


def pending_count(
    conn: sqlite3.Connection,
    *,
    namespace: str,
    items: Iterable[tuple[str, str]],
    model_id: str | None = None,
) -> int:
    """Count source items absent, duplicated, or with a changed content hash."""
    del model_id
    known = _existing_entries(conn, namespace)
    seen_ids: set[str] = set()
    lag = 0
    for item_id, text in items:
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        if not _is_entry_current(known.get(item_id), content_hash(text)):
            lag += 1
    return lag


# ---- 引用纪律：检索产出必带引用 id ----


def citation_reasons(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Reject retrieval rows lacking a non-empty string ``item_id``."""
    reasons: list[str] = []
    for position, row in enumerate(rows):
        item_id = row.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            reasons.append(
                f"检索产出缺引用 id（第 {position} 行 item_id={item_id!r}，"
                + "票 11 裁定管线层拒收）"
            )
    return reasons
