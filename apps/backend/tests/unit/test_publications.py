"""策略产物发布账与供应链水位（srct-identity-followup 批 2d）。"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from goalx_backend import cli, tasks
from goalx_backend import morning_check as mc
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    mapping,
    publications,
    read_manifest,
    silver,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc, jc_silver, srct, srct_remat, srct_silver
from goalx_backend.db import connect, migrate
from goalx_backend.models import Tier

BRIDGE = {"face_version": "jc_srct_catalog_v8", "built_at": "2026-11-26T05:15:35+00:00"}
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
        lambda *, settings, lock_held=False, spawn_segments=True: {
            "deferred": "deferred_low_headroom: 4.3GiB"
        },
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


def test_publication_ledger_is_append_only() -> None:
    """日账以发布账行为「定拍是否跑过」的证据：可改可删就不是证据。"""
    conn = connect(":memory:")
    migrate(conn)
    publications.record_publication(
        conn, publications.GOLD_DATASET, status=publications.STATUS_BUILT
    )
    for statement in (
        "UPDATE build_publications SET status = 'failed'",
        "DELETE FROM build_publications",
    ):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(statement)
    assert (
        publications.latest_publications(conn)[publications.GOLD_DATASET]["status"]
        == publications.STATUS_BUILT
    )
    conn.close()


def _latest(settings: Settings, dataset: str) -> dict:
    conn = connect(settings.db_path)
    try:
        return publications.latest_publications(conn)[dataset]
    finally:
        conn.close()


def _stub_jc_silver(
    monkeypatch: pytest.MonkeyPatch,
    report: jc_silver.SilverJcSpReport,
    *,
    view_refresh_fails: bool = False,
    worker_error: Exception | None = None,
) -> None:
    monkeypatch.setattr(
        tasks.srct_remat,
        "silver_build_lock",
        lambda _store: contextlib.nullcontext(),
    )
    monkeypatch.setattr(tasks.srct_remat, "headroom_bytes", lambda: 16 * 1024**3)
    monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")
    monkeypatch.setattr(tasks.time, "sleep", lambda _s: None)

    def run(worker: object, resolved: Settings, name: str, payload: dict):
        if worker_error is not None:
            raise worker_error
        return report, None

    monkeypatch.setattr(tasks, "_segment_in_child_or_defer", run)
    if view_refresh_fails:

        def locked(_store: object) -> Path:
            raise duckdb.IOException("Could not set lock on file")

        monkeypatch.setattr(tasks.corpus_duckdb, "build_corpus_duckdb", locked)


def test_jc_silver_view_refresh_failure_is_noted_on_a_built_row(
    tmp_path, monkeypatch
) -> None:
    """Silver 已建成=发布成功；视图刷新三次被锁占（读口仍用旧视图）如实进 note，
    输入锚取报告里的读前锚，待同步场数进积压。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    _stub_jc_silver(
        monkeypatch,
        jc_silver.SilverJcSpReport(
            built_at="2026-12-01T19:40:00+00:00",
            bronze_anchor="7000:1",
            pending_match_counts={"had": 2},
        ),
        view_refresh_fails=True,
    )
    tasks.jc_silver_rebuild(settings=settings)
    row = _latest(settings, publications.JC_SILVER_DATASET)
    assert row["status"] == publications.STATUS_BUILT
    assert row["note"].startswith("view_refresh_failed")
    assert row["inputs"]["bronze_anchor"] == "7000:1"
    assert row["backlog"] == {"pending_match_counts": {"had": 2}}
    assert row["inputs"]["next_run_at"] == f"next:{tasks._JC_SILVER_CRON}"


