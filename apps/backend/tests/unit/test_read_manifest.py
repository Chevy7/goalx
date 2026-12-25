"""实际读入清单（quant-data-repair 票 01）：读前量定、读后复核、变了就让位不发布。

合成语料走真实构建器（五玩法 Silver / HHAD Gold / match_features Gold）：
读前清单记下逐文件 (相对路径, 字节数, mtime_ns, sha256) 与表类输入的逻辑摘要；
构建完、写盘之前复核——parquet 换版/增删、Bronze 前缀被改写、表行集变了都抛
``InputDrift``，盘上一份好产物保持可读。真源网络永不进测试。
"""

from __future__ import annotations

import gzip
import json
import os
import pickle
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from goalx_backend.data import gold as gold_mod
from goalx_backend.data import jc_hhad_gold, silver
from goalx_backend.data import read_manifest as rm
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc, jc_silver

BEIJING = ZoneInfo("Asia/Shanghai")
KICKOFF_MS = int(datetime(2023, 9, 1, 18, 0, tzinfo=BEIJING).timestamp() * 1000)


# ---------------------------------------------------------------------------
# 清单原语
# ---------------------------------------------------------------------------


def _write_parquet(path: Path, value: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"a": [value]}), path, compression="none")


def _touch(path: Path) -> None:
    """同字节换 mtime：模拟「原子替换出了一版内容相同的文件」。"""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def test_file_sha256_full_and_prefix(tmp_path: Path) -> None:
    path = tmp_path / "bin"
    path.write_bytes(b"abcdefgh")
    assert rm.file_sha256(path) == rm.file_sha256(tmp_path / "bin", limit=8)
    # 前缀摘要只盖前 N 字节；limit 超过文件长度=读到 EOF 为止
    assert rm.file_sha256(path, limit=4) != rm.file_sha256(path)
    assert rm.file_sha256(path, limit=4) == rm.file_sha256(path, limit=4)
    assert rm.file_sha256(path, limit=99) == rm.file_sha256(path)


def test_parquet_entries_are_sorted_and_drift_names_every_change(
    tmp_path: Path,
) -> None:
    _write_parquet(tmp_path / "2023-24" / "p1" / "data.parquet", 1)
    _write_parquet(tmp_path / "2023-24" / "p2" / "data.parquet", 2)
    _write_parquet(tmp_path / "2022-23" / "p1" / "data.parquet", 3)
    (tmp_path / "_meta.json").write_text("{}", encoding="utf-8")  # 非 parquet 不入清单
    entries = rm.parquet_entries(tmp_path, dataset="silver:x")
    assert [e.rel for e in entries] == [
        "2022-23/p1/data.parquet",
        "2023-24/p1/data.parquet",
        "2023-24/p2/data.parquet",
    ]
    assert {e.dataset for e in entries} == {"silver:x"}
    assert all(len(e.sha256) == 64 for e in entries)
    assert rm.parquet_drift(tmp_path, entries, dataset="silver:x") == []
    # 目录缺席=空清单（空读由调用方记进 absent）
    assert rm.parquet_entries(tmp_path / "nope", dataset="silver:y") == []

    replaced = tmp_path / "2023-24" / "p1" / "data.parquet"
    _touch(replaced)
    _write_parquet(tmp_path / "2023-24" / "p3" / "data.parquet", 4)
    (tmp_path / "2022-23" / "p1" / "data.parquet").unlink()
    drift = rm.parquet_drift(tmp_path, entries, dataset="silver:x")
    assert len(drift) == 3
    assert any("2023-24/p1/data.parquet: replaced during build" in d for d in drift)
    assert any("2023-24/p3/data.parquet: added during build" in d for d in drift)
    assert any("2022-23/p1/data.parquet: removed during build" in d for d in drift)


