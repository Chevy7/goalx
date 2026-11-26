"""策略产物发布账与供应链水位（srct-identity-followup 批 2d）。"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from goalx_backend import morning_check as mc
from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import publications
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct
from goalx_backend.db import connect, migrate

BRIDGE = {"face_version": "jc_srct_catalog_v7", "built_at": "2026-11-26T05:15:35+00:00"}
DEEP = srct.deep_endpoint_datasets()  # 深端点全集（升深判据同源）


def _duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, league VARCHAR, kickoff TIMESTAMP,"
        " home_goals INTEGER, away_goals INTEGER)"
    )
    con.execute(
        "CREATE TABLE match_features (sid VARCHAR, league VARCHAR, kickoff TIMESTAMP,"
        " elo_home_pre DOUBLE, xg_source VARCHAR)"
    )
    con.execute(
        "CREATE TABLE day_catalog (sid VARCHAR, league VARCHAR, kickoff TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('a', '英超', '2026-11-20 20:00:00', 1, 0),"
        " ('b', '瑞超', '2026-11-21 20:00:00', 2, 2),"
        " ('c', '英超', '2026-11-25 20:00:00', 0, 1)"
    )
    con.execute(
        "INSERT INTO match_features VALUES"
        " ('a', '英超', '2026-11-20 20:00:00', 1500.0, 'srct'),"
        " ('b', '瑞超', '2026-11-21 20:00:00', NULL, NULL)"
    )
    con.execute(
        "INSERT INTO day_catalog VALUES"
        " ('x', '瑞典超', '2026-11-21 20:00:00'),"
        " ('y', '瑞典超', '2026-11-22 20:00:00')"
    )
    return con


def _store_with_metas(tmp_path: Path) -> CorpusStore:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    # HHAD Gold 仍停在旧桥 v6（复审形态）
    hhad = store.gold_path("goalx", publications.HHAD_GOLD_DATASET)
    hhad.mkdir(parents=True, exist_ok=True)
    (hhad / "_meta.json").write_text(
        json.dumps(
            {
                "built_at": "2026-11-21T18:38:38+00:00",
                "rows": 22589,
                "bridge_face": "jc_srct_catalog_v4",
            }
        ),
        encoding="utf-8",
    )
    silver = store.silver_path("jc", publications.JC_SILVER_DATASET)
    silver.mkdir(parents=True, exist_ok=True)
    (silver / "_meta.json").write_text(
        json.dumps(
            {
                "built_at": "2026-11-21T16:41:09+00:00",
                "matches": 72207,
                "bronze_anchor": "110000000:1",
                "pending_match_counts": {"had": 41, "hhad": 45},
            }
        ),
        encoding="utf-8",
    )
    return store


def test_gold_rebuild_records_deferral_with_backlog(tmp_path, monkeypatch) -> None:
    """让位如实留账：原因 + 此刻 Gold 缺口；旧好产物仍在（不触碰 gold 段）。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    connect(settings.db_path).close()  # 运行面库文件在位（任务前置）
    monkeypatch.setattr(
        tasks,
        "_gold_rebuild_segments",
        lambda *, settings: {"deferred": "deferred_low_headroom: 4.3GiB"},
    )
    monkeypatch.setattr(tasks, "_duck_backlog", lambda resolved: {"count": 56})
    result = tasks.gold_rebuild(settings=settings)
    assert result == {"deferred": "deferred_low_headroom: 4.3GiB"}
    conn = connect(settings.db_path)
    try:
        migrate(conn)
        ledger = publications.latest_publications(conn)
    finally:
        conn.close()
    gold = ledger[publications.GOLD_DATASET]
    assert gold["status"] == publications.STATUS_DEFERRED
    assert gold["note"] == "deferred_low_headroom: 4.3GiB"
    assert gold["backlog"] == {"count": 56}


