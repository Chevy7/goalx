"""CorpusStore 写入语义测试：跨进程 append 互斥（bronze 撕裂回归）。"""

from __future__ import annotations

import errno
import gzip
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from goalx_backend.data import corpus_store
from goalx_backend.data.corpus_store import CorpusStore

# 两写者并发 append 同一 bronze 文件——2026-10-03 前无锁会 gzip member
# 交错撕裂（真树四数据集尾部 BAD 实测）。flock 修复的回归锁。
_WORKER = """
import sys
from pathlib import Path
from goalx_backend.data.corpus_store import CorpusStore
store = CorpusStore(Path(sys.argv[1]))
for i in range(30):
    store.append_bronze("p", "d", [
        {"sid": f"{sys.argv[2]}-{i}-{j}", "dataset": "d", "provider": "p",
         "fetched_at": "2026-10-03T00:00:00+00:00", "parser_version": "v1",
         "raw_sha": "x", "payload": {}}
        for j in range(10)
    ])
store.close()
"""

# 两写者并发覆写同一 raw 键（boundary-hardening 票 03）：文件序与台账序
# 无互斥时会交叉——盘上 B 体、台账 A sha，verify_raw 误报腐化
_WORKER_RAW = """
import sys
from pathlib import Path
from goalx_backend.data.corpus_store import CorpusStore
store = CorpusStore(Path(sys.argv[1]))
for i in range(150):
    store.ingest_raw("p", "d", "same-key", f"{sys.argv[2]}-{i}".encode())
store.close()
"""


def test_append_bronze_concurrent_no_tear(tmp_path: Path) -> None:
    procs = [
        subprocess.Popen(  # noqa: S603 固定内联脚本+测试解释器
            [sys.executable, "-c", _WORKER, str(tmp_path), tag],
        )
        for tag in ("a", "b")
    ]
    for p in procs:
        assert p.wait() == 0

    bronze_file = tmp_path / "bronze" / "p" / "d.ndjson.gz"
    with gzip.open(bronze_file, "rt", encoding="utf-8") as h:
        lines = [line for line in h if line.strip()]
    assert len(lines) == 600  # 2 写者 × 30 批 × 10 行，零撕裂零丢失
    sids = {json.loads(line)["sid"] for line in lines}
    assert len(sids) == 600


def test_append_bronze_disk_full_discards_torn_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CorpusStore(tmp_path)
    store.append_bronze("p", "d", [{"sid": "before"}])
    write_header = gzip.GzipFile._write_gzip_header

    def fail_after_header(stream: gzip.GzipFile, compresslevel: int) -> None:
        write_header(stream, compresslevel)
        raise OSError(errno.ENOSPC, "disk full")

    with monkeypatch.context() as patch:
        patch.setattr(gzip.GzipFile, "_write_gzip_header", fail_after_header)
        with pytest.raises(OSError, match="disk full"):
            store.append_bronze("p", "d", [{"sid": "failed"}])
    store.append_bronze("p", "d", [{"sid": "after"}])

    assert store.read_bronze("p", "d") == [{"sid": "before"}, {"sid": "after"}]


def test_append_bronze_fsync_failure_rolls_back_with_ftruncate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CorpusStore(tmp_path)
    store.append_bronze("p", "d", [{"sid": "before"}])
    real_fsync = os.fsync
    calls = 0

    def fail_first_fsync(fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(errno.ENOSPC, "simulated write fail")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_first_fsync)
    with pytest.raises(OSError, match="simulated write fail"):
        store.append_bronze("p", "d", [{"sid": "failed"}])
    assert store.read_bronze("p", "d") == [{"sid": "before"}]


def test_heal_corrupt_bronze_preserves_timestamps_and_raw_mtime_fallback(
    tmp_path: Path,
) -> None:
    import hashlib
    from datetime import UTC, datetime

    store = CorpusStore(tmp_path)
    body_intact = b'{"ok": 1}'
    body_ledger = b'{"ok": 2}'
    body_orphan = b'{"ok": 3}'
    sha_intact = hashlib.sha256(body_intact).hexdigest()
    store.ingest_raw("p", "d", "100", body_intact, ext=".json")
    store.ingest_raw("p", "d", "200", body_ledger, ext=".json")
    # 100 的台账时刻与完好前缀行对齐（避免误触发"更新抓件"重放）
    intact_ts = "2026-11-25T00:00:00+00:00"
    store._checkpoint().execute(
        "UPDATE raw_artifacts SET fetched_at=?"
        " WHERE provider='p' AND dataset='d' AND key='100'",
        (intact_ts,),
    )
    store._checkpoint().commit()
    # 覆写 200 的历史抓取时刻，验证重放严格继承台账原时刻而非当前钟
    orig_ts = "2026-11-28T16:30:28+00:00"
    store._checkpoint().execute(
        "UPDATE raw_artifacts SET fetched_at=?"
        " WHERE provider='p' AND dataset='d' AND key='200'",
        (orig_ts,),
    )
    store._checkpoint().commit()
    # 300 只有盘上 raw 文件、无台账行 → 取 mtime 并标注 raw_mtime
    orphan_path = store.raw_path("p", "d", "300", ext=".json")
    orphan_path.parent.mkdir(parents=True, exist_ok=True)
    orphan_path.write_bytes(gzip.compress(body_orphan))
    orphan_dt = datetime(2026, 11, 20, 8, 15, 0, tzinfo=UTC)
    os.utime(orphan_path, (orphan_dt.timestamp(), orphan_dt.timestamp()))

    # 写入一个完好行，再在尾部注入损坏 gzip 字节
    store.append_bronze(
        "p",
        "d",
        [
            {
                "provider": "p",
                "dataset": "d",
                "sid": "100",
                "fetched_at": "2026-11-25T00:00:00+00:00",
                "parser_version": "v1",
                "raw_sha": sha_intact,
                "payload": {"ok": 1},
            }
        ],
    )
    bronze_file = store.bronze_path("p", "d")
    with bronze_file.open("ab") as fh:
        fh.write(b"\x1f\x8b\x08\x00corrupt-trailing-member")
    orig_corrupt_bytes = bronze_file.read_bytes()

    def replay(
        key: str, body: bytes, fetched_at: str, provenance: str
    ) -> dict[str, object]:
        row: dict[str, object] = {
            "provider": "p",
            "dataset": "d",
            "sid": key,
            "fetched_at": fetched_at,
            "parser_version": "v1",
            "raw_sha": hashlib.sha256(body).hexdigest(),
            "payload": json.loads(body),
        }
        if provenance != "raw_artifacts":
            row["timestamp_provenance"] = provenance
        return row

    report = store.heal_corrupt_bronze("p", "d", raw_ext=".json", replay_fn=replay)
    assert report.healed is True
    assert report.intact_rows == 1
    assert report.replayed_rows == 2
    assert report.raw_mtime_fallbacks == 1
    assert report.quarantine_path is not None
    assert Path(report.quarantine_path).read_bytes() == orig_corrupt_bytes

    rows = {str(r["sid"]): r for r in store.read_bronze("p", "d")}
    assert set(rows) == {"100", "200", "300"}
    assert rows["200"]["fetched_at"] == orig_ts
    assert "timestamp_provenance" not in rows["200"]
    assert rows["300"]["fetched_at"] == orphan_dt.isoformat(timespec="seconds")
    assert rows["300"]["timestamp_provenance"] == "raw_mtime"
    records = store.quarantine_records(layer="bronze")
    assert len(records) == 1
    assert records[0]["replayed_rows"] == 2
    store.close()