def test_bronze_entry_pins_the_prefix_append_is_not_drift(tmp_path: Path) -> None:
    path = tmp_path / "sp_history.ndjson.gz"
    path.write_bytes(gzip.compress(b'{"sid":"a"}\n', mtime=0))
    entry = rm.bronze_entry(path, dataset="bronze:jc/sp_history")
    assert entry is not None
    assert entry.kind == rm.KIND_PREFIX
    assert entry.size == path.stat().st_size
    # 追加（append-only 的正常生长）：所读前缀逐字节未变 → 不算更新
    with path.open("ab") as fh:
        fh.write(gzip.compress(b'{"sid":"b"}\n', mtime=0))
    assert path.stat().st_size > entry.size
    assert rm.prefix_unchanged(path, entry)
    # 前缀被改写（截断重写）：算更新
    path.write_bytes(gzip.compress(b'{"sid":"c"}\n', mtime=0) + b"x" * 64)
    assert not rm.prefix_unchanged(path, entry)
    assert rm.bronze_entry(tmp_path / "absent.gz", dataset="bronze:x") is None


def test_rows_digest_tracks_content_not_insert_order() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b REAL);"
        "INSERT INTO t VALUES (1,'x',1.5),(2,NULL,-0.25);"
    )
    sql = "SELECT a, b FROM t ORDER BY id"
    first = rm.rows_digest(conn, sql)
    assert first == (2, rm.rows_digest(conn, sql)[1])
    conn.execute("UPDATE t SET b = 1.25 WHERE id = 2")
    assert rm.rows_digest(conn, sql) != first
    assert rm.rows_digest(conn, "SELECT a FROM t WHERE 0") == (
        0,
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )
    assert rm.mapping_digest([("b", 1), ("a", 2)]) == rm.mapping_digest(
        [("a", 2), ("b", 1)]
    )
    assert rm.mapping_digest([("a", 2)]) != rm.mapping_digest([("a", 3)])


def test_manifest_summary_names_empty_reads_and_round_trips(tmp_path: Path) -> None:
    root = tmp_path / "ds"
    _write_parquet(root / "p1" / "data.parquet", 1)
    manifest = rm.capture(
        "gold:x",
        rm.parquet_entries(root, dataset="silver:present"),
        tables=[rm.TableEntry(name="face:t", rows=3, sha256="f" * 64)],
        absent=["silver:missing"],
    )
    summary = manifest.summary()
    assert summary["schema"] == rm.MANIFEST_SCHEMA
    assert (summary["files"], summary["bytes"]) == (
        1,
        (root / "p1" / "data.parquet").stat().st_size,
    )
    assert summary["datasets"]["silver:present"] == {
        "files": 1,
        "bytes": summary["bytes"],
        "state": "read",
    }
    # 空读具名：声明为输入、此刻一个可读文件都没有
    assert summary["datasets"]["silver:missing"]["state"] == "empty"
    assert summary["tables"] == [{"name": "face:t", "rows": 3}]
    assert "f" * 64 not in json.dumps(summary)  # 表摘要全长只进旁车

    path = rm.write_manifest(tmp_path, manifest)
    assert path.name == rm.MANIFEST_BASENAME
    loaded = rm.read_manifest(tmp_path)
    assert loaded is not None
    assert loaded == manifest
    assert loaded.digest() == summary["digest"]
    assert re.fullmatch(r"[0-9a-f]{16}", summary["digest"])
    assert rm.read_manifest(tmp_path / "elsewhere") is None
    (tmp_path / rm.MANIFEST_BASENAME).write_text('{"schema": 99}', encoding="utf-8")
    with pytest.raises(ValueError, match="形状版本不识"):
        rm.read_manifest(tmp_path)
    with pytest.raises(ValueError, match="缺 files/tables"):
        rm.ReadManifest.from_dict({"schema": rm.MANIFEST_FILE_SCHEMA})