def test_gold_rebuilt_with_view_refresh_skipped_is_built_with_note(
    tmp_path, monkeypatch
) -> None:
    """Gold parquet 已重建=发布成功：只是段后余量不足跳过了视图刷新，进 note
    而不是记成「让位」（让位=没有新产物可读）。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    monkeypatch.setattr(
        tasks,
        "_gold_rebuild_segments",
        lambda *, settings, lock_held=False, spawn_segments=True: {
            "deferred": "deferred_midrun_low_headroom_before_duckdb: 4.3GiB",
            "market": {},
            "gold": {"built_at": "2026-11-27T01:00:00+00:00", "rows": 49359},
        },
    )
    monkeypatch.setattr(tasks, "_duck_backlog", lambda resolved: {"count": 56})
    tasks.gold_rebuild(settings=settings)
    row = _latest(settings, publications.GOLD_DATASET)
    assert (row["status"], row["note"]) == (
        publications.STATUS_BUILT,
        "deferred_midrun_low_headroom_before_duckdb: 4.3GiB",
    )
    assert row["inputs"]["gold_rows"] == 49359
    assert row["backlog"] == {"count": 56}


@pytest.mark.parametrize(
    ("rebuild", "dataset", "stub_error"),
    [
        ("gold", publications.GOLD_DATASET, None),
        ("jc_silver", publications.JC_SILVER_DATASET, RuntimeError("child lost")),
    ],
)
def test_builder_exception_leaves_a_failed_row(
    tmp_path, monkeypatch, rebuild: str, dataset: str, stub_error: Exception | None
) -> None:
    """构建器异常也留账：失败不得记成「没跑」（日账靠发布账判定拍是否跑过）。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    if rebuild == "gold":

        def boom(
            *,
            settings: Settings,
            lock_held: bool = False,
            spawn_segments: bool = True,
        ) -> dict:
            _ = (settings, lock_held, spawn_segments)
            raise RuntimeError("child lost")

        monkeypatch.setattr(tasks, "_gold_rebuild_segments", boom)
        monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")
        call = lambda: tasks.gold_rebuild(settings=settings)  # noqa: E731
    else:
        _stub_jc_silver(
            monkeypatch, jc_silver.SilverJcSpReport(), worker_error=stub_error
        )
        call = lambda: tasks.jc_silver_rebuild(settings=settings)  # noqa: E731
    with pytest.raises(RuntimeError, match="child lost"):
        call()
    row = _latest(settings, dataset)
    assert (row["status"], row["note"]) == (
        publications.STATUS_FAILED,
        "RuntimeError: child lost",
    )
    assert row["inputs"]["next_run_at"].startswith("next:")


# ---------------------------------------------------------------------------
# 票 11：开球覆写降级时让位不发布（周定拍 jc-silver-rebuild 与手工 jc-silver 两条路径）
#
# 真环境（文件运行面库 + 语料树 + corpus.duckdb），段体走**真实实现**——测试里把
# 「spawn 子进程」换成进程内直调（同一份 _jc_silver_worker）：护栏、覆写、构建、
# 发布账全是生产路径，只把构建锁、余量、时钟、下一可运行时点钉住。
# ---------------------------------------------------------------------------

_T_JC = "2026-12-01T03:40:00+00:00"
_JC_MATCH_ID = "123456"
_JC_SID = "2790001"
_BJ = timezone(timedelta(hours=8))
#: 源T 全集行的开球（北京 09-13 03:00）折 epoch ms——覆写落进银层 kickoff 列的值
_KICKOFF_MS = int(datetime(2026, 9, 13, 3, tzinfo=_BJ).timestamp() * 1000)
_UNIVERSE_ROW: dict[str, object] = {
    "sid": _JC_SID,
    "league": "英超",
    "kickoff": datetime(2026, 9, 13, 3, 0),
    "home": "主队英超",
    "away": "客队英超",
    "home_goals": None,
    "away_goals": None,
    "stage": "league",
    "day": "2026-09-13",
}
_JC_SP_BRONZE: dict[str, object] = {
    "provider": jc.JC_PROVIDER,
    "dataset": jc.SP_DATASET,
    "sid": _JC_MATCH_ID,
    "fetched_at": "2026-09-26T01:00:00+00:00",
    "parser_version": jc.BRONZE_VERSION,
    "raw_sha": "x",
    "payload": {
        "oddsHistory": {
            "matchId": int(_JC_MATCH_ID),
            "leagueAbbName": "英超",
            "hadList": [
                {
                    "h": h,
                    "d": d,
                    "a": a,
                    "updateDate": "2026-09-12",
                    "updateTime": clock,
                }
                for h, d, a, clock in (
                    ("2.10", "3.20", "3.40", "09:17:34"),
                    ("1.90", "3.30", "4.10", "10:17:34"),
                )
            ],
            "hhadList": [],
            "ttgList": [],
            "crsList": [],
            "hafuList": [],
        }
    },
}