def test_heal_corrupt_bronze_replays_beats_in_chronological_order_for_latest_wins(
    tmp_path: Path,
) -> None:
    """回归：重放按 (fetched_at, rowid, 裸键后置) 排序，确保裸终版盖住 @open/@close。"""
    import hashlib

    from goalx_backend.data import silver

    store = CorpusStore(tmp_path)
    t0 = "2026-11-30T01:00:00+00:00"
    t1 = "2026-12-01T01:00:00+00:00"
    t2 = "2026-12-02T01:00:00+00:00"
    bodies = {
        "90001@open": (b'{"beat": "open"}', t0),
        "90001@close": (b'{"beat": "close"}', t1),
        "90001": (b'{"beat": "final"}', t2),
    }
    for key, (body, ts) in bodies.items():
        store.ingest_raw("p", "d", key, body, ext=".js")
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at=?"
            " WHERE provider='p' AND dataset='d' AND key=?",
            (ts, key),
        )
        store._checkpoint().commit()

    # Bronze 前缀仅保留 @open，随后注入损坏成员
    open_body, open_ts = bodies["90001@open"]
    store.append_bronze(
        "p",
        "d",
        [
            {
                "provider": "p",
                "dataset": "d",
                "sid": "90001",
                "fetched_at": open_ts,
                "parser_version": "v1",
                "raw_sha": hashlib.sha256(open_body).hexdigest(),
                "payload": json.loads(open_body),
            }
        ],
    )
    with store.bronze_path("p", "d").open("ab") as fh:
        fh.write(b"\x1f\x8b\x08\x00corrupt")

    def replay(
        key: str, body: bytes, fetched_at: str, _provenance: str
    ) -> dict[str, object]:
        return {
            "provider": "p",
            "dataset": "d",
            "sid": key.split("@", 1)[0],
            "fetched_at": fetched_at,
            "parser_version": "v1",
            "raw_sha": hashlib.sha256(body).hexdigest(),
            "payload": json.loads(body),
        }

    report = store.heal_corrupt_bronze("p", "d", raw_ext=".js", replay_fn=replay)
    assert report.healed is True
    assert report.replayed_rows == 2
    rows = store.read_bronze("p", "d")
    assert [str(r["fetched_at"]) for r in rows] == [t0, t1, t2]
    latest = silver.latest_bronze_rows(store, "p", "d", "v1")
    assert latest["90001"]["payload"] == {"beat": "final"}
    store.close()


def test_heal_corrupt_bronze_aba_revert_and_same_second_and_version(
    tmp_path: Path,
) -> None:
    """回归：A→B→A 回调不丢最新行；同秒终版不被旧拍盖住；旧版本不拦重放。"""
    import hashlib

    from goalx_backend.data import silver

    store = CorpusStore(tmp_path)
    t0, t1, t2 = (
        "2026-11-30T01:00:00+00:00",
        "2026-12-01T01:00:00+00:00",
        "2026-12-02T01:00:00+00:00",
    )
    body_x = b'{"v": "x"}'
    body_y = b'{"v": "y"}'
    for key, body, ts in (
        ("90001@open", body_x, t0),
        ("90001@mid", body_y, t1),
        ("90001", body_x, t2),
        ("90002@open", body_x, t0),
        ("90002", body_y, t0),
        ("90003", body_x, t0),
    ):
        store.ingest_raw("p", "d", key, body, ext=".js")
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at=?"
            " WHERE provider='p' AND dataset='d' AND key=?",
            (ts, key),
        )
        store._checkpoint().commit()

    # 完好前缀含：90001@open (v2, X, t0)、90002 终版 (v2, Y, t0)、90003 旧版 (v1, X, t0)
    store.append_bronze(
        "p",
        "d",
        [
            {
                "provider": "p",
                "dataset": "d",
                "sid": "90001",
                "fetched_at": t0,
                "parser_version": "v2",
                "raw_sha": hashlib.sha256(body_x).hexdigest(),
                "payload": {"v": "x", "k": "open"},
            },
            {
                "provider": "p",
                "dataset": "d",
                "sid": "90002",
                "fetched_at": t0,
                "parser_version": "v2",
                "raw_sha": hashlib.sha256(body_y).hexdigest(),
                "payload": {"v": "y", "k": "final"},
            },
            {
                "provider": "p",
                "dataset": "d",
                "sid": "90003",
                "fetched_at": t0,
                "parser_version": "v1",
                "raw_sha": hashlib.sha256(body_x).hexdigest(),
                "payload": {"v": "x", "k": "old_ver"},
            },
        ],
    )
    with store.bronze_path("p", "d").open("ab") as fh:
        fh.write(b"\x1f\x8b\x08\x00corrupt")

    def replay(
        key: str, body: bytes, fetched_at: str, _provenance: str
    ) -> dict[str, object]:
        return {
            "provider": "p",
            "dataset": "d",
            "sid": key.split("@", 1)[0],
            "fetched_at": fetched_at,
            "parser_version": "v2",
            "raw_sha": hashlib.sha256(body).hexdigest(),
            "payload": {**json.loads(body), "k": key},
        }

    report = store.heal_corrupt_bronze("p", "d", raw_ext=".js", replay_fn=replay)
    assert report.healed is True
    latest = silver.latest_bronze_rows(store, "p", "d", "v2")
    assert latest["90001"]["payload"] == {"v": "x", "k": "90001"}
    assert latest["90002"]["payload"] == {"v": "y", "k": "final"}
    assert latest["90003"]["payload"] == {"v": "x", "k": "90003"}
    store.close()