def test_check_drift_raises_a_pickle_safe_input_drift() -> None:
    rm.check_drift("gold:x", {"a": lambda: [], "b": lambda: []})  # 未变：静默返回
    with pytest.raises(rm.InputDrift, match=rm.DRIFT_NOTE) as caught:
        rm.check_drift(
            "gold:x", {"a": lambda: [], "b": lambda: ["f: replaced during build"]}
        )
    # 子进程里的构建器抛出后要经 pickle 回到父进程：属性不丢、缺省可重建
    restored = pickle.loads(pickle.dumps(caught.value))  # noqa: S301 自造对象，验 pickle 往返
    assert isinstance(restored, rm.InputDrift)
    assert restored.changes == {"b": ["f: replaced during build"]}
    assert "gold:x" in restored.detail
    assert rm.InputDrift("x").changes == {}


# ---------------------------------------------------------------------------
# CorpusStore：append-only 前缀封顶读
# ---------------------------------------------------------------------------


def test_corpus_store_bounded_bronze_reads(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    first = [{"sid": "a", "parser_version": "v1"}]
    store.append_bronze("jc", "sp_history", first)
    path = store.bronze_path("jc", "sp_history")
    pinned = path.stat().st_size
    store.append_bronze("jc", "sp_history", [{"sid": "b", "parser_version": "v1"}])
    # 按读前量定的前缀封顶：读取途中追加的行进不来
    assert store.read_bronze("jc", "sp_history", limit_bytes=pinned) == first
    assert list(store.iter_bronze_lines("jc", "sp_history", limit_bytes=pinned)) == [
        json.dumps(first[0], ensure_ascii=False)
    ]
    assert [r["sid"] for r in store.read_bronze("jc", "sp_history")] == ["a", "b"]
    assert len(list(store.iter_bronze_lines("jc", "sp_history"))) == 2
    assert store.read_bronze("jc", "absent") == []
    assert store.read_bronze(
        "jc", "sp_history", limit_bytes=10**9
    )  # limit 超长=读到 EOF


# ---------------------------------------------------------------------------
# 五玩法 Silver
# ---------------------------------------------------------------------------


def _sp_row(match_id: str, h: str = "2.10") -> dict[str, object]:
    value = {
        "oddsHistory": {
            "matchId": int(match_id),
            "leagueAbbName": "国际赛",
            "hadList": [
                {
                    "h": h,
                    "d": "3.20",
                    "a": "3.30",
                    "updateDate": "2026-09-23",
                    "updateTime": "09:17:34",
                }
            ],
            "hhadList": [],
            "ttgList": [],
            "crsList": [],
            "hafuList": [],
        }
    }
    return {
        "provider": jc.JC_PROVIDER,
        "dataset": jc.SP_DATASET,
        "sid": match_id,
        "fetched_at": "2026-09-26T01:00:00+00:00",
        "parser_version": jc.BRONZE_VERSION,
        "raw_sha": "x",
        "payload": value,
    }


def _shift_row(match_id: str, kickoff_utc: str) -> dict[str, object]:
    """jc_shift 台账一行（NOT NULL 列全给）。"""
    return {
        "match_id": match_id,
        "league": "",
        "home": "",
        "away": "",
        "kickoff_utc": kickoff_utc,
        "beats": 0,
        "last_seen_at": "",
        "finalized": 0,
        "code": "",
    }


def _silver_store(tmp_path: Path, rows: list[dict[str, object]]) -> CorpusStore:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, rows)
    return store


def _events(store: CorpusStore) -> list[dict[str, Any]]:
    parquet = (
        store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET) / "data.parquet"
    )
    return pq.read_table(
        parquet, columns=["match_id", "playtype", "odds_h"]
    ).to_pylist()


def _during_build(monkeypatch: pytest.MonkeyPatch, hook: Any) -> None:
    """把 ``hook`` 挂在「输入读完、写盘之前」：事件去重核是装配行的必经点。"""
    original = jc_silver.silver.keep_value_changes

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        hook()
        return result

    monkeypatch.setattr(jc_silver.silver, "keep_value_changes", wrapper)


