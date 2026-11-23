"""批 4/5 身份定拍任务测试（srct-identity-repair）：锁让位+视图刷新护栏。"""

from __future__ import annotations

import duckdb

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb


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
    calls["n"] = 0

    def always_busy(store):
        calls["n"] += 1
        raise duckdb.IOException("lock held")

    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", always_busy)
    report2 = tasks.identity_reconcile_run(settings=settings)
    assert report2["mode"] == "build"  # 面物化照跑不丢槽
    assert report2["duckdb_views"] == "view_refresh_skipped:duck-lock"
    assert calls["n"] == 3


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_lock(store):
    return _FakeLock()