def test_heal_corrupt_bronze_pre_read_skip_respects_expected_version(
    tmp_path: Path,
) -> None:
    """流式自愈：指定 expected_parser_version 时跳过已完好行重放，升版仍重放。"""
    import hashlib

    store = CorpusStore(tmp_path)
    t0 = "2026-11-30T01:00:00+00:00"
    t1 = "2026-12-01T01:00:00+00:00"
    body_intact = b'{"v": "intact"}'
    body_tail = b'{"v": "tail"}'
    store.ingest_raw("p", "d", "100", body_intact, ext=".js")
    store.ingest_raw("p", "d", "200", body_tail, ext=".js")
    for key, ts in (("100", t0), ("200", t1)):
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at=?"
            " WHERE provider='p' AND dataset='d' AND key=?",
            (ts, key),
        )
    store._checkpoint().commit()

    store.append_bronze(
        "p",
        "d",
        [
            {
                "provider": "p",
                "dataset": "d",
                "sid": "100",
                "fetched_at": t0,
                "parser_version": "v1",
                "raw_sha": hashlib.sha256(body_intact).hexdigest(),
                "payload": json.loads(body_intact),
            }
        ],
    )
    with store.bronze_path("p", "d").open("ab") as fh:
        fh.write(b"\x1f\x8b\x08\x00corrupt-tail")

    calls_v1: list[str] = []

    def replay_v1(
        key: str, body: bytes, fetched_at: str, _provenance: str
    ) -> dict[str, object]:
        calls_v1.append(key)
        return {
            "provider": "p",
            "dataset": "d",
            "sid": key,
            "fetched_at": fetched_at,
            "parser_version": "v1",
            "raw_sha": hashlib.sha256(body).hexdigest(),
            "payload": json.loads(body),
        }

    report = store.heal_corrupt_bronze(
        "p",
        "d",
        raw_ext=".js",
        replay_fn=replay_v1,
        expected_parser_version="v1",
    )
    assert report.healed is True
    assert report.intact_rows == 1
    assert report.replayed_rows == 1
    assert calls_v1 == ["200"]

    # Second scenario: intact row is v1 while expected_parser_version is v2 → replays.
    with store.bronze_path("p", "d").open("ab") as fh:
        fh.write(b"\x1f\x8b\x08\x00corrupt-again")
    calls_v2: list[str] = []

    def replay_v2(
        key: str, body: bytes, fetched_at: str, _provenance: str
    ) -> dict[str, object]:
        calls_v2.append(key)
        return {
            "provider": "p",
            "dataset": "d",
            "sid": key,
            "fetched_at": fetched_at,
            "parser_version": "v2",
            "raw_sha": hashlib.sha256(body).hexdigest(),
            "payload": json.loads(body),
        }

    report_v2 = store.heal_corrupt_bronze(
        "p",
        "d",
        raw_ext=".js",
        replay_fn=replay_v2,
        expected_parser_version="v2",
    )
    assert report_v2.healed is True
    assert report_v2.replayed_rows == 2
    assert calls_v2 == ["100", "200"]
    store.close()


def test_bronze_sid_cache_anchor_recheck_on_external_replace(tmp_path: Path) -> None:
    """外部替换 bronze 文件：缓存锚复核即弃缓存重扫（跨进程掩盖根治）。"""
    store = CorpusStore(tmp_path)
    try:
        store.append_bronze(
            "p",
            "d",
            [
                {
                    "sid": "old",
                    "dataset": "d",
                    "provider": "p",
                    "fetched_at": "2026-10-07T00:00:00+00:00",
                    "parser_version": "v1",
                    "raw_sha": "x",
                    "payload": {},
                }
            ],
        )
        assert store.bronze_sids("p", "d", "v1") == {"old"}  # 缓存就位
        # 外部重建：整文件替换不走 append——命中路径复核文件锚，即时弃缓存
        body = "\n".join(
            json.dumps(
                {
                    "sid": sid,
                    "dataset": "d",
                    "provider": "p",
                    "fetched_at": "2026-10-07T00:00:00+00:00",
                    "parser_version": "v2",
                    "raw_sha": "x",
                    "payload": {},
                }
            )
            for sid in ("new-a", "new-b")
        )
        store.bronze_path("p", "d").write_bytes(gzip.compress(body.encode()))
        assert store.bronze_sids("p", "d", "v1") == set()  # 不再被旧缓存掩盖
        assert store.bronze_sids("p", "d", "v2") == {"new-a", "new-b"}
        # reset 仍可显式强制（重建脚本声明式失效，不依赖缓存状态）
        store.reset_bronze_index("p", "d")
        assert store.bronze_sids("p", "d", "v2") == {"new-a", "new-b"}
        assert store.bronze_sids("p", "d", "v1") == set()
    finally:
        store.close()