class _JcSilverEnv:
    """真环境脚手架：一场 JC MatchCode ↔ 已确认链 ↔ 源T 全集行。"""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.settings = Settings(
            db_path=tmp_path / "run.db",
            corpus_root=tmp_path / "corpus",
            research_db_path=tmp_path / "research.db",
        )
        face = connect(self.settings.db_path)
        try:
            migrate(face)
            competition = fx_store.upsert_competition(face, "英超", tier=Tier.TIER1)
            fixture_id = fx_store.upsert_fixture(
                face,
                competition,
                "2026-09-12T19:00:00+00:00",
                fx_store.upsert_team(face, "主队英超"),
                fx_store.upsert_team(face, "客队英超"),
            )
            face.execute(
                "INSERT INTO match_codes"
                " (fixture_id, kind, business_date, code, source_match_id)"
                " VALUES (?, 'jingcai', '2026-09-12', '周六001', ?)",
                (fixture_id, _JC_MATCH_ID),
            )
            mapping.link_fixture_sid(
                face,
                fixture_id,
                _JC_SID,
                method=mapping.METHOD_PRIMARY_KEY,
                now=_T_JC,
            )
            face.commit()
        finally:
            face.close()
        self.store = CorpusStore(self.settings.corpus_root)
        self.store.ensure_tree()
        self.store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, [_JC_SP_BRONZE])
        self.universe_part = (
            self.store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
            / "season=2026-27"
            / "competition=英超"
        )
        self.write_universe([_UNIVERSE_ROW])
        corpus_duckdb.build_corpus_duckdb(self.store)
        monkeypatch.setattr(
            tasks.srct_remat,
            "silver_build_lock",
            lambda _store: contextlib.nullcontext(),
        )
        monkeypatch.setattr(tasks.srct_remat, "headroom_bytes", lambda: 16 * 1024**3)
        monkeypatch.setattr(tasks, "_next_run", lambda cron: f"next:{cron}")
        # 子进程段体换成进程内直调（同一份实现）；构建戳钉死让产物可比字节
        monkeypatch.setattr(
            tasks,
            "_segment_in_child_or_defer",
            lambda func, settings, tag, payload: (func(settings), None),
        )
        monkeypatch.setattr(jc_silver, "utc_now_iso", lambda: _T_JC)
        # 读入清单的取数时刻同样钉死：发布账行才可比逐字段
        monkeypatch.setattr(read_manifest, "utc_now_iso", lambda: _T_JC)

    def write_universe(self, rows: list[dict[str, object]]) -> None:
        """重写源T 全集分区（同 schema）：空行集=桥在、视图在而全集读成空。"""
        silver.write_partition(self.universe_part, rows, srct_silver._FIXTURE_SCHEMA)

    def drop_universe_view(self) -> None:
        """全集分区整个没了再重建桥：视图随之弃掉（桥文件在、视图缺席）。"""
        silver.delete_partition_dir(self.universe_part)
        corpus_duckdb.build_corpus_duckdb(self.store)

    def artifacts(self) -> dict[str, bytes]:
        """五玩法 Silver 的盘上产物（parquet + _meta）逐字节。"""
        root = self.store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
        names = ("data.parquet", "_meta.json", read_manifest.MANIFEST_BASENAME)
        return {name: (root / name).read_bytes() for name in names}

    def manifest_summary(self) -> dict[str, object]:
        """盘上银层记的实际读入清单摘要（旁车文件的 summary）。"""
        recorded = read_manifest.read_manifest(
            self.store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
        )
        assert recorded is not None
        return recorded.summary()

    def reference_build(
        self, overrides: dict[str, int]
    ) -> tuple[bytes, dict[str, object]]:
        """对照产物：同一份 Bronze + 这份覆写直接交给构建器（不经定拍）。返回
        (parquet 字节, _meta 解析后的 dict)——对照库是另一棵语料树，``_meta`` 里的
        Bronze 锚（文件 mtime）天然不同，不逐字节比。"""
        reference = CorpusStore(self.settings.corpus_root.parent / "reference")
        try:
            reference.ensure_tree()
            reference.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, [_JC_SP_BRONZE])
            jc_silver.build_sp_change_events(reference, kickoff_overrides=overrides)
            built = reference.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
            return (
                (built / "data.parquet").read_bytes(),
                json.loads((built / "_meta.json").read_text(encoding="utf-8")),
            )
        finally:
            reference.close()

    def meta(self) -> dict[str, object]:
        return json.loads(self.artifacts()["_meta.json"])

    def ledger(self) -> list[tuple[str, str, str, str | None, str | None]]:
        """发布账全部行（按落账序）：(数据集, 状态, note, inputs, backlog)。"""
        conn = sqlite3.connect(self.settings.db_path)
        try:
            return [
                (str(dataset), str(status), str(note), inputs, backlog)
                for dataset, status, note, inputs, backlog in conn.execute(
                    "SELECT dataset, status, note, inputs, backlog"
                    " FROM build_publications ORDER BY id"
                )
            ]
        finally:
            conn.close()


#: 定拍读到的那一场（夹具只有一场 JC MatchCode）——发布账 ``reads`` 的期望值
_JC_READS = 1


