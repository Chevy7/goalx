"""身份定拍任务（批 4/5 + 续修批 2d/3）：锁让位、视图刷新护栏、发布账、HHAD Gold。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest

from goalx_backend import db, tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, identity_ledger, mapping, publications
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct_remat
from goalx_backend.db import connect, migrate
from goalx_backend.models import Tier

T_BUILD = "2026-11-26T05:15:35+00:00"


class _Report:  # day_catalog 桩（重活不打）
    rows = 0
    day_pages = 0
    degraded: str | None = None


class _Duck:
    """corpus 桥桩：只需可关（本文件不打真查询）。"""

    def close(self) -> None:
        return None


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_lock(store):
    return _FakeLock()


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
    )


def _seed_bridge(path: Path) -> None:
    """研究库预置身份面状态行（catalog_state 走真实函数——standards 轴实测：
    漏列的 IndexError 在打桩下不暴露）。"""
    rconn = db.connect_research(path)
    try:
        rconn.execute(
            "INSERT INTO jc_srct_catalog_state"
            " (id, input_fingerprint, last_run_at, last_build_at, stats)"
            " VALUES (1, 'fp', ?, ?, ?)",
            (T_BUILD, T_BUILD, '{"face_version": "jc_srct_catalog_v8"}'),
        )
        rconn.commit()
    finally:
        rconn.close()


def _stub_reconcile(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, views: str = "ok"
):
    """定拍里的重活全部打桩；桥状态/发布账/HHAD 段的调用点走真实路径。"""
    monkeypatch.setattr(tasks.srct_silver, "build_day_catalog", lambda store: _Report())
    monkeypatch.setattr(tasks.srct_remat, "silver_build_lock", _fake_lock)
    monkeypatch.setattr(
        tasks.jc_srct_identity,
        "materialize_jc_srct_catalog",
        lambda *a, **k: {"mode": "noop", "linked": 0},
    )
    monkeypatch.setattr(tasks.uniform, "final_scores", lambda conn: {})
    monkeypatch.setattr(
        tasks.mapping, "verify_link_evidence", lambda *a, **k: {"links": 0}
    )
    monkeypatch.setattr(tasks.jc_srct_identity, "catalog_face_sids", lambda rconn: {})
    monkeypatch.setattr(
        tasks.mapping,
        "jc_identity_consistency",
        lambda *a, **k: {"shared": 0, "conflicts": []},
    )
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda s, **kw: _Duck()
    )
    monkeypatch.setattr(corpus_duckdb, "build_corpus_duckdb", lambda store: views)
    monkeypatch.setattr(
        tasks, "time", type("T", (), {"sleep": staticmethod(lambda s: None)})()
    )
    _seed_bridge(settings.research_db_path)
    # HHAD Gold 只拿有构建戳的五玩法 Silver 重算：定拍夹具盘上得有健康的 _meta
    store = CorpusStore(settings.corpus_root)
    try:
        _write_silver_meta(store, {"built_at": T_BUILD})
    finally:
        store.close()


def _ledger(settings: Settings) -> dict[tuple[str, str], dict[str, Any]]:
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        return {
            (str(r["dataset"]), str(r["status"])): dict(r)
            for r in conn.execute("SELECT * FROM build_publications")
        }
    finally:
        conn.close()


def _hhad_stub(**overrides: Any) -> dict[str, Any]:
    return {
        "built_at": T_BUILD,
        "rows": 0,
        "bridge_face": "jc_srct_catalog_v8",
        "face_digest": "deadbeef",
        "audit": {"orientation_flips": 3},
        **overrides,
    }


def test_identity_reconcile_records_bridge_and_hhad_gold(tmp_path, monkeypatch) -> None:
    """续修批 2d/3：HHAD Gold 紧随同批桥重建；两面各落发布账并带下一可运行时点。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")
    monkeypatch.setattr(
        tasks.jc_hhad_gold, "build_jc_hhad_gold", lambda store, con, path: _hhad_stub()
    )
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"
    assert report["hhad_gold"]["status"] == "built"
    ledger = _ledger(settings)
    assert set(ledger) == {("jc_srct_catalog", "built"), ("jc_hhad_close", "built")}
    inputs = json.loads(ledger[("jc_hhad_close", "built")]["inputs"])
    assert inputs["bridge_face"] == "jc_srct_catalog_v8"  # 用的是这一版桥
    assert inputs["orientation_flips"] == 3
    assert inputs["bridge_built_at"] == T_BUILD
    bridge_inputs = json.loads(ledger[("jc_srct_catalog", "built")]["inputs"])
    assert bridge_inputs == {
        "face_version": "jc_srct_catalog_v8",
        "built_at": T_BUILD,
        "last_run_at": T_BUILD,
        "next_run_at": "next:15 8,13 * * *",  # 下一可运行时点随账留痕
        # 读/新增计数随账（票 06）：noop=零写入；桩报告不带 jc_rows，读数如实未知
        "reads": None,
        "new": 0,
    }