def test_ingest_raw_overwrite_updates_ledger(tmp_path: Path) -> None:
    """correctness F1（2026-11-02）：每日槽键（@gap-*）以不同体覆写——
    台账行必须跟盘上最新体（sha/fetched_at），否则 verify_raw 误报腐化、
    取证时间错档；首写键行为与 INSERT OR IGNORE 时代逐位一致。"""
    import hashlib

    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ingest_raw("srct", "bfdata", "@gap-20261102", b"body-one")
        store.ingest_raw("srct", "bfdata", "@gap-20261102", b"body-two")
        assert store.read_raw("srct", "bfdata", "@gap-20261102") == b"body-two"
        assert (
            store.raw_sha("srct", "bfdata", "@gap-20261102")
            == hashlib.sha256(b"body-two").hexdigest()
        )
        assert store.verify_raw("srct", "bfdata", "@gap-20261102")
    finally:
        store.close()


def test_raw_fetched_at_point_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单键点读台账原抓取时刻：无记录 None；覆写跟盘上最新体；数据集/键隔离。"""
    clock = {"now": "2026-11-20T10:00:00+00:00"}
    monkeypatch.setattr(corpus_store, "utc_now_iso", lambda: clock["now"])
    store = CorpusStore(tmp_path / "corpus")
    try:
        assert store.raw_fetched_at("srct", "odds_1x2d", "k1") is None
        store.ingest_raw("srct", "odds_1x2d", "k1", b"body-one")
        assert store.raw_fetched_at("srct", "odds_1x2d", "k1") == clock["now"]
        clock["now"] = "2026-11-21T10:00:00+00:00"
        store.ingest_raw("srct", "odds_1x2d", "k1", b"body-two")
        assert store.raw_fetched_at("srct", "odds_1x2d", "k1") == clock["now"]
        assert store.raw_fetched_at("srct", "odds_1x2d", "k2") is None
        assert store.raw_fetched_at("srct", "day_page", "k1") is None
        assert store.raw_fetched_at("bfdata", "odds_1x2d", "k1") is None
    finally:
        store.close()


def test_shift_matches_out_of_scope_read(tmp_path: Path) -> None:
    """范围重评扫描入口：只回 in_scope=0 行，带全部列（改写时既有列可原样回写）。"""
    store = CorpusStore(tmp_path / "corpus")
    try:
        assert store.shift_matches_out_of_scope() == []
        for sid, league, in_scope in (("91001", "英超", 1), ("91002", "墨西联", 0)):
            store.upsert_shift_match(
                {
                    "sid": sid,
                    "league": league,
                    "home": "主",
                    "away": "客",
                    "kickoff_utc": "2026-11-06T19:00:00+00:00",
                    "in_scope": in_scope,
                    "beats": 1,
                    "last_beat_at": "2026-11-05T10:00:00+00:00",
                }
            )
        rows = store.shift_matches_out_of_scope()
        assert [row["sid"] for row in rows] == ["91002"]
        assert rows[0]["in_scope"] == 0
        assert rows[0]["league"] == "墨西联"
        assert rows[0]["first_seen_at"]  # first_seen_at 等非回写列也在行里
    finally:
        store.close()


def test_ingest_raw_ledger_busy_leaves_official_file_untouched(
    tmp_path: Path,
) -> None:
    """票 11③：checkpoint 锁竞争在改正式文件**之前**失败——BEGIN IMMEDIATE
    先于 replace 取写事务，busy 时官方字节零触碰（旧序 replace 先行=文件
    新/台账旧）；锁让位后重写一次即收敛。"""
    import hashlib
    import sqlite3 as sq

    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ingest_raw("srct", "bfdata", "k1", b"body-one")
        official = store.raw_path("srct", "bfdata", "k1")
        before = official.read_bytes()
        # 外部连接持 checkpoint 写事务不提交 → 本进程 BEGIN IMMEDIATE
        # 让位；store 侧换短 timeout 连接复现 busy（默认 5s 不等满）
        holder = sq.connect(store.checkpoint_path, timeout=0.05)
        holder.execute("BEGIN IMMEDIATE")
        holder.execute(
            "INSERT INTO raw_artifacts (provider, dataset, key, sha256, path,"
            " byte_size, fetched_at) VALUES ('x','x','hold','h','p',0,'t')"
        )
        store._conn.close()  # type: ignore[union-attr]
        store._conn = sq.connect(store.checkpoint_path, timeout=0.05)  # type: ignore[assignment]
        store._conn.row_factory = sq.Row  # type: ignore[union-attr]
        try:
            with pytest.raises(sq.OperationalError, match="locked"):
                store.ingest_raw("srct", "bfdata", "k1", b"body-two")
            # 官方文件零触碰：字节仍是旧体（票 11③ 核心断言）
            assert official.read_bytes() == before
            assert not list(official.parent.glob("*.part"))  # tmp 失败自清
        finally:
            holder.rollback()
            holder.close()
        # 锁让位后重写：文件+台账同新体（收敛）
        store.ingest_raw("srct", "bfdata", "k1", b"body-two")
        assert store.read_raw("srct", "bfdata", "k1") == b"body-two"
        assert (
            store.raw_sha("srct", "bfdata", "k1")
            == hashlib.sha256(b"body-two").hexdigest()
        )
    finally:
        store.close()


def test_ingest_raw_crash_window_converges_on_rewrite(tmp_path: Path) -> None:
    """票 11③ 后置窗口：replace 后 commit 前失败（进程崩溃形态）——文件
    新/台账旧 sha，verify_raw 如实报腐化；同键重写一次即收敛（不回滚
    文件）。"""
    import hashlib

    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ingest_raw("srct", "bfdata", "k1", b"body-one")
        store._checkpoint()  # 台账就绪（首建表后路径不变）
        real_replace = Path.replace

        def _crash_after_replace(self: Path, target: str | Path) -> Path:
            result = real_replace(self, target)
            if self.name.endswith(".part") and "k1" in str(target):
                raise RuntimeError("injected: crash after replace")
            return result

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(Path, "replace", _crash_after_replace)
            with pytest.raises(RuntimeError, match="crash after replace"):
                store.ingest_raw("srct", "bfdata", "k1", b"body-two")
        # 文件已新体、台账仍旧 sha → 对账如实报腐化（诚实缺，不冒充一致）
        assert store.read_raw("srct", "bfdata", "k1") == b"body-two"
        assert not store.verify_raw("srct", "bfdata", "k1")
        # 同键重写一次：文件+台账收敛，对账恢复
        store.ingest_raw("srct", "bfdata", "k1", b"body-two")
        assert store.verify_raw("srct", "bfdata", "k1")
        assert (
            store.raw_sha("srct", "bfdata", "k1")
            == hashlib.sha256(b"body-two").hexdigest()
        )
    finally:
        store.close()


# ---- remat 锁原子性（boundary-hardening 票 02，P1-2） ----


def _contend(
    tag: str,
    store: CorpusStore,
    token: str,
    barrier: threading.Barrier,
    acquired: threading.Event,
    release: threading.Event,
    results: dict[str, object | None],
) -> None:
    """一个竞争者：barrier 同拍获锁，持锁至主线程放行（连接线程亲和：
    acquire/release/close 全在本线程）。"""
    barrier.wait()
    results[tag] = store.try_acquire_remat_lock(
        stale_after_seconds=3600.0, run_token=token
    )
    acquired.set()
    release.wait()
    store.release_remat_lock(token)
    store.close()


def test_remat_lock_concurrent_acquire_single_winner(tmp_path: Path) -> None:
    """票 02 验收①：两线程各持独立连接 barrier 同拍 acquire——恰一个
    成功，另一个拿到持锁行（含胜者 token）。连跑多轮钉死检查+写入
    原子性（SELECT/UPSERT 分离的旧实现下两连接可双双获锁）。"""
    root = tmp_path / "corpus"
    seed = CorpusStore(root)
    seed.ensure_tree()
    seed.close()
    for round_no in range(25):
        stores = {tag: CorpusStore(root) for tag in ("a", "b")}
        tokens = {tag: f"r{round_no}-{tag}" for tag in ("a", "b")}
        barrier = threading.Barrier(2)
        acquired = {tag: threading.Event() for tag in ("a", "b")}
        release = threading.Event()
        results: dict[str, object | None] = {}
        threads = [
            threading.Thread(
                target=_contend,
                args=(
                    tag,
                    stores[tag],
                    tokens[tag],
                    barrier,
                    acquired[tag],
                    release,
                    results,
                ),
            )
            for tag in ("a", "b")
        ]
        for t in threads:
            t.start()
        for evt in acquired.values():
            assert evt.wait(timeout=10)
        winners = [tag for tag in ("a", "b") if results[tag] is None]
        assert len(winners) == 1, f"第 {round_no} 轮获锁胜者数 {len(winners)}≠1"
        winner = winners[0]
        loser_tag = "b" if winner == "a" else "a"
        holder = results[loser_tag]
        assert holder is not None  # 败者拿到持锁行而非异常
        assert holder["run_token"] == tokens[winner]  # 指向胜者那轮
        assert holder["holder_pid"] > 0
        release.set()  # 胜者持锁已罩住败者尝试，现在放行释放
        for t in threads:
            t.join()


def test_remat_lock_stale_takeover_late_release_harmless(tmp_path: Path) -> None:
    """票 02 验收②：过期夺取后，迟到的旧持有者 release（token 不匹配）
    删 0 行——新持有者的锁不受影响；旧 token 再取锁拿到新持有行。"""
    root = tmp_path / "corpus"
    old = CorpusStore(root)
    new = CorpusStore(root)
    try:
        got = old.try_acquire_remat_lock(stale_after_seconds=60.0, run_token="old")
        assert got is None
        # 模拟持锁进程已死（started_at 超窗）→ 新一轮夺取
        stale = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
        old._checkpoint().execute("UPDATE srct_remat_lock SET started_at = ?", (stale,))
        old._checkpoint().commit()
        got = new.try_acquire_remat_lock(stale_after_seconds=3600.0, run_token="new")
        assert got is None
        old.release_remat_lock("old")  # 迟到的旧持有者 finally 到达
        row = (
            new._checkpoint()
            .execute("SELECT run_token FROM srct_remat_lock WHERE id = 1")
            .fetchone()
        )
        assert row["run_token"] == "new"  # 新锁原封不动
        holder = old.try_acquire_remat_lock(
            stale_after_seconds=3600.0, run_token="other"
        )
        assert holder is not None
        assert holder["run_token"] == "new"
        new.release_remat_lock("new")
        count = (
            new._checkpoint()
            .execute("SELECT COUNT(*) AS n FROM srct_remat_lock")
            .fetchone()
        )
        assert count["n"] == 0
    finally:
        old.close()
        new.close()


def test_remat_lock_legacy_row_without_token_still_occupies(tmp_path: Path) -> None:
    """老库锁行（run_token NULL，ALTER 补列前写入）仍按占用拒新轮。

    票 11 起 holder_pid 须真活（本测试进程）——死 pid 行会被提前接管。"""
    store = CorpusStore(tmp_path / "corpus")
    try:
        store._checkpoint().execute(
            "INSERT INTO srct_remat_lock (id, holder_pid, started_at) VALUES (1, ?, ?)",
            (os.getpid(), datetime.now(UTC).isoformat(timespec="seconds")),
        )
        store._checkpoint().commit()
        holder = store.try_acquire_remat_lock(
            stale_after_seconds=3600.0, run_token="fresh"
        )
        assert holder is not None
        assert holder["holder_pid"] == os.getpid()
    finally:
        store.close()


# ---- remat 锁 pid 活性夺取（srct-identity-repair 票 11） ----


def _seed_lock_row(
    store: CorpusStore,
    holder_pid: int,
    run_token: str,
    *,
    started_at: datetime | None = None,
) -> None:
    """植入持锁行（默认 young——时龄未到，夺取只可能来自 pid 活性路径）。"""
    store._checkpoint().execute(
        "INSERT INTO srct_remat_lock (id, holder_pid, started_at, run_token)"
        " VALUES (1, ?, ?, ?)",
        (
            holder_pid,
            (started_at or datetime.now(UTC)).isoformat(timespec="seconds"),
            run_token,
        ),
    )
    store._checkpoint().commit()


def _takeover_rows(store: CorpusStore) -> list[dict[str, object]]:
    rows = (
        store._checkpoint()
        .execute("SELECT * FROM srct_remat_lock_takeovers ORDER BY id")
        .fetchall()
    )
    return [dict(row) for row in rows]


def test_remat_lock_dead_pid_fast_takeover_audited(tmp_path: Path) -> None:
    """票 11 验收①：时龄未到但持锁 pid 已死（OOM SIGKILL 实录）→ 即时
    接管 + 审计行落账（谁/何时/旧值/原因），不再空等 6h。"""
    import psutil

    dead_pid = None
    for _ in range(3):  # wait 后极小概率被复用——重试到探活确死（corr F2）
        child = subprocess.Popen([sys.executable, "-c", ""])  # 立即退出
        child.wait()  # 回收后 pid 释放
        if not psutil.pid_exists(child.pid):
            dead_pid = child.pid
            break
    assert dead_pid is not None
    store = CorpusStore(tmp_path / "corpus")
    try:
        _seed_lock_row(store, dead_pid, "dead-token")
        got = store.try_acquire_remat_lock(stale_after_seconds=3600.0, run_token="new")
        assert got is None  # 死 pid 即时接管
        audits = _takeover_rows(store)
        assert len(audits) == 1
        assert audits[0]["reason"] == "dead_pid"
        assert audits[0]["old_holder_pid"] == dead_pid
        assert audits[0]["old_run_token"] == "dead-token"
        assert audits[0]["new_holder_pid"] == os.getpid()
        assert audits[0]["new_holder_run_token"] == "new"  # 谁=本轮可追（Spec 轴）
    finally:
        store.close()


def test_takeovers_table_legacy_shape_upgraded(tmp_path: Path) -> None:
    """首版 takeovers 表（无 new_holder_run_token 列，批内已建库形态）连接
    即补列——接管审计可写全（迁移钉死，v38 原地补列同教训）。"""
    root = tmp_path / "corpus"
    seed = CorpusStore(root)
    seed.ensure_tree()  # checkpoint.db 落盘（连接惰性建表）
    seed.close()
    import sqlite3

    conn = sqlite3.connect(root / "checkpoint.db")
    conn.execute(
        "DROP TABLE srct_remat_lock_takeovers"  # 建出首版无列形态
    )
    conn.execute(
        """
        CREATE TABLE srct_remat_lock_takeovers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            taken_at TEXT NOT NULL,
            new_holder_pid INTEGER NOT NULL,
            old_holder_pid INTEGER,
            old_started_at TEXT,
            old_run_token TEXT,
            reason TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()
    store = CorpusStore(root)  # 连接即 _ensure_takeovers_token_column
    try:
        cols = {
            row[1]
            for row in store._checkpoint().execute(
                "PRAGMA table_info(srct_remat_lock_takeovers)"
            )
        }
        assert "new_holder_run_token" in cols
    finally:
        store.close()