def test_jc_silver_records_what_it_read(tmp_path: Path) -> None:
    store = _silver_store(tmp_path, [_sp_row("101"), _sp_row("102", "2.20")])
    store.upsert_jc_shift_match(_shift_row("101", "2026-09-23T18:00:00+00:00"))
    bronze = store.bronze_path(jc.JC_PROVIDER, jc.SP_DATASET)
    report = jc_silver.build_sp_change_events(
        store, kickoff_overrides={"102": KICKOFF_MS}
    )
    root = store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
    manifest = rm.read_manifest(root)
    assert manifest is not None
    assert manifest.label == jc_silver.MANIFEST_LABEL
    (bronze_entry,) = manifest.files
    assert bronze_entry.kind == rm.KIND_PREFIX
    assert (bronze_entry.rel, bronze_entry.size) == (bronze.name, bronze.stat().st_size)
    assert bronze_entry.sha256 == rm.file_sha256(bronze)
    tables = {entry.name: entry for entry in manifest.tables}
    assert tables[jc_silver.MANIFEST_CATALOG].rows == 1  # 台账面：一场
    assert tables[jc_silver.MANIFEST_OVERRIDES].rows == 1  # 注入的覆写：一场
    # 摘要进 _meta 与报告（发布账随报告带走），整份清单在旁车
    meta = silver.read_dataset_meta(root)
    assert meta["read_manifest"] == report.read_manifest == manifest.summary()
    assert meta["read_manifest"]["digest"] == manifest.digest()
    assert meta["read_manifest"]["datasets"] == {
        jc_silver.MANIFEST_BRONZE: {
            "files": 1,
            "bytes": bronze_entry.size,
            "state": "read",
        }
    }
    # 健康产物的 _meta 键集之外只多 read_manifest（降级键仍只在降级时出现）
    assert "kickoff_overrides_degraded" not in meta
    assert [(e["match_id"], e["odds_h"]) for e in _events(store)] == [
        ("101", 2.10),
        ("102", 2.20),
    ]


def test_jc_silver_names_an_absent_bronze_as_empty_read(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    report = jc_silver.build_sp_change_events(store)
    assert report.matches == 0
    assert report.read_manifest["datasets"][jc_silver.MANIFEST_BRONZE] == {
        "files": 0,
        "bytes": 0,
        "state": "empty",
    }


def test_jc_silver_appends_during_build_wait_for_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """构建期间 Bronze 追加：本次只消费读前量定的前缀（不缺尾也不混批），照常发布。"""
    store = _silver_store(tmp_path, [_sp_row("101")])

    def _append() -> None:
        store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, [_sp_row("102", "2.20")])

    _during_build(monkeypatch, _append)
    report = jc_silver.build_sp_change_events(store)
    assert report.matches == 1
    assert [e["match_id"] for e in _events(store)] == ["101"]
    manifest = rm.read_manifest(
        store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
    )
    assert manifest is not None
    (entry,) = manifest.files
    assert entry.size < store.bronze_path(jc.JC_PROVIDER, jc.SP_DATASET).stat().st_size
    # 下一次构建照常消费到追加的那场
    assert jc_silver.build_sp_change_events(store).matches == 2


def test_jc_silver_yields_when_the_catalog_changes_during_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """台账面在构建期间被改：读前清单与读后复核对不上——让位，盘上一份好银层不动。"""
    store = _silver_store(tmp_path, [_sp_row("101")])
    first = jc_silver.build_sp_change_events(store)
    root = store.silver_path(jc.JC_PROVIDER, jc_silver.SP_EVENT_DATASET)
    before = (root / "data.parquet").read_bytes(), (root / "_meta.json").read_bytes()

    def _upsert() -> None:
        store.upsert_jc_shift_match(_shift_row("101", "2026-09-30T18:00:00+00:00"))

    _during_build(monkeypatch, _upsert)
    with pytest.raises(rm.InputDrift, match=jc_silver.MANIFEST_CATALOG) as caught:
        jc_silver.build_sp_change_events(store)
    assert jc_silver.MANIFEST_CATALOG in caught.value.changes
    assert (
        (root / "data.parquet").read_bytes(),
        (root / "_meta.json").read_bytes(),
    ) == before
    assert rm.read_manifest(root).digest() == first.read_manifest["digest"]