def test_identity_reconcile_view_refresh_guard(tmp_path, monkeypatch) -> None:
    """correctness F5：视图刷新写开库锁占→短重试后跳过，面物化照跑。"""
    settings = _settings(tmp_path)
    calls = {"n": 0}
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(
        tasks.jc_hhad_gold, "build_jc_hhad_gold", lambda store, con, path: _hhad_stub()
    )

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


def test_identity_reconcile_lock_busy_records_deferred(tmp_path, monkeypatch) -> None:
    """续修批 3：锁忙早退也留账（否则日报无从区分「让位」与「漏跑」）。"""
    settings = _settings(tmp_path)

    def busy_lock(store):
        raise srct_remat.RematLockBusy(
            {"holder_pid": 4242, "started_at": "2026-11-26T00:00:00+00:00"}
        )

    monkeypatch.setattr(tasks.srct_remat, "silver_build_lock", busy_lock)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "deferred"
    ledger = _ledger(settings)
    row = ledger[("jc_srct_catalog", "deferred")]
    assert row["note"] == (
        "deferred_silver_build_lock_busy: pid=4242 since=2026-11-26T00:00:00+00:00"
    )
    assert "next_run_at" in json.loads(row["inputs"])


@pytest.mark.parametrize(
    "reason",
    [
        tasks.jc_srct_identity.DEGRADED_BRONZE_MISSING,
        # 票 09：全集读空护栏，同一条路
        tasks.jc_srct_identity.DEGRADED_UNIVERSE_EMPTY,
        # 票 10：Bronze 读成空面护栏，同一条路
        tasks.jc_srct_identity.DEGRADED_JC_FACE_EMPTY,
    ],
)
def test_identity_reconcile_catalog_degraded_skips_hhad(
    tmp_path, monkeypatch, reason: str
) -> None:
    """续修批 3：身份面本拍没建成=failed 账；HHAD Gold 不拿旧桥重算（deferred）。
    票 09/10：物化给出的降级原因（全集读空、Bronze 读成空面）顺着这同一条路
    走、随账具名。"""

    def refuse(store, con, path):
        raise AssertionError("身份面降级时不得重建 HHAD Gold")

    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(
        tasks.jc_srct_identity,
        "materialize_jc_srct_catalog",
        lambda *a, **k: {"mode": "degraded", "degraded": reason},
    )
    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", refuse)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"
    assert report["hhad_gold"]["status"] == "deferred"
    ledger = _ledger(settings)
    assert ledger[("jc_srct_catalog", "failed")]["note"] == reason
    assert (
        ledger[("jc_hhad_close", "deferred")]["note"] == f"catalog degraded: {reason}"
    )