def test_supply_chain_report_names_watermarks(tmp_path) -> None:
    """各层水位具名。

    Gold 缺口、HHAD 陈旧于桥、Silver 陈旧于 Bronze、Elo/xG/瑞典超/Understat。
    """
    store = _store_with_metas(tmp_path)
    conn = connect(":memory:")
    migrate(conn)
    publications.record_publication(
        conn, publications.GOLD_DATASET, status=publications.STATUS_DEFERRED, note="x"
    )
    con = _duck()
    try:
        report = publications.supply_chain_report(
            store, conn, con, bridge=BRIDGE, deep_datasets=DEEP
        )
    finally:
        con.close()
        conn.close()
        store.close()
    backlog = dict(report["gold"]["backlog"])
    assert backlog["count"] == 1  # 深度完场 c 尚未进 Gold
    assert backlog["sample_sids"] == ["c"]
    assert dict(report["hhad_gold"])["stale_vs_bridge"] is True  # v4 桥 ≠ 当前 v7
    silver = dict(report["jc_silver"])
    assert (silver["stale"], silver["pending_match_counts"]) == (
        True,
        {"had": 41, "hhad": 45},
    )
    assert dict(report["elo"])["rows_without_elo"] == 1
    assert dict(report["xg_supply"])["srct"] == 1
    sweden = report["sweden"]
    # 瑞典超三层分列：轻量日页 2 场 / 已进 fixture_universe 的完场 1 场 /
    # 深端点原件齐备 0 场——日页行不充当深度覆盖，缺件逐数据集、逐月具名
    assert (sweden["identity_sids"], sweden["finalized_sids"]) == (2, 1)
    assert sweden["deep_raw_sids"] == 0
    assert sweden["missing_raw_by_dataset"] == dict.fromkeys(DEEP, 1)
    assert sweden["finalized_by_month"] == {"2026-11": 1}
    assert sweden["matches_missing_any_raw_by_month"] == {"2026-11": 1}
    assert report["understat"]["last_success_at"] is None
    assert report["publications"][publications.GOLD_DATASET]["status"] == "deferred"


@pytest.mark.parametrize(
    ("has_ledger", "has_gold", "expected"),
    [(True, True, mc.DEGRADED), (False, True, mc.DEGRADED), (False, False, mc.FAIL)],
)
def test_check_supply_chain_statuses(
    tmp_path, has_ledger: bool, has_gold: bool, expected: str
) -> None:
    """水位问题=黄（旧好产物可读）；既无发布账又无任何 Gold 产物=红。"""
    store = _store_with_metas(tmp_path)
    if has_gold:
        gold = store.gold_path("goalx", "match_features")
        gold.mkdir(parents=True, exist_ok=True)
        (gold / "_meta.json").write_text('{"rows": 49303}', encoding="utf-8")
    conn = connect(":memory:")
    migrate(conn)
    if has_ledger:
        publications.record_publication(
            conn,
            publications.GOLD_DATASET,
            status=publications.STATUS_DEFERRED,
            note="deferred_low_headroom: 4.8GiB",
            backlog={"count": 56},
        )
    try:
        item = mc.check_supply_chain(
            conn,
            store,
            duck_con=None,
            research_db_path=tmp_path / "missing-research.db",
        )
    finally:
        conn.close()
        store.close()
    assert item.status == expected
    assert "hhad_gold 陈旧于身份桥" not in item.detail  # 研究库缺席=不判
    if has_ledger:
        assert "match_features=deferred(deferred_low_headroom: 4.8GiB)" in item.detail
        assert "缺口=56" in item.detail


def test_sweden_deep_coverage_requires_every_deep_artifact(tmp_path: Path) -> None:
    """深度覆盖=全部深端点原件在位：缺任一端点仍算未覆盖并逐数据集具名；补齐才计。"""
    store = _store_with_metas(tmp_path)
    conn = connect(":memory:")
    migrate(conn)
    for dataset in DEEP[:-1]:  # 只采到前四个深端点
        store.ingest_raw(publications.SRCT_PROVIDER, dataset, "b", b"raw")
    con = _duck()
    try:
        sweden = publications.supply_chain_report(
            store, conn, con, bridge=BRIDGE, deep_datasets=DEEP
        )["sweden"]
    finally:
        con.close()
        conn.close()
        store.close()
    assert (sweden["finalized_sids"], sweden["deep_raw_sids"]) == (1, 0)
    missing = dict(sweden["missing_raw_by_dataset"])
    assert missing.pop(DEEP[-1]) == 1  # 第五个端点缺件
    assert set(missing.values()) == {0}
    assert sweden["matches_missing_any_raw_by_month"] == {"2026-11": 1}
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ingest_raw(publications.SRCT_PROVIDER, DEEP[-1], "b", b"raw")
        conn = connect(":memory:")
        migrate(conn)
        con = _duck()
        try:
            covered = publications.supply_chain_report(
                store, conn, con, bridge=BRIDGE, deep_datasets=DEEP
            )["sweden"]
        finally:
            con.close()
            conn.close()
    finally:
        store.close()
    assert covered["deep_raw_sids"] == 1
    assert covered["missing_raw_by_dataset"] == dict.fromkeys(DEEP, 0)
    assert covered["matches_missing_any_raw_by_month"] == {}