def test_remat_lock_live_pid_not_stolen_no_audit(tmp_path: Path) -> None:
    """票 11 验收②：时龄未到且持锁 pid 活（本测试进程=本仓进程）→ 不夺，
    返回持锁行；无接管即无审计行（不留痕也不误抢）。"""
    store = CorpusStore(tmp_path / "corpus")
    try:
        _seed_lock_row(store, os.getpid(), "live-token")
        holder = store.try_acquire_remat_lock(
            stale_after_seconds=3600.0, run_token="challenger"
        )
        assert holder is not None
        assert holder["run_token"] == "live-token"
        assert _takeover_rows(store) == []
        row = (
            store._checkpoint()
            .execute("SELECT run_token FROM srct_remat_lock WHERE id = 1")
            .fetchone()
        )
        assert row["run_token"] == "live-token"
    finally:
        store.close()


def test_remat_lock_pid_reuse_foreign_takeover_audited(tmp_path: Path) -> None:
    """票 11（correctness F1 定案）：pid 活但创建晚于锁行（复用证据：
    持锁者写行时必已在运行）→ 提前接管，审计 reason=foreign_pid。真
    实复用构造=锁行植 1h 前 + 现起新进程占 pid。"""
    import psutil

    child = subprocess.Popen(["/bin/sleep", "30"])  # 活过探活窗口
    store = CorpusStore(tmp_path / "corpus")
    try:
        assert psutil.pid_exists(child.pid)
        _seed_lock_row(
            store,
            child.pid,
            "reused-token",
            started_at=datetime.now(UTC) - timedelta(hours=1),
        )
        # 窗口放大到 30 天——时龄路径必不触发，只走复用证据路径
        got = store.try_acquire_remat_lock(
            stale_after_seconds=30 * 86400.0, run_token="new"
        )
        assert got is None
        audits = _takeover_rows(store)
        assert len(audits) == 1
        assert audits[0]["reason"] == "foreign_pid"
        assert audits[0]["old_holder_pid"] == child.pid
    finally:
        child.kill()
        child.wait()
        store.close()