def _built_row(
    anchor: str, *, new: int, manifest: dict[str, object]
) -> tuple[str, str, str, str, str]:
    """覆写健康时定拍的发布账行（逐字段）。

    ``new``=事件行数相对盘上那版的增量（票 06 逐拍计数）：首次构建=写出的行全是
    新增；同输入重建=零新增且有读。``manifest``=这一拍落盘的读入清单摘要。
    """
    return (
        publications.JC_SILVER_DATASET,
        publications.STATUS_BUILT,
        "",
        json.dumps(
            {
                "built_at": _T_JC,
                "bronze_anchor": anchor,
                "next_run_at": f"next:{tasks._JC_SILVER_CRON}",
                "reads": _JC_READS,
                "new": new,
                "read_manifest": manifest,
            },
            sort_keys=True,
        ),
        json.dumps(
            {"pending_match_counts": dict.fromkeys(jc.PLAYTYPES, 0)}, sort_keys=True
        ),
    )


def _deferred_row(note: str) -> tuple[str, str, str, str, str]:
    """让位一拍的发布账行（逐字段；积压恒是 JSON 串，没积压即 ``{}``；
    没读=读/新增计数皆 null，不写 0 冒充）。"""
    return (
        publications.JC_SILVER_DATASET,
        publications.STATUS_DEFERRED,
        note,
        json.dumps(
            {
                "next_run_at": f"next:{tasks._JC_SILVER_CRON}",
                "reads": None,
                "new": None,
            },
            sort_keys=True,
        ),
        "{}",
    )


def test_jc_silver_rebuild_with_healthy_overrides_publishes_as_before(
    tmp_path, monkeypatch
) -> None:
    """对照（票 11）：覆写健康时定拍行为逐字节不变——银层 parquet 与 _meta 等同
    「同一份 Bronze + 这份覆写」直接交给构建器的产物（kickoff 列=源T canonical
    覆写，不是台账兜底的 NULL），发布账 built 行逐字段如旧。"""
    import pyarrow.parquet as pq

    env = _JcSilverEnv(tmp_path, monkeypatch)

    payload = tasks.jc_silver_rebuild(settings=env.settings)

    anchor = env.store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    assert payload["built_at"] == _T_JC
    assert payload["pending_match_counts"] == dict.fromkeys(jc.PLAYTYPES, 0)
    reference_parquet, reference_meta = env.reference_build({_JC_MATCH_ID: _KICKOFF_MS})
    assert env.artifacts()["data.parquet"] == reference_parquet
    # 读入清单各记各的树（Bronze 文件 mtime、旁车取数时刻），其余逐键相同
    built_meta, reference_meta = env.meta(), dict(reference_meta)
    manifest = built_meta.pop("read_manifest")
    reference_meta.pop("read_manifest")
    assert built_meta == {**reference_meta, "bronze_anchor": anchor}
    assert manifest == env.manifest_summary()  # 发布账/_meta 的摘要=旁车文件
    assert manifest["datasets"][jc_silver.MANIFEST_BRONZE]["state"] == "read"
    # 首次构建：盘上原本没有银层，写出的一场 2 条事件全是新增
    assert env.ledger() == [_built_row(anchor, new=2, manifest=manifest)]
    silver_file = env.store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
    kickoffs = pq.read_table(silver_file / "data.parquet").column("kickoff").to_pylist()
    assert {int(moment.timestamp() * 1000) for moment in kickoffs} == {_KICKOFF_MS}


def test_jc_silver_rebuild_defers_when_the_universe_reads_empty(
    tmp_path, monkeypatch
) -> None:
    """票 11：桥在、视图在而全集读成空、库里有依赖它的已确认链——开球覆写读不出。
    修前定拍照常构建（kickoff 列整体回落台账值，历史回填场为 NULL）并记 built；
    修后这一拍让位不发布：发布账 deferred、note 具名，银层文件与 _meta 逐字节
    不变；输入恢复后的下一次重建照常。"""
    env = _JcSilverEnv(tmp_path, monkeypatch)
    tasks.jc_silver_rebuild(settings=env.settings)  # 盘上的上一份好银层
    good = env.artifacts()

    env.write_universe([])
    reason = "fixture_universe empty with 1 universe-backed links"
    note = f"kickoff overrides degraded: {reason}"
    assert tasks.jc_silver_rebuild(settings=env.settings) == {"deferred": note}

    assert env.ledger()[-1] == _deferred_row(note)
    assert env.artifacts() == good  # 银层文件与 _meta 不变
    # 输入恢复 → 下一次重建照常（重新落一行 built；构建戳钉死，同输入同产物）
    env.write_universe([_UNIVERSE_ROW])
    tasks.jc_silver_rebuild(settings=env.settings)
    anchor = env.store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    # 同输入重建：读到 1 场、事件行数没变=成功零新增（有读有证）
    assert env.ledger()[-2:] == [
        _deferred_row(note),
        _built_row(anchor, new=0, manifest=env.manifest_summary()),
    ]
    assert env.artifacts() == good