def test_identity_reconcile_records_hhad_gold_failure(tmp_path, monkeypatch) -> None:
    """续修批 2d：HHAD Gold 段失败（空面拒写等）留 failed 账，不丢身份定拍。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)

    def refuse(store, con, path):
        raise ValueError("空面（0 行）拒绝覆盖既有 gold 面")

    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", refuse)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"  # 身份定拍不丢
    assert report["hhad_gold"]["status"] == "failed"
    row = _ledger(settings)[("jc_hhad_close", "failed")]
    assert "空面" in row["note"]


def test_identity_reconcile_hhad_gold_input_drift_is_a_deferral(
    tmp_path, monkeypatch
) -> None:
    """quant-data-repair 票 01：HHAD Gold 构建期间输入更新（读前清单与读后复核
    对不上）——记 deferred 让位（不是 failed：不是产物出错，是这一拍不发布），
    身份定拍照常；盘上一份好 Gold 保持可读。"""
    from goalx_backend.data import read_manifest

    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)

    def drift(store, con, path):
        raise read_manifest.InputDrift(
            f"{read_manifest.DRIFT_NOTE}: gold: silver:jc/jc_sp_change_event"
            "/data.parquet: replaced during build",
            changes={"silver:jc/jc_sp_change_event": ["replaced during build"]},
        )

    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", drift)
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"  # 身份定拍不丢
    assert report["hhad_gold"]["status"] == "deferred"
    row = _ledger(settings)[("jc_hhad_close", "deferred")]
    assert row["note"].startswith(read_manifest.DRIFT_NOTE)
    assert ("jc_hhad_close", "failed") not in _ledger(settings)


@pytest.mark.parametrize(
    ("mode", "busy", "expected"),
    [
        ("skip", "", "built"),  # 零新增的执行也算跑了
        ("incremental", "", "built"),
        ("deferred", "", "deferred"),
        ("skip", "held by remat", "deferred"),
        ("degraded", "", "failed"),
    ],
)
def test_remat_run_records_publication(
    tmp_path, monkeypatch, mode: str, busy: str, expected: str
) -> None:
    """续修批 3：remat 每拍一行发布账——日报据此判定拍是否漏跑（不再读会被
    下一拍覆盖的最新状态戳）。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.srct_remat,
        "run_remat",
        lambda store, full: srct_remat.RematReport(
            mode=mode, busy=busy, built_at="2026-11-26T00:10:00+00:00"
        ),
    )
    tasks.srct_remat_run(settings=settings)
    row = _ledger(settings)[(publications.SRCT_REMAT_DATASET, expected)]
    assert json.loads(row["inputs"])["mode"] == mode


def test_runs_evidence_comes_from_publication_rows(tmp_path, monkeypatch) -> None:
    """日报误报漏跑的根因回归：remat/身份定拍的最新状态戳在封账时已被当天
    早上的那一拍覆盖——判定拍是否漏跑只认 append-only 的发布账行。"""
    day = "2026-11-25"  # 周三（封账日）
    start, end = identity_ledger.day_bounds_utc(day)
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    migrate(conn)
    store = CorpusStore(settings.corpus_root)
    monkeypatch.setattr(
        tasks.srct_remat,
        "run_remat",
        lambda store, full: srct_remat.RematReport(
            mode="skip", built_at="2026-11-26T00:10:00+00:00"
        ),
    )
    try:
        tasks.srct_remat_run(settings=settings)  # 封账后（D+1 08:10 北京）的那一拍
        runs = tasks._runs_of_day(store, conn, day, start, end)
        assert "srct-remat" in runs["missed"]  # D 日无账=漏跑，不被 D+1 的戳遮蔽
        # D 日内有账（补一拍）→ 不再漏
        publications.record_publication(
            conn,
            publications.SRCT_REMAT_DATASET,
            status=publications.STATUS_BUILT,
            ran_at="2026-11-25T00:10:00+00:00",
        )
        runs = tasks._runs_of_day(store, conn, day, start, end)
        assert "srct-remat" not in runs["missed"]
        assert "identity-reconcile" in runs["missed"]  # 身份定拍仍无账
    finally:
        conn.close()
        store.close()


def test_catalog_state_reads_run_and_build_timestamps(tmp_path) -> None:
    """standards 轴回归：catalog_state 须读出 last_run_at（漏列曾致 IndexError）。"""
    rconn = db.connect_research(tmp_path / "research.db")
    try:
        assert tasks.jc_srct_identity.catalog_state(rconn) == {}  # 未物化过
        rconn.execute(
            "INSERT INTO jc_srct_catalog_state"
            " (id, input_fingerprint, last_run_at, last_build_at, stats)"
            " VALUES (1, 'fp', '2026-11-26T13:15:35+00:00',"
            " '2026-11-26T05:15:35+00:00', ?)",
            ('{"face_version": "jc_srct_catalog_v8"}',),
        )
        rconn.commit()
        assert tasks.jc_srct_identity.catalog_state(rconn) == {
            "face_version": "jc_srct_catalog_v8",
            "built_at": "2026-11-26T05:15:35+00:00",
            "last_run_at": "2026-11-26T13:15:35+00:00",
        }
    finally:
        rconn.close()