def test_ingest_raw_concurrent_same_key_ledger_matches_disk(tmp_path: Path) -> None:
    """票 03 验收：双进程并发写同 key 任意交叉——终态盘上 gunzip-sha ==
    台账 sha256（发布段按数据集目录 flock 同序互斥）。定位=soak/跨进程
    机制冒烟：旧实现竞态窗口小、本测试对旧代码也常绿——回归判据以
    test_ingest_raw_publish_crossing_prevented 的确定性判例为准
    （correctness F2）。"""
    import hashlib

    root = tmp_path / "corpus"
    procs = [
        subprocess.Popen(  # noqa: S603 固定内联脚本+测试解释器
            [sys.executable, "-c", _WORKER_RAW, str(root), tag],
        )
        for tag in ("a", "b")
    ]
    for p in procs:
        assert p.wait() == 0
    store = CorpusStore(root)
    try:
        body = store.read_raw("p", "d", "same-key")
        assert hashlib.sha256(body).hexdigest() == store.raw_sha("p", "d", "same-key")
        assert store.verify_raw("p", "d", "same-key")
        # 唯一 .part 后缀：发布完成零中间态残留
        assert list((root / "raw" / "p" / "d").glob("*.part")) == []
    finally:
        store.close()


def test_ingest_raw_failed_publish_cleans_own_tmp(tmp_path: Path) -> None:
    """票 03：发布失败（replace 段异常）自清本轮唯一 .part，不留可积累
    的中间态文件；上轮正式区与台账不受影响。"""
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ingest_raw("p", "d", "k1", b"good")
        real_replace = Path.replace

        def boom_replace(self: Path, target: str) -> None:
            raise OSError("disk full")

        Path.replace = boom_replace  # type: ignore[method-assign]
        try:
            with pytest.raises(OSError, match="disk full"):
                store.ingest_raw("p", "d", "k2", b"bad")
        finally:
            Path.replace = real_replace  # type: ignore[method-assign]
        raw_dir = tmp_path / "corpus" / "raw" / "p" / "d"
        assert list(raw_dir.glob("*.part")) == []
        assert store.verify_raw("p", "d", "k1")  # 上轮正式区不受失败影响
        assert store.raw_sha("p", "d", "k2") is None  # 台账零记账
    finally:
        store.close()


