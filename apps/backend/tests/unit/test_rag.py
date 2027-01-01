"""v4 Ticket 04: SQLite FTS5 retrieval & active-lesson deduplication tests."""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import rag


@pytest.fixture
def fts_conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(tmp_path / "goalx.db")
    migrate(conn)
    try:
        yield conn
    finally:
        conn.close()


def test_index_pending_incremental_idempotent(fts_conn: sqlite3.Connection) -> None:
    items = [
        ("L-01", "口径纪律：未扣水的数字禁止进判读"),
        ("L-02", "PIT 纪律：xG 赛后值禁入特征"),
    ]
    first = rag.index_pending(fts_conn, namespace=rag.NAMESPACE_LESSON, items=items)
    assert first == {"seen": 2, "indexed": 2, "skipped": 0}
    second = rag.index_pending(fts_conn, namespace=rag.NAMESPACE_LESSON, items=items)
    assert second == {"seen": 2, "indexed": 0, "skipped": 2}
    changed = [("L-01", "口径纪律：池面要税后口径"), items[1]]
    third = rag.index_pending(fts_conn, namespace=rag.NAMESPACE_LESSON, items=changed)
    assert third == {"seen": 2, "indexed": 1, "skipped": 1}
    row = fts_conn.execute(
        "SELECT content_hash FROM rag_fts WHERE namespace = ? AND item_id = 'L-01'",
        (rag.NAMESPACE_LESSON,),
    ).fetchone()
    assert row is not None
    assert (
        str(row[0]) == hashlib.sha256("口径纪律：池面要税后口径".encode()).hexdigest()
    )
    assert (
        rag.pending_count(fts_conn, namespace=rag.NAMESPACE_LESSON, items=changed) == 0
    )


def test_fts5_handles_cjk_phrases_and_hyphenated_tokens(
    fts_conn: sqlite3.Connection,
) -> None:
    items = [
        ("G-1", "赛前伤病报告：U-23 后卫缺阵，T-60m 锁定 2串1 方案"),
        ("G-2", "Weather report for London derby with clean squad"),
        ("G-3", "Arsenal vs Chelsea injury update ahead of kickoff"),
    ]
    rag.index_pending(fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=items)
    for query in ("伤病", "2串1", "T-60m", "U-23"):
        hits = rag.search_fts(
            fts_conn, namespace=rag.NAMESPACE_GUARDIAN, query=query, top_k=5
        )
        assert [h.item_id for h in hits] == ["G-1"], f"failed for {query}"
        assert hits[0].score > 0
    # Empty/punctuation query degrades cleanly instead of raising FTS syntax error.
    assert (
        rag.search_fts(fts_conn, namespace=rag.NAMESPACE_GUARDIAN, query='"""   - ')
        == []
    )
    # Namespace isolation.
    assert rag.search_fts(fts_conn, namespace=rag.NAMESPACE_LESSON, query="伤病") == []


def test_lesson_deduper_filters_active_ids(fts_conn: sqlite3.Connection) -> None:
    items = [
        ("L-01", "未扣水口径数字禁止进判读"),
        ("L-02", "未扣水口径数字禁止进判读 archived copy"),
    ]
    rag.index_pending(fts_conn, namespace=rag.NAMESPACE_LESSON, items=items)
    deduper = rag.LessonDeduper(
        conn=fts_conn, active_ids=frozenset({"L-01"}), threshold=0.5
    )
    hit = deduper.nearest("未扣水口径数字")
    assert hit is not None
    assert hit.item_id == "L-01"
    assert (
        rag.LessonDeduper(conn=fts_conn, active_ids=frozenset(), threshold=0.5).nearest(
            "未扣水口径数字"
        )
        is None
    )