def test_isolate_links_and_identity_at(tmp_path) -> None:
    """期末复算的隔离动作 + 时点查询读口（story 6）：版本留痕可复原当时身份。"""
    settings = _settings(tmp_path)
    _seed_bridge(settings.research_db_path)  # 研究库在位（身份面未物化）
    conn = connect(settings.db_path)
    migrate(conn)
    competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        conn,
        competition,
        "2026-11-25T19:45:00+00:00",
        fx_store.upsert_team(conn, "主队"),
        fx_store.upsert_team(conn, "客队"),
    )
    conn.execute(
        "INSERT INTO match_codes"
        " (fixture_id, kind, business_date, code, source_match_id)"
        " VALUES (?, 'jingcai', '2026-11-25', '周三001', '2042996')",
        (fid,),
    )
    mapping.link_fixture_sid(conn, fid, "3073158", method="primary_key", now=T_BUILD)
    conn.commit()
    conn.close()
    report = tasks.identity_at(jc_match_id="2042996", at=T_BUILD, settings=settings)
    assert report["research_face"] == {"current": None, "as_of": None}  # 面未物化
    assert report["fixture_id"] == fid
    assert report["run_face"]["as_of"]["state"] == "confirmed"
    assert report["run_face"]["as_of"]["sid"] == "3073158"
    before = tasks.identity_at(
        fixture_id=fid, at="2026-11-26T00:00:00+00:00", settings=settings
    )
    assert before["run_face"]["as_of"]["state"] == "unlinked"  # 确认生效前
    assert before["quotes"]["sale_stop"] is not None
    # 带时区偏移的时刻与等价的 UTC 时刻读出一致（入口归一——按字典序比会读错时点资格）
    offset = tasks.identity_at(
        fixture_id=fid, at="2026-11-26T08:00:00+08:00", settings=settings
    )
    assert offset["at"] == "2026-11-26T00:00:00+00:00"
    assert (offset["run_face"], offset["research_face"]) == (
        before["run_face"],
        before["research_face"],
    )
    # 隔离：降回候选并留版本事件
    writer = connect(settings.db_path)
    migrate(writer)
    try:
        assert mapping.isolate_links(
            writer, [fid, 999], reason="recompute mismatch"
        ) == [fid]
    finally:
        writer.close()
    after = tasks.identity_at(fixture_id=fid, settings=settings)
    assert after["run_face"]["current"]["state"] == "candidate"
    reasons = [v["reason"] for v in after["run_face"]["versions"]]
    assert reasons == ["linked", "demoted_candidate"]


def test_mapping_sync_rechecks_existing_links_only(tmp_path) -> None:
    """续修规格：每拍只复核**已有链行**的场；从未链过的历史场仍冻结不解析。"""
    conn = connect(":memory:")
    migrate(conn)
    competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    stale = fx_store.upsert_fixture(
        conn,
        competition,
        "2026-09-12T19:00:00+00:00",
        fx_store.upsert_team(conn, "旧主队"),
        fx_store.upsert_team(conn, "旧客队"),
    )
    never = fx_store.upsert_fixture(
        conn,
        competition,
        "2026-09-12T19:00:00+00:00",
        fx_store.upsert_team(conn, "新主队"),
        fx_store.upsert_team(conn, "新客队"),
    )
    for fid, code in ((stale, "老001"), (never, "新001")):
        conn.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
            " VALUES (?, 'jingcai', '2026-09-12', ?)",
            (fid, code),
        )
    conn.commit()
    mapping.link_fixture_sid(conn, stale, "old", method="primary_key", now=T_BUILD)
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe"
        " (sid VARCHAR, home VARCHAR, away VARCHAR, kickoff TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('s-new', '新主队', '新客队', '2026-09-13 03:00:00')"
    )
    # 宇宙里已无 old：已有链的场被复核后撤链（镜像真值）
    stats = mapping.sync_fixture_links(conn, con, recheck_linked=True, now=T_BUILD)
    assert (stats.fixtures, stats.unmapped) == (1, 1)
    assert mapping.srct_identity(conn, stale).state == "unlinked"
    assert mapping.srct_identity(conn, never).state == "unlinked"  # 从未链过=冻结
    con.close()
    conn.close()