def test_jc_silver_rebuild_defers_when_inputs_change_during_build(
    tmp_path, monkeypatch
) -> None:
    """quant-data-repair 票 01：读前清单与读后复核对不上（构建期间台账面被改）
    ——这一拍让位不发布：deferred、note 具名（deferred_input_drift）、银层/清单
    旁车逐字节不动；输入稳定后的下一次重建照常。"""
    env = _JcSilverEnv(tmp_path, monkeypatch)
    tasks.jc_silver_rebuild(settings=env.settings)  # 盘上的上一份好银层
    good = env.artifacts()
    original = jc_silver.silver.keep_value_changes
    touched = 0

    def _catalog_touched_midway(*args: object, **kwargs: object) -> object:
        # 输入已读完、写盘之前：当期拍给台账面加了一场
        nonlocal touched
        result = original(*args, **kwargs)  # type: ignore[call-arg]
        touched += 1
        env.store.upsert_jc_shift_match(
            {
                "match_id": "999",
                "league": "",
                "home": "",
                "away": "",
                "kickoff_utc": "2026-09-14T19:00:00+00:00",
                "beats": 0,
                "last_seen_at": "",
                "finalized": 0,
                "code": "",
            }
        )
        return result

    monkeypatch.setattr(jc_silver.silver, "keep_value_changes", _catalog_touched_midway)

    result = tasks.jc_silver_rebuild(settings=env.settings)

    assert touched > 0  # 钩子确实落在构建途中
    note = str(result["deferred"])
    assert note.startswith(f"{read_manifest.DRIFT_NOTE}: ")
    assert jc_silver.MANIFEST_CATALOG in note
    assert env.ledger()[-1][:3] == (
        publications.JC_SILVER_DATASET,
        publications.STATUS_DEFERRED,
        note,
    )
    assert env.artifacts() == good  # 银层、_meta、清单旁车都不动
    # 输入稳定后的下一次重建照常（台账面已是新版本，读前清单如实记它）
    monkeypatch.setattr(jc_silver.silver, "keep_value_changes", original)
    tasks.jc_silver_rebuild(settings=env.settings)
    anchor = env.store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    manifest = env.manifest_summary()
    tables = {row["name"]: row["rows"] for row in manifest["tables"]}
    assert tables[jc_silver.MANIFEST_CATALOG] == 1
    assert env.ledger()[-1] == _built_row(anchor, new=0, manifest=manifest)


@pytest.mark.parametrize("shape", ["missing_file", "missing_view"])
def test_jc_silver_rebuild_defers_when_the_bridge_is_unavailable(
    tmp_path, monkeypatch, shape: str
) -> None:
    """票 11：语料桥缺席的两种形态——桥文件缺席（connect 抛错）/ 桥文件在而全集
    视图缺席（读全集抛错）。修前前者被「构建器异常」记成 failed、后者照常构建记
    built；修后都是让位：deferred、note 具名，银层不动、桥文件缺席时也不去重建桥。"""
    env = _JcSilverEnv(tmp_path, monkeypatch)
    tasks.jc_silver_rebuild(settings=env.settings)
    good = env.artifacts()
    if shape == "missing_file":
        corpus_duckdb.corpus_duckdb_path(env.store.root).unlink()

        def _fail_lockfree(*_args: object, **_kwargs: object) -> None:
            raise OSError("bridge unavailable")

        monkeypatch.setattr(corpus_duckdb, "connect_lockfree", _fail_lockfree)
        note = f"kickoff overrides degraded: {mapping.BRIDGE_UNAVAILABLE}"
    else:
        env.drop_universe_view()
        note = None  # 读失败的原文随 duckdb 版本走，只钉具名前缀与所指视图

    result = tasks.jc_silver_rebuild(settings=env.settings)

    got = str(result["deferred"])
    if note is not None:
        assert got == note
    else:
        assert got.startswith("kickoff overrides degraded: ")
        assert "fixture_universe" in got
    assert env.ledger()[-1][:3] == (
        publications.JC_SILVER_DATASET,
        publications.STATUS_DEFERRED,
        got,
    )
    assert env.artifacts() == good
    if shape == "missing_file":
        assert not corpus_duckdb.corpus_duckdb_path(env.store.root).exists()