# ---------------------------------------------------------------------------
# HHAD Gold
# ---------------------------------------------------------------------------


def _bridge_db(tmp_path: Path) -> Path:
    conn = sqlite3.connect(tmp_path / "bridge.db")
    conn.executescript(
        """
        CREATE TABLE jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT, tier TEXT, status TEXT,
            score_check TEXT, strict INTEGER, meta TEXT, method TEXT)
        """
    )
    conn.executemany(
        "INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)",
        [("m1", "s1", "tier1", "linked", "ok", 1, "{}", "name_day")],
    )
    conn.commit()
    conn.close()
    return tmp_path / "bridge.db"


def _duck_fixture() -> Any:
    import duckdb

    con = duckdb.connect()
    ko = datetime(2023, 9, 1, 18, 0)
    con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR, home VARCHAR,
            away VARCHAR, kickoff TIMESTAMP)
        """
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES ('s1', '英超', '2023-24', 'a', 'b', ?)",
        [ko],
    )
    con.execute(
        """
        CREATE TABLE jc_sp_change_event (
            match_id VARCHAR, playtype VARCHAR, outcome VARCHAR, goal_line DOUBLE,
            published_at TIMESTAMP WITH TIME ZONE, observed_at TIMESTAMP WITH TIME ZONE,
            source_order INTEGER, odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
            sp DOUBLE, kickoff TIMESTAMP WITH TIME ZONE, league VARCHAR)
        """
    )
    con.execute(
        """
        INSERT INTO jc_sp_change_event
        VALUES ('m1', 'hhad', NULL, -1.0, ?, NULL, 0, 4.10, 3.40, 1.70,
                NULL, NULL, '英超')
        """,
        [datetime.fromtimestamp((KICKOFF_MS - 120 * 60_000) / 1000, tz=UTC)],
    )
    return con


def _hhad_store(tmp_path: Path) -> CorpusStore:
    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(
        "jc",
        "sp_history",
        [{"sid": "m1", "fetched_at": "2023-08-31T10:00:00+08:00", "payload": {}}],
    )
    _write_parquet(store.silver_path("jc", "jc_sp_change_event") / "data.parquet", 1)
    _write_parquet(
        store.silver_path("srct", "fixture_universe")
        / "2023-24"
        / "p"
        / "data.parquet",
        2,
    )
    return store


def test_hhad_gold_records_what_it_read_and_consumers_can_recheck(
    tmp_path: Path,
) -> None:
    store = _hhad_store(tmp_path)
    bridge = _bridge_db(tmp_path)
    con = _duck_fixture()
    try:
        report = jc_hhad_gold.build_jc_hhad_gold(store, con, bridge)
    finally:
        con.close()
    root = store.gold_path("goalx", "jc_hhad_close")
    manifest = rm.read_manifest(root)
    assert manifest is not None
    assert silver.read_dataset_meta(root)["read_manifest"] == report["read_manifest"]
    assert report["read_manifest"]["digest"] == manifest.digest()
    datasets = manifest.datasets()
    assert datasets[jc_hhad_gold.MANIFEST_JC_SILVER]["files"] == 1
    assert datasets[jc_hhad_gold.MANIFEST_FIXTURES]["files"] == 1
    # 轻量赛程目录缺席=空读具名（缺可读版本看得见，不静默）
    assert datasets[jc_hhad_gold.MANIFEST_CATALOG] == {
        "files": 0,
        "bytes": 0,
        "state": "empty",
    }
    bronze = next(iter(manifest.files_of(jc_hhad_gold.MANIFEST_BRONZE)))
    assert bronze.sha256 == rm.file_sha256(store.bronze_path("jc", "sp_history"))
    (bridge_entry,) = manifest.tables
    assert (bridge_entry.name, bridge_entry.rows) == (jc_hhad_gold.MANIFEST_BRIDGE, 1)
    # 消费者复核：此刻一致；身份面换版后点名哪一路
    assert jc_hhad_gold.verify_inputs_unchanged(store, bridge)["consistent"] is True
    conn = sqlite3.connect(bridge)
    conn.execute(
        "INSERT INTO jc_srct_catalog VALUES"
        " ('m2','s2','tier2','linked',NULL,1,'{}','name_day')"
    )
    conn.commit()
    conn.close()
    verdict = jc_hhad_gold.verify_inputs_unchanged(store, bridge)
    assert verdict["consistent"] is False
    assert list(verdict["diff"]) == [jc_hhad_gold.MANIFEST_BRIDGE]
    # 没有清单旁车的旧产物：无从核对=None，不假装一致
    (root / rm.MANIFEST_BASENAME).unlink()
    assert jc_hhad_gold.verify_inputs_unchanged(store, bridge) == {
        "consistent": None,
        "recorded": None,
        "diff": {},
    }


def test_hhad_gold_yields_when_silver_is_replaced_during_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _hhad_store(tmp_path)
    bridge = _bridge_db(tmp_path)
    con = _duck_fixture()
    try:
        jc_hhad_gold.build_jc_hhad_gold(store, con, bridge)
        root = store.gold_path("goalx", "jc_hhad_close")
        before = (
            (root / "all" / "data.parquet").read_bytes(),
            (root / "_meta.json").read_bytes(),
        )
        part = store.silver_path("jc", "jc_sp_change_event") / "data.parquet"
        original = jc_hhad_gold.load_single_flags

        def _replace_then_read(store_arg: CorpusStore, **kwargs: Any) -> Any:
            # 面已从 Silver 读出；此刻并发重建换掉了同一个 parquet
            data = part.read_bytes()
            tmp = part.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.utime(tmp, ns=(1, 1))
            tmp.replace(part)
            return original(store_arg, **kwargs)

        monkeypatch.setattr(jc_hhad_gold, "load_single_flags", _replace_then_read)
        with pytest.raises(
            rm.InputDrift, match=jc_hhad_gold.MANIFEST_JC_SILVER
        ) as caught:
            jc_hhad_gold.build_jc_hhad_gold(store, con, bridge)
    finally:
        con.close()
    assert (
        "replaced during build"
        in caught.value.changes[jc_hhad_gold.MANIFEST_JC_SILVER][0]
    )
    root = store.gold_path("goalx", "jc_hhad_close")
    assert (
        (root / "all" / "data.parquet").read_bytes(),
        (root / "_meta.json").read_bytes(),
    ) == before


def test_manifest_helpers_agree_with_dataset_digest(tmp_path: Path) -> None:
    """清单摘要随内容变；同内容重建（新 mtime）清单摘要也变——它钉的是「哪一版文件」。"""
    root = tmp_path / "ds"
    _write_parquet(root / "p" / "data.parquet", 1)
    first = rm.capture("x", rm.parquet_entries(root, dataset="d"))
    _write_parquet(root / "p" / "data.parquet", 1)
    _touch(root / "p" / "data.parquet")
    second = rm.capture("x", rm.parquet_entries(root, dataset="d"))
    assert silver.dataset_digest(root) == silver.dataset_digest(root)  # 内容摘要不变
    assert first.digest() != second.digest()
    assert [e.sha256 for e in first.files] == [e.sha256 for e in second.files]


def test_match_features_manifest_lists_every_silver_input() -> None:
    labels = set(gold_mod._manifest_silver())
    assert labels == {
        "silver:srct/fixture_universe",
        "silver:srct/market_quote",
        "silver:srct/odds_change_event",
        "silver:srct/xg_observation",
        "silver:elo/elo_self",
    }
    assert [name for name, _sql in gold_mod._FACE_DIGEST_SQL] == [
        "face:hist_matches",
        "face:understat_matches",
        "face:admin_match_exclusions",
    ]