def test_identity_reconcile_exception_leaves_failed_rows(tmp_path, monkeypatch) -> None:
    """定拍未预期异常：身份面记 failed、HHAD Gold 记让位（本拍没拿新桥重算），
    异常原样上抛——失败不得记成「没跑」（日账靠发布账判定拍是否跑过）。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")

    def boom(*args: Any, **kwargs: Any) -> dict:
        raise RuntimeError("catalog exploded")

    monkeypatch.setattr(tasks.jc_srct_identity, "materialize_jc_srct_catalog", boom)
    with pytest.raises(RuntimeError, match="catalog exploded"):
        tasks.identity_reconcile_run(settings=settings)
    ledger = _ledger(settings)
    assert (
        ledger["jc_srct_catalog", "failed"]["note"] == "RuntimeError: catalog exploded"
    )
    assert (
        ledger["jc_hhad_close", "deferred"]["note"]
        == "identity reconcile failed: RuntimeError: catalog exploded"
    )


def test_remat_exception_leaves_failed_row(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")

    def boom(store: CorpusStore, *, full: bool) -> dict:
        raise RuntimeError("remat exploded")

    monkeypatch.setattr(tasks.srct_remat, "run_remat", boom)
    with pytest.raises(RuntimeError, match="remat exploded"):
        tasks.srct_remat_run(settings=settings)
    assert _ledger(settings)["srct_silver_remat", "failed"]["note"] == (
        "RuntimeError: remat exploded"
    )


def test_hhad_segment_failure_stays_under_hhad(tmp_path, monkeypatch) -> None:
    """身份面本拍已发布留账后，HHAD 段出任何异常都只记在 HHAD 名下——
    不得让外层把刚发布的身份面记成 failed。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")

    monkeypatch.setattr(
        tasks.jc_hhad_gold,
        "build_jc_hhad_gold",
        lambda *a, **k: {"audit": "not-a-dict"},
    )  # 形状不对的报告：HHAD 段整理报告时抛 AttributeError（不在原窄元组里）
    result = tasks.identity_reconcile_run(settings=settings)
    assert result["hhad_gold"]["status"] == "failed"
    assert result["hhad_gold"]["note"].startswith("AttributeError:")
    ledger = _ledger(settings)
    assert ("jc_srct_catalog", "built") in ledger
    assert ("jc_srct_catalog", "failed") not in ledger
    assert ledger["jc_hhad_close", "failed"]["note"].startswith("AttributeError:")