def _cli_shells(
    monkeypatch: pytest.MonkeyPatch, env: _JcSilverEnv, bridge: str
) -> None:
    """手工路径的两个壳改到测试环境：``task_conn`` → 环境的运行面库；
    ``corpus_anchor`` → 指定的桥形态（``missing_file``=桥缺席 None，其余=真连接）。"""

    @contextmanager
    def conn_shell() -> Iterator[sqlite3.Connection]:
        conn = connect(env.settings.db_path)
        try:
            migrate(conn)
            yield conn
        finally:
            conn.close()

    @contextmanager
    def anchor() -> Iterator[duckdb.DuckDBPyConnection | None]:
        con = None if bridge == "missing_file" else corpus_duckdb.connect(env.settings)
        try:
            yield con
        finally:
            if con is not None:
                con.close()

    monkeypatch.setattr(cli, "task_conn", conn_shell)
    monkeypatch.setattr(cli, "corpus_anchor", anchor)


def _degrade_overrides(env: _JcSilverEnv, shape: str) -> tuple[str, str]:
    """把环境改成开球覆写降级的指定形态，返回 (降级原因, 桥形态)。

    ``missing_file``=桥文件缺席；``reads_empty``=桥在、视图在而全集读成空。
    """
    if shape == "reads_empty":
        env.write_universe([])
        return "fixture_universe empty with 1 universe-backed links", "healthy"
    corpus_duckdb.corpus_duckdb_path(env.store.root).unlink()
    return mapping.BRIDGE_UNAVAILABLE, "missing_file"


@pytest.mark.parametrize("shape", ["missing_file", "reads_empty"])
def test_jc_silver_cli_refuses_to_build_on_degraded_overrides(
    tmp_path, monkeypatch, capsys, shape: str
) -> None:
    """票 11 手工路径：开球覆写降级（桥缺席 / 全集读空）时不构建——银层不动、
    零 stdout、具名退出；``--allow-degraded-kickoff`` 显式越过才按台账开球构建，
    报告带 ``kickoff_overrides_degraded`` 具名原因。健康路径的报告不变。"""
    env = _JcSilverEnv(tmp_path, monkeypatch)
    _cli_shells(monkeypatch, env, "healthy")
    cli._cmd_jc_silver(
        cli.build_parser().parse_args(["jc-silver"]), settings=env.settings
    )
    healthy_payload = json.loads(capsys.readouterr().out)
    good = env.artifacts()
    assert healthy_payload["kickoff_overrides"] == 1
    assert "kickoff_overrides_degraded" not in healthy_payload

    reason, bridge = _degrade_overrides(env, shape)
    _cli_shells(monkeypatch, env, bridge)
    with pytest.raises(SystemExit, match="jc-silver") as excinfo:
        cli._cmd_jc_silver(
            cli.build_parser().parse_args(["jc-silver"]), settings=env.settings
        )
    assert capsys.readouterr().out == ""  # 不构建：没有成功路径的报告
    assert env.artifacts() == good
    # 显式越过：按台账开球构建
    cli._cmd_jc_silver(
        cli.build_parser().parse_args(["jc-silver", "--allow-degraded-kickoff"]),
        settings=env.settings,
    )
    assert reason in str(excinfo.value)

    payload = json.loads(capsys.readouterr().out)
    assert (payload["kickoff_overrides"], payload["kickoff_overrides_degraded"]) == (
        0,
        reason,
    )
    assert env.artifacts() != good  # 越过=真按台账开球重建了（本场台账无开球）