def test_ingest_raw_publish_crossing_prevented(tmp_path: Path) -> None:
    """票 03 判例复现（确定性编排）：A 落盘→（挂起）→B 落盘+B 记账→
    A 记账——旧实现终态=盘上 B 体、台账 A sha；数据集目录 flock 把
    发布段同序互斥后该交叉不可达，B 等 A 整轮收口再发布。"""
    import hashlib

    root = tmp_path / "corpus"
    real_checkpoint = CorpusStore._checkpoint
    a_past_replace = threading.Event()
    a_may_finish = threading.Event()
    fired = {"a": False}

    def hooked_checkpoint(self: CorpusStore) -> object:
        # 门控按实例不按线程 ident（ident 在 start 后赋值存在抢占窗口，
        # correctness F1）：补丁窗口内只有 store_a/store_b 会调，拦
        # store_a 首次到台账步（= replace 已完成、记账未开始）
        if self is store_a and not fired["a"]:
            fired["a"] = True
            a_past_replace.set()
            assert a_may_finish.wait(timeout=10)
        return real_checkpoint(self)

    CorpusStore._checkpoint = hooked_checkpoint  # type: ignore[method-assign]
    store_a = CorpusStore(root)
    try:

        def run_a() -> None:
            store_a.ingest_raw("p", "d", "k", b"AAA")

        thread_a = threading.Thread(target=run_a)
        thread_a.start()
        assert a_past_replace.wait(timeout=10)  # A 恰在 replace 与记账之间

        store_b = CorpusStore(root)

        def run_b() -> None:
            store_b.ingest_raw("p", "d", "k", b"BBB")

        thread_b = threading.Thread(target=run_b)
        thread_b.start()
        # 给 B 到达 flock 的机会（fix 下阻塞；旧实现下整轮完成）
        time.sleep(0.2)
        b_started_at = datetime.now(UTC).isoformat(timespec="seconds")
        a_may_finish.set()  # 放 A 收口（记账+释放锁）
        thread_a.join(timeout=10)
        thread_b.join(timeout=10)
        assert not thread_a.is_alive()
        assert not thread_b.is_alive()
    finally:
        CorpusStore._checkpoint = real_checkpoint  # type: ignore[method-assign]

    assert fired["a"]  # 钩子必达（否则编排失效变假绿）
    check = CorpusStore(root)  # 主线程新连接做终态断言（线程亲和）
    try:
        body = check.read_raw("p", "d", "k")
        assert hashlib.sha256(body).hexdigest() == check.raw_sha("p", "d", "k")
        assert check.verify_raw("p", "d", "k")
        # 台账时间跟最新体（B）：B 的 stamp 晚于放行时刻（取证不回档）
        row = (
            check._checkpoint()
            .execute(
                "SELECT fetched_at FROM raw_artifacts"
                " WHERE provider='p' AND dataset='d' AND key='k'"
            )
            .fetchone()
        )
        assert str(row["fetched_at"]) >= b_started_at
        # fix 语义：B 在 A 之后整轮发布——终态是 B 的体（后写胜出），
        # 台账跟 B；盘/账不一致的旧交叉形态在此断言下必炸
    finally:
        check.close()