def _write_silver_meta(store: CorpusStore, meta: dict[str, Any]) -> None:
    """盘上的五玩法 Silver ``_meta.json``（身份定拍读它的构建戳与降级标记）。"""
    silver_root = store.silver_path("jc", publications.JC_SILVER_DATASET)
    silver_root.mkdir(parents=True, exist_ok=True)
    silver_root.joinpath("_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )


def test_hhad_publication_pins_the_silver_version_it_read(
    tmp_path, monkeypatch
) -> None:
    """quant-data-repair 票 01（复审 Standards P2）：Gold 算完之后 Silver 换了版——
    发布账记的 Silver 版本须是**这次构建读到的那版**，不是记账那一刻盘上的。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    old, new = "2026-11-25T00:00:00+00:00", "2026-11-27T00:00:00+00:00"

    def build_then_silver_moves(store, con, path):
        _write_silver_meta(store, {"built_at": new})  # 构建之后、记账之前换版
        return _hhad_stub(face_digest="gold-of-old-silver")

    monkeypatch.setattr(
        tasks.jc_hhad_gold, "build_jc_hhad_gold", build_then_silver_moves
    )
    store = CorpusStore(settings.corpus_root)
    try:
        _write_silver_meta(store, {"built_at": old})
    finally:
        store.close()
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["hhad_gold"]["status"] == "built"
    inputs = json.loads(_ledger(settings)[("jc_hhad_close", "built")]["inputs"])
    assert (inputs["jc_silver_built_at"], inputs["face_digest"]) == (
        old,
        "gold-of-old-silver",
    )
    # Gold 还读比赛全集开球与体彩原件单关旗：两路的版本随账（这里盘上没有=不伪造）
    assert "fixture_universe_built_at" in inputs
    assert "jc_bronze_anchor" in inputs


def test_hhad_gold_defers_on_a_degraded_silver(tmp_path, monkeypatch) -> None:
    """带降级标记的五玩法 Silver（开球覆写降级时显式越过护栏建的）不拿它重算：
    让位留账，盘上一份好 Gold 保持可读。"""

    def refuse(store, con, path):
        raise AssertionError("Silver 自称降级时不得重建 HHAD Gold")

    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", refuse)
    reason = mapping.BRIDGE_UNAVAILABLE
    store = CorpusStore(settings.corpus_root)
    try:
        _write_silver_meta(
            store, {"built_at": T_BUILD, "kickoff_overrides_degraded": reason}
        )
    finally:
        store.close()
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["hhad_gold"]["status"] == "deferred"  # 身份面本拍照常建成
    row = _ledger(settings)[("jc_hhad_close", "deferred")]
    assert row["note"] == f"jc silver degraded: {reason}"
    assert json.loads(row["inputs"])["jc_silver_built_at"] == T_BUILD


def test_hhad_gold_defers_when_the_build_lock_is_busy(tmp_path, monkeypatch) -> None:
    """HHAD 段与 Silver 重建互斥：锁被占=让位留账（不丢已发布的身份面账）。"""
    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    calls = {"n": 0}

    def busy_on_second(store):
        calls["n"] += 1
        if calls["n"] == 1:
            return _fake_lock(store)  # 日页重建那一段照常拿锁
        raise srct_remat.RematLockBusy(
            {"holder_pid": 4242, "started_at": "2026-11-28T00:40:00+00:00"}
        )

    monkeypatch.setattr(tasks.srct_remat, "silver_build_lock", busy_on_second)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")
    monkeypatch.setattr(
        tasks.jc_hhad_gold, "build_jc_hhad_gold", lambda *a: _hhad_stub()
    )
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"
    assert report["hhad_gold"]["status"] == "deferred"
    ledger = _ledger(settings)
    assert ("jc_srct_catalog", "built") in ledger
    row = ledger[("jc_hhad_close", "deferred")]
    assert row["note"].startswith("deferred_silver_build_lock_busy: pid=4242")


def test_hhad_gold_defers_when_the_silver_has_no_meta(tmp_path, monkeypatch) -> None:
    """盘上没有五玩法 Silver 的 ``_meta``（从未建成/半成品）=没有可核的输入版本：
    不重算、报让位并具名，不记成 built。"""

    def refuse(store, con, path):
        raise AssertionError("没有可核输入版本时不得重建 HHAD Gold")

    settings = _settings(tmp_path)
    _stub_reconcile(monkeypatch, settings)
    monkeypatch.setattr(tasks.jc_hhad_gold, "build_jc_hhad_gold", refuse)
    settings.corpus_root.joinpath(
        "silver", "jc", publications.JC_SILVER_DATASET, "_meta.json"
    ).unlink()
    report = tasks.identity_reconcile_run(settings=settings)
    assert report["mode"] == "build"
    assert report["hhad_gold"]["status"] == "deferred"
    row = _ledger(settings)[("jc_hhad_close", "deferred")]
    assert row["note"] == "jc silver meta missing: no built_at"


def test_materialize_catalog_counts_reads_and_changed_face_rows(
    tmp_path, monkeypatch
) -> None:
    """身份面一拍的读/新增计数（票 06）：``build``=相对本拍之前的面，新增或变更的行数；
    ``noop``=零写入，读数取物化报告的 Bronze 官方 ID 数；降级=都未知。"""
    settings = _settings(tmp_path)
    _seed_bridge(settings.research_db_path)
    faces = iter(
        [
            {
                "a": ("s1", "linked", 1, "ok", "t1"),
                "b": ("s2", "linked", 1, "ok", "t2"),
                "gone": ("s9", "linked", 1, "ok", "t9"),
            },
            {
                "a": ("s1", "linked", 1, "ok", "t1"),  # 没变：不计
                "b": ("s3", "linked", 1, "ok", "t2"),  # 改链
                "c": ("s4", "linked", 1, "ok", "t3"),  # 新增
            },
            # 之后 noop / 降级 / 读数未知三例各读一次「本拍之前的面」
            {},
            {},
            {},
        ]
    )
    monkeypatch.setattr(
        tasks.jc_srct_identity, "catalog_rows", lambda rconn: next(faces)
    )
    rconn = db.connect_research(settings.research_db_path)
    dummy = object()
    try:
        monkeypatch.setattr(
            tasks.jc_srct_identity,
            "materialize_jc_srct_catalog",
            lambda *a, **k: {"mode": "build", "jc_rows": {"bronze_matches": 74_000}},
        )
        report, reads, new = tasks._materialize_catalog(rconn, dummy, dummy, {})
        assert report["mode"] == "build"
        assert (reads, new) == (74_000, 3)  # b 改链、c 新增、gone 不再在面

        monkeypatch.setattr(
            tasks.jc_srct_identity,
            "materialize_jc_srct_catalog",
            lambda *a, **k: {"mode": "noop", "jc_rows": {"bronze_matches": 74_000}},
        )
        assert tasks._materialize_catalog(rconn, dummy, dummy, {})[1:] == (74_000, 0)

        monkeypatch.setattr(
            tasks.jc_srct_identity,
            "materialize_jc_srct_catalog",
            lambda *a, **k: {"mode": "degraded", "degraded": "bronze missing"},
        )
        assert tasks._materialize_catalog(rconn, dummy, dummy, {})[1:] == (None, None)

        # 报告里读不出 Bronze 场数：读数未知，不拿 0 顶
        monkeypatch.setattr(
            tasks.jc_srct_identity,
            "materialize_jc_srct_catalog",
            lambda *a, **k: {"mode": "noop"},
        )
        assert tasks._materialize_catalog(rconn, dummy, dummy, {})[1:] == (None, 0)
    finally:
        rconn.close()


def test_runs_of_day_reads_counts_from_publication_rows(tmp_path) -> None:
    """日账逐拍计数取自发布账行；约定前的旧行（没有计数键）按未知读，不读成 0。"""
    day = "2026-11-25"  # 周三（封账日）
    start, end = identity_ledger.day_bounds_utc(day)
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    migrate(conn)
    store = CorpusStore(settings.corpus_root)
    try:
        publications.record_publication(
            conn,
            publications.SRCT_REMAT_DATASET,
            status="built",
            ran_at="2026-11-25T00:11:00+00:00",
            inputs={"reads": 12, "new": 0},
        )
        publications.record_publication(  # 约定前的旧行：没有计数键
            conn,
            publications.GOLD_DATASET,
            status="built",
            ran_at="2026-11-25T00:45:00+00:00",
            inputs={"gold_rows": 49359},
        )
        for ran_at, new in (
            ("2026-11-25T00:18:00+00:00", 3),
            ("2026-11-25T05:18:00+00:00", 0),
        ):
            publications.record_publication(
                conn,
                publications.IDENTITY_DATASET,
                status="built",
                ran_at=ran_at,
                inputs={"reads": 74_000, "new": new},
            )
        runs = tasks._runs_of_day(store, conn, day, start, end)
    finally:
        conn.close()
        store.close()
    rows = {row["task"]: row for row in runs["runs"]}
    remat = rows["srct-remat"]
    assert (remat["category"], remat["reads"], remat["new"]) == (
        "success_zero_new",
        12,
        0,
    )
    gold = rows["gold-rebuild"]
    assert (gold["outcome"], gold["category"], gold["reads_unknown"]) == (
        "success",
        "built",
        True,
    )
    reconcile = rows["identity-reconcile"]
    assert (reconcile["category"], reconcile["reads"], reconcile["new"]) == (
        "built_with_new",
        148_000,
        3,
    )
    assert [(t["category"], t["reads"], t["new"]) for t in reconcile["ticks"]] == [
        ("built_with_new", 74_000, 3),
        ("success_zero_new", 74_000, 0),
    ]
    assert runs["missed"] == ["srct-night", "draw-results-sync"]
