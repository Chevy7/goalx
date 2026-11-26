"""批 4/5 身份定拍任务测试（srct-identity-repair）：锁让位+视图刷新护栏。"""

from __future__ import annotations

import sqlite3

import duckdb

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb

T_BUILD = "2026-11-26T05:15:35+00:00"


def test_identity_reconcile_view_refresh_guard(tmp_path, monkeypatch) -> None:
    """correctness F5：视图刷新写开库锁占→短重试后跳过，面物化照跑。"""
    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
    )
    calls = {"n": 0}

    class _Report:  # day_catalog 桩（重活不打）
        rows = 0
        day_pages = 0

    monkeypatch.setattr(tasks.srct_silver, "build_day_catalog", lambda store: _Report())
    monkeypatch.setattr(tasks.srct_remat, "silver_build_lock", _fake_lock)
    monkeypatch.setattr(
        tasks, "time", type("T", (), {"sleep": staticmethod(lambda s: None)})()
    )
    # materialize/verify/consistency 桩：视图护栏是本测靶（uniform 完场证
    # 同桩——票 16 面 evidence 输入，裸库无该表）
    monkeypatch.setattr(
        tasks.jc_srct_identity,
        "materialize_jc_srct_catalog",
        lambda *a, **k: {"mode": "noop", "linked": 0},
    )
    monkeypatch.setattr(tasks.uniform, "final_scores", lambda conn: {})
    monkeypatch.setattr(
        tasks.mapping, "verify_link_evidence", lambda *a, **k: {"links": 0}
    )

    class _FaceSids(dict):
        pass

    monkeypatch.setattr(
        tasks.jc_srct_identity, "catalog_face_sids", lambda rconn: _FaceSids()
    )
    monkeypatch.setattr(
        tasks.mapping,
        "jc_identity_consistency",
        lambda *a, **k: {"shared": 0, "conflicts": []},
    )
    # 续修批 2d：同批桥 → HHAD Gold 段与发布账（重活打桩，发布账用真表）
    monkeypatch.setattr(
        tasks.jc_srct_identity,
        "catalog_state",
        lambda rconn: {"face_version": "jc_srct_catalog_v7", "built_at": T_BUILD},
    )
    monkeypatch.setattr(
        tasks.jc_hhad_gold,
        "build_jc_hhad_gold",
        lambda store, con, path: {
            "built_at": T_BUILD,
            "rows": 0,
            "bridge_face": "jc_srct_catalog_v7",
            "face_digest": "deadbeef",
            "audit": {"orientation_flips": 3},
        },
    )

    class _Duck:
        def close(self) -> None:
            return None

    monkeypatch.setattr(tasks.corpus_duckdb, "connect", lambda s: _Duck())

    def flaky_build(store):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise duckdb.IOException("lock held by reader")
        return "views-ok"

    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", flaky_build)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"
    assert report["duckdb_views"] == "views-ok"  # 第 3 次重试成功
    assert report["hhad_gold"]["status"] == "built"  # 同批桥版本入 Gold
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        ledger = {
            (str(r["dataset"]), str(r["status"])): str(r["inputs"])
            for r in conn.execute("SELECT * FROM build_publications")
        }
    finally:
        conn.close()
    assert set(ledger) == {("jc_srct_catalog", "built"), ("jc_hhad_close", "built")}
    assert '"bridge_face": "jc_srct_catalog_v7"' in ledger[("jc_hhad_close", "built")]
    assert '"orientation_flips": 3' in ledger[("jc_hhad_close", "built")]
    calls["n"] = 0

    def always_busy(store):
        calls["n"] += 1
        raise duckdb.IOException("lock held")

    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", always_busy)
    report2 = tasks.identity_reconcile_run(settings=settings)
    assert report2["mode"] == "build"  # 面物化照跑不丢槽
    assert report2["duckdb_views"] == "view_refresh_skipped:duck-lock"
    assert calls["n"] == 3


def test_identity_reconcile_records_hhad_gold_failure(tmp_path, monkeypatch) -> None:
    """续修批 2d：HHAD Gold 段失败（空面拒写等）留 failed 账，不丢身份定拍。"""
    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
    )

    class _Report:
        rows = 0
        day_pages = 0

    monkeypatch.setattr(tasks.srct_silver, "build_day_catalog", lambda store: _Report())
    monkeypatch.setattr(tasks.srct_remat, "silver_build_lock", _fake_lock)
    monkeypatch.setattr(
        tasks.jc_srct_identity,
        "materialize_jc_srct_catalog",
        lambda *a, **k: {"mode": "build", "linked": 0},
    )
    monkeypatch.setattr(tasks.uniform, "final_scores", lambda conn: {})
    monkeypatch.setattr(tasks.mapping, "verify_link_evidence", lambda *a, **k: {})
    monkeypatch.setattr(tasks.jc_srct_identity, "catalog_face_sids", lambda rconn: {})
    monkeypatch.setattr(
        tasks.mapping,
        "jc_identity_consistency",
        lambda *a, **k: {"shared": 0, "conflicts": []},
    )
    monkeypatch.setattr(tasks.jc_srct_identity, "catalog_state", lambda rconn: {})
    monkeypatch.setattr(tasks.corpus_duckdb, "connect", lambda s: _Duck())
    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", lambda store: "ok")

    def refuse(store, con, path):
        raise ValueError("空面（0 行）拒绝覆盖既有 gold 面")

    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", refuse)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"  # 身份定拍不丢
    assert report["hhad_gold"]["status"] == "failed"
    conn = sqlite3.connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT status, note FROM build_publications WHERE dataset = ?"
            " ORDER BY id DESC LIMIT 1",
            ("jc_hhad_close",),
        ).fetchone()
    finally:
        conn.close()
    assert row[0] == "failed"
    assert "空面" in row[1]


class _Duck:
    """corpus 桥桩：只需可关（本测不打真查询）。"""

    def close(self) -> None:
        return None


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_lock(store):
    return _FakeLock()