def test_shift_match_point_read(tmp_path) -> None:
    """留案票 01④：单场点读——新 sid 拍决策不再全表重读（随班线性涨）。"""
    store = CorpusStore(tmp_path / "corpus")
    try:
        assert store.shift_match("91001") is None
        store.upsert_shift_match(
            {
                "sid": "91001",
                "league": "英超",
                "home": "主",
                "away": "客",
                "kickoff_utc": "2026-11-06T19:00:00+00:00",
                "in_scope": True,
                "beats": 1,
                "last_beat_at": "2026-11-05T10:00:00+00:00",
            }
        )
        row = store.shift_match("91001")
        assert row is not None
        assert row["league"] == "英超"
        assert row["in_scope"] == 1
        assert store.shift_match("91999") is None
        assert store.shift_matches()["91001"]["league"] == "英超"  # 全表口径不破
    finally:
        store.close()


def _seed_shift_match(root: Path) -> dict[str, dict[str, object]]:
    """经常规写口给当期班种一场（顺带建库建表），返回全表作期望值。"""
    seed = CorpusStore(root)
    try:
        seed.upsert_shift_match(
            {
                "sid": "91001",
                "league": "英超",
                "home": "主",
                "away": "客",
                "kickoff_utc": "2026-11-06T19:00:00+00:00",
                "in_scope": True,
                "beats": 1,
                "last_beat_at": "2026-11-05T10:00:00+00:00",
            }
        )
        return seed.shift_matches()
    finally:
        seed.close()


def test_shift_matches_if_present_returns_none_and_builds_nothing(
    tmp_path: Path, checkpoint_tables, old_checkpoint
) -> None:
    """只读点查（只读报表取当期班用）：库文件缺席、或库在而 ``srct_shift_matches``
    缺席，都返回 None，且不建目录、不建库、不建表——常规 ``_checkpoint()`` 会
    mkdir 并幂等建表，只读路径不得在语料树里留下这些写入痕迹。"""
    root = tmp_path / "corpus"
    checkpoint = root / "checkpoint.db"
    reader = CorpusStore(root)
    assert reader.shift_matches_if_present() is None
    assert not root.exists()

    root.mkdir()  # 语料树在、库文件不在
    assert reader.shift_matches_if_present() is None
    assert not checkpoint.exists()

    old_checkpoint(checkpoint, "some_old_ledger")  # 旧库：文件在、只带别的表
    assert reader.shift_matches_if_present() is None
    assert checkpoint_tables(checkpoint) == ["some_old_ledger"]


def test_shift_matches_if_present_does_not_revive_a_checkpoint_deleted_before_the_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审查复现的竞态：库文件在「预检之后、连接之前」被删。修前先 ``is_file()``
    再 ``sqlite3.connect(path)``——缺省带 create，把刚被删的库建成空库留在语料
    树里。修后只开不建（``mode=rw``）：打不开即未知，不留空库。"""
    root = tmp_path / "corpus"
    checkpoint = root / "checkpoint.db"
    _seed_shift_match(root)
    real_connect = sqlite3.connect

    def connect_after_unlink(*args, **kwargs):
        checkpoint.unlink()  # 预检之后、连接之前
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(corpus_store.sqlite3, "connect", connect_after_unlink)

    assert CorpusStore(root).shift_matches_if_present() is None
    assert not checkpoint.exists()


def test_shift_matches_if_present_returns_none_when_the_file_cannot_be_opened(
    tmp_path: Path,
) -> None:
    """库在却打不开（这里让 checkpoint 路径上是个目录）：当未知返回 None，不抛错、
    不在别处建库——只读报表「读不到即未知」的降级对「打不开」同样成立。"""
    root = tmp_path / "corpus"
    root.mkdir()
    checkpoint = root / "checkpoint.db"
    checkpoint.mkdir()

    assert CorpusStore(root).shift_matches_if_present() is None
    assert [p.name for p in root.iterdir()] == ["checkpoint.db"]
    assert checkpoint.is_dir()


def test_shift_matches_if_present_reads_a_write_protected_checkpoint(
    tmp_path: Path,
) -> None:
    """库文件不可写（0444）不算未知：只读点查不要求写权限——SQLite 对读写打开
    失败的库退回只读打开，照样读得出全表。只有打不开（库文件不在、路径上不是
    库文件）才返回 None。"""
    root = tmp_path / "corpus"
    expected = _seed_shift_match(root)
    checkpoint = root / "checkpoint.db"
    checkpoint.chmod(0o444)
    try:
        assert CorpusStore(root).shift_matches_if_present() == expected
    finally:
        checkpoint.chmod(0o644)  # 交还 tmp_path 清理


@pytest.mark.parametrize(
    "root_name",
    ["corpus", pytest.param("od d?ir#x%", id="带空格与 URI 保留字符")],
)
def test_shift_matches_if_present_reads_the_full_table_without_ddl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root_name: str
) -> None:
    """库表都在：读出的全表与常规读口逐字段一致，且全程不执行建表。语料根带
    空格或 URI 保留字符（``?`` ``#`` ``%``）时同样成立——库路径须编码进 URI，
    裸拼会把这些字符当成查询串/片段，``mode=rw`` 被吃掉、缺省的建库旗就回来
    了。"""
    root = tmp_path / root_name
    expected = _seed_shift_match(root)
    monkeypatch.setattr(
        corpus_store,
        "_create_checkpoint_tables",
        lambda _conn: pytest.fail("只读点查不得建表"),
    )

    assert CorpusStore(root).shift_matches_if_present() == expected
    # 只读点查没在别处留下任何文件（裸拼 URI 时 mode 被吃掉，缺省的建库旗会在
    # 错的路径上建出一个空库）
    assert sorted(p.name for p in tmp_path.iterdir()) == [root_name]