def test_guardian_stream_tolerates_bad_lines(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    bronze_file = store.bronze_path("guardian", "news_article")
    bronze_file.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(bronze_file, "wt", encoding="utf-8") as fh:
        fh.write("{bad json\n")
        fh.write(
            json.dumps(
                {
                    "sid": "art-1",
                    "payload": {
                        "webTitle": "Injury News",
                        "bodyText": "Key player out",
                    },
                }
            )
            + "\n"
        )
    stream = rag.guardian_article_texts(store)
    rows = list(stream)
    assert rows == [("art-1", "Injury News\n\nKey player out")]
    assert stream.bad_lines == 1
    assert stream.truncated is False
    store.close()


def test_index_pending_skips_delete_on_new_items_and_uses_rowid_on_update(
    fts_conn: sqlite3.Connection,
) -> None:
    sql_log: list[str] = []
    fts_conn.set_trace_callback(sql_log.append)
    try:
        items = [
            ("G-1", "Arsenal squad news ahead of London derby"),
            ("G-2", "Liverpool injury update and lineup forecast"),
            ("G-3", "Chelsea tactical preview for Premier League"),
        ]
        first = rag.index_pending(
            fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=items
        )
        assert first == {"seen": 3, "indexed": 3, "skipped": 0}
        assert not any("DELETE" in stmt.upper() for stmt in sql_log)

        sql_log.clear()
        updated = [
            ("G-1", "Arsenal squad news UPDATED"),
            items[1],
            items[2],
        ]
        second = rag.index_pending(
            fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=updated
        )
        assert second == {"seen": 3, "indexed": 1, "skipped": 2}
        deletes = [
            stmt
            for stmt in sql_log
            if "DELETE FROM RAG_FTS " in stmt.upper()
            or "DELETE FROM 'MAIN'.'RAG_FTS'" in stmt.upper()
        ]
        assert len(deletes) == 1
        assert "WHERE rowid =" in deletes[0]
        assert not any(
            "DELETE" in stmt.upper() and "WHERE NAMESPACE" in stmt.upper()
            for stmt in sql_log
        )
        assert (
            fts_conn.execute(
                "SELECT COUNT(*) FROM rag_fts WHERE namespace = ?",
                (rag.NAMESPACE_GUARDIAN,),
            ).fetchone()[0]
            == 3
        )

        # Duplicate row for same (namespace, item_id) triggers repair via rowid.
        fts_conn.execute(
            "INSERT INTO rag_fts (namespace, item_id, content_hash, search_tokens) "
            "VALUES (?, ?, ?, ?)",
            (
                rag.NAMESPACE_GUARDIAN,
                "G-2",
                rag.content_hash(items[1][1]),
                items[1][1],
            ),
        )
        fts_conn.commit()
        assert (
            rag.pending_count(fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=updated)
            == 1
        )
        repaired = rag.index_pending(
            fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=updated
        )
        assert repaired == {"seen": 3, "indexed": 1, "skipped": 2}
        assert (
            fts_conn.execute(
                "SELECT COUNT(*) FROM rag_fts WHERE namespace = ?",
                (rag.NAMESPACE_GUARDIAN,),
            ).fetchone()[0]
            == 3
        )
        assert (
            rag.pending_count(fts_conn, namespace=rag.NAMESPACE_GUARDIAN, items=updated)
            == 0
        )
    finally:
        fts_conn.set_trace_callback(None)


def test_index_pending_rowid_delete_is_guarded_against_reuse(
    fts_conn: sqlite3.Connection,
) -> None:
    rag.ensure_rag_fts(fts_conn)
    fts_conn.execute(
        "INSERT INTO rag_fts (namespace, item_id, content_hash, search_tokens) "
        "VALUES (?, ?, ?, ?)",
        (rag.NAMESPACE_GUARDIAN, "G-1", rag.content_hash("old"), "old"),
    )
    fts_conn.commit()
    stale_entries = rag._existing_entries(fts_conn, rag.NAMESPACE_GUARDIAN)
    max_rowid = stale_entries["G-1"][1][0]

    # Simulate concurrent writer deleting max_rowid and inserting G-999 (reuses rowid).
    fts_conn.execute("DELETE FROM rag_fts WHERE rowid = ?", (max_rowid,))
    fts_conn.execute(
        "INSERT INTO rag_fts (namespace, item_id, content_hash, search_tokens) "
        "VALUES (?, ?, ?, ?)",
        (rag.NAMESPACE_GUARDIAN, "G-999", rag.content_hash("keep"), "keep"),
    )
    fts_conn.commit()

    stats = {"seen": 1, "indexed": 0, "skipped": 0}
    rag._flush_batch(
        fts_conn,
        rag.NAMESPACE_GUARDIAN,
        [("G-1", "new text", rag.content_hash("new text"), (max_rowid,))],
        stats,
    )
    ids = sorted(
        str(r[0])
        for r in fts_conn.execute(
            "SELECT item_id FROM rag_fts WHERE namespace = ?",
            (rag.NAMESPACE_GUARDIAN,),
        ).fetchall()
    )
    assert ids == ["G-1", "G-999"]


def test_citation_reasons_rejects_missing_id() -> None:
    assert rag.citation_reasons([{"item_id": "L-01"}]) == []
    assert len(rag.citation_reasons([{"item_id": "  "}])) == 1
    assert len(rag.citation_reasons([{}])) == 1