@pytest.mark.parametrize("shape", ["missing_file", "reads_empty"])
def test_jc_silver_cli_override_build_marks_the_meta_degraded(
    tmp_path, monkeypatch, capsys, shape: str
) -> None:
    """显式越过护栏建出来的银层在盘上自称降级（票 11 血缘）。

    修前 ``--allow-degraded-kickoff`` 用空覆写表重建、覆盖上一份好银层（历史
    回填场 kickoff 回落 NULL），降级原因只出现在 stdout 报告里——``_meta.json``
    没有这个键、手工路径又不落发布账，这份降级银层与健康构建不可区分，直到下周二
    定拍才自愈。修后 ``_meta.json`` 带 ``kickoff_overrides_degraded=<原因>``，其余
    字段不动。对照：健康构建（不带旗标 / 带旗标而覆写健康）的 ``_meta`` 无此键，
    与周定拍的健康产物逐字节相同——旗标本身不留痕，只有真降级才自称降级。
    """
    env = _JcSilverEnv(tmp_path, monkeypatch)
    _cli_shells(monkeypatch, env, "healthy")
    cli._cmd_jc_silver(
        cli.build_parser().parse_args(["jc-silver"]), settings=env.settings
    )
    capsys.readouterr()
    healthy = env.artifacts()
    assert "kickoff_overrides_degraded" not in env.meta()
    tasks.jc_silver_rebuild(settings=env.settings)  # 定拍健康路径：不经新入参
    cli._cmd_jc_silver(  # 带旗标而覆写健康：照常构建，不留痕
        cli.build_parser().parse_args(["jc-silver", "--allow-degraded-kickoff"]),
        settings=env.settings,
    )
    capsys.readouterr()
    assert env.artifacts() == healthy

    reason, bridge = _degrade_overrides(env, shape)
    _cli_shells(monkeypatch, env, bridge)
    cli._cmd_jc_silver(
        cli.build_parser().parse_args(["jc-silver", "--allow-degraded-kickoff"]),
        settings=env.settings,
    )
    capsys.readouterr()

    marked = env.artifacts()
    assert marked["data.parquet"] != healthy["data.parquet"]  # 真按台账开球重建了
    marked_meta = env.meta()
    manifest = marked_meta.pop("read_manifest")
    healthy_meta = json.loads(healthy["_meta.json"])
    # 读入清单如实记下降级那份的输入：覆写表一场都没有（健康那份有一场）
    healthy_manifest = healthy_meta.pop("read_manifest")
    tables = {row["name"]: row["rows"] for row in manifest["tables"]}
    assert tables[jc_silver.MANIFEST_OVERRIDES] == 0
    assert healthy_manifest != manifest
    assert marked_meta == {**healthy_meta, "kickoff_overrides_degraded": reason}


def test_supply_chain_report_carries_the_jc_silver_degradation_mark(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """供应链水位读口把 ``_meta`` 的降级标记原样带出（``jc_silver`` 节整份展开
    ``_meta``）：健康 ``_meta`` 没有这个键，报告里也不多出空值键。"""
    # 两次构建的 _meta 逐键比对：构建戳钉死，不让墙钟的秒边界翻进 built_at
    monkeypatch.setattr(jc_silver, "utc_now_iso", lambda: "2026-12-01T03:40:00+00:00")
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, [_JC_SP_BRONZE])
    conn = connect(":memory:")
    migrate(conn)
    try:
        jc_silver.build_sp_change_events(store, kickoff_overrides={})
        healthy = dict(publications.supply_chain_report(store, conn, None)["jc_silver"])
        jc_silver.build_sp_change_events(
            store,
            kickoff_overrides={},
            kickoff_overrides_degraded=mapping.BRIDGE_UNAVAILABLE,
        )
        degraded = dict(
            publications.supply_chain_report(store, conn, None)["jc_silver"]
        )
    finally:
        conn.close()
        store.close()
    assert "kickoff_overrides_degraded" not in healthy
    assert degraded.pop("kickoff_overrides_degraded") == mapping.BRIDGE_UNAVAILABLE
    assert degraded == healthy  # 读口只是带出这一键，别的不动


# ---------------------------------------------------------------------------
# 票 06：发布账的读/新增计数（逐拍证明执行及产物）
# ---------------------------------------------------------------------------

_START, _END = "2026-11-24T16:00:00+00:00", "2026-11-25T16:00:00+00:00"


def test_io_count_only_accepts_non_negative_integers() -> None:
    """读/新增计数只认非负整数；None/负数/布尔/字符串一律未知——0 只留给「确实是零」。"""
    assert publications.io_count(0) == 0
    assert publications.io_count(74_207) == 74_207
    for bad in (None, -1, True, "12", 1.5):
        assert publications.io_count(bad) is None
    assert publications.io_counts(True, -3) == {"reads": None, "new": None}


def test_attempt_details_carry_counts_and_read_older_rows_as_unknown() -> None:
    """逐次发布尝试带上读/新增计数；约定前的旧行没有这两键=未知（不读成 0）。"""
    conn = connect(":memory:")
    migrate(conn)
    try:
        publications.record_publication(  # 约定前的旧行
            conn,
            publications.GOLD_DATASET,
            status="built",
            ran_at="2026-11-25T00:45:00+00:00",
            inputs={"gold_rows": 49359},
        )
        publications.record_publication(
            conn,
            publications.GOLD_DATASET,
            status="built",
            ran_at="2026-11-25T00:46:00+00:00",
            inputs={"reads": 49359, "new": 59},
        )
        rows = publications.attempt_details_in_window(
            conn, publications.GOLD_DATASET, _START, _END
        )
        assert rows == [
            {
                "ran_at": "2026-11-25T00:45:00+00:00",
                "status": "built",
                "reads": None,
                "new": None,
            },
            {
                "ran_at": "2026-11-25T00:46:00+00:00",
                "status": "built",
                "reads": 49359,
                "new": 59,
            },
        ]
        assert publications.attempts_in_window(
            conn, publications.GOLD_DATASET, _START, _END
        ) == [
            ("2026-11-25T00:45:00+00:00", "built"),
            ("2026-11-25T00:46:00+00:00", "built"),
        ]
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("mode", "busy", "new_raw", "expected"),
    [
        ("skip", "", {}, (0, 0)),  # 零新工件：读到 0、零写入
        ("incremental", "", {"day": 2, "odds_1x2": 3}, (5, None)),  # 新增行数无现成统计
        ("full", "", {"day": 1}, (1, None)),
        ("deferred", "", {"day": 1}, (1, None)),
        ("degraded", "", {"day": 1}, (1, None)),
        ("skip", "held by remat", {"day": 4}, (None, None)),  # 锁被占：没读
    ],
)
def test_remat_publication_counts_new_artifacts_read(
    tmp_path, monkeypatch, mode, busy, new_raw, expected
) -> None:
    """remat 的 reads=自水位起读到的新工件数（skip 如实记 0；锁被占没读=未知）；
    new 只在 skip（零写入）时有据，其余模式报告里没有相对上一版的增量=未知。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    monkeypatch.setattr(
        tasks.srct_remat,
        "run_remat",
        lambda store, full: srct_remat.RematReport(
            mode=mode, busy=busy, new_raw=new_raw
        ),
    )
    tasks.srct_remat_run(settings=settings)
    row = _latest(settings, publications.SRCT_REMAT_DATASET)
    assert (row["inputs"]["reads"], row["inputs"]["new"]) == expected


def _write_gold_meta(root_corpus: Path, meta: object) -> None:
    root = CorpusStore(root_corpus).gold_path("goalx", publications.GOLD_DATASET)
    root.mkdir(parents=True, exist_ok=True)
    (root / "_meta.json").write_text(
        meta if isinstance(meta, str) else json.dumps(meta), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("prior", "expected"),
    [
        (None, (49359, 49359)),  # 盘上原本没有：写出的行全是新增
        ({"rows": 49300}, (49359, 59)),  # 相对盘上那版新增 59 行
        ({"gold_version": "x"}, (49359, None)),  # 盘上行数读不出：未知
        ("{broken", (49359, None)),
        ({"rows": 49400}, (49359, None)),  # 行数回缩：不取绝对值冒充新增
    ],
)
def test_gold_publication_counts_rows_read_and_new_rows(
    tmp_path, monkeypatch, prior, expected
) -> None:
    """Gold 的 reads=读入的全集行数（一场一行=产出行数）；new=相对构建前盘上行数的
    增量，基线须在构建改写它之前读。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    if prior is not None:
        _write_gold_meta(settings.corpus_root, prior)
    monkeypatch.setattr(
        tasks,
        "_gold_rebuild_segments",
        lambda *, settings, lock_held=False, spawn_segments=True: {
            "market": {},
            "gold": {"built_at": "2026-11-27T01:00:00+00:00", "rows": 49359},
        },
    )
    monkeypatch.setattr(tasks, "_duck_backlog", lambda resolved: {})
    tasks.gold_rebuild(settings=settings)
    row = _latest(settings, publications.GOLD_DATASET)
    assert (row["status"], row["inputs"]["reads"], row["inputs"]["new"]) == (
        "built",
        *expected,
    )


def test_jc_silver_new_is_unknown_when_the_prior_meta_has_no_event_counts(
    tmp_path, monkeypatch
) -> None:
    """盘上那份 _meta 读不出事件行数（旧行/坏体）：新增未知，读数（场数）照记。"""
    settings = Settings(db_path=tmp_path / "run.db", corpus_root=tmp_path / "corpus")
    _stub_jc_silver(
        monkeypatch,
        jc_silver.SilverJcSpReport(
            matches=72_207, built_at="2026-12-01T19:40:00+00:00", bronze_anchor="7000:1"
        ),
    )
    root = CorpusStore(settings.corpus_root).silver_path(
        "jc", publications.JC_SILVER_DATASET
    )
    root.mkdir(parents=True, exist_ok=True)
    (root / "_meta.json").write_text(
        '{"built_at": "2026-11-21T16:41:09+00:00"}', encoding="utf-8"
    )
    tasks.jc_silver_rebuild(settings=settings)
    row = _latest(settings, publications.JC_SILVER_DATASET)
    assert (row["inputs"]["reads"], row["inputs"]["new"]) == (72_207, None)
