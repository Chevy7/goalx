"""hhad-impl I-03：JC hhad gold 接线面（五特征+距停售时长+singleList 旗）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow.parquet as pq
import pytest

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.jc_hhad_features import build_jc_hhad_face_full
from goalx_backend.data.jc_hhad_gold import (
    GOLD_JC_HHAD_VERSION,
    JC_HHAD_GOLD_SCHEMA,
    build_jc_hhad_gold,
    load_single_flags,
)

# fixtures 复刻自 test_jc_hhad_features（同款语义：桥库+duck 桥面；
# 跨文件导入在该 pytest 配置下不可用）
BEIJING = ZoneInfo("Asia/Shanghai")
KICKOFF_MS = int(datetime(2023, 9, 1, 18, 0, tzinfo=BEIJING).timestamp() * 1000)


def _bridge_db(tmp_path: Path) -> Path:
    import sqlite3

    db = tmp_path / "bridge.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        DROP TABLE IF EXISTS jc_srct_catalog;
        CREATE TABLE jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT, tier TEXT, status TEXT,
            score_check TEXT, strict INTEGER, meta TEXT, method TEXT)
        """
    )
    rows = [
        ("m1", "s1", "tier1", "linked", "ok", 1, "{}", "name_day"),
        ("m2", "s2", "tier2", "linked", None, 1, "{}", "name_day"),
        ("m3", "s1", "tier4", "linked", "ok", 1, "{}", "replay"),  # 重复 sid 双挂
    ]
    conn.executemany("INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return db


def _duck_fixture(tmp_path: Path):
    import duckdb

    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR, home VARCHAR,
            away VARCHAR, kickoff TIMESTAMP)
        """
    )
    ko = datetime(2023, 9, 1, 18, 0)  # 北京墙钟 naive
    for sid in ("s1", "s2", "s9"):
        con.execute(
            "INSERT INTO fixture_universe VALUES (?, '英超', '2023-24', 'a', 'b', ?)",
            [sid, ko],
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
    ticks = [
        ("m1", KICKOFF_MS - 120 * 60_000, 0, 4.10, 3.40, 1.70),
        ("m1", KICKOFF_MS - 30 * 60_000, 1, 4.05, 3.40, 1.70),
        ("m2", KICKOFF_MS - 60 * 60_000, 0, 2.50, 3.10, 2.80),
        ("m3", KICKOFF_MS - 10 * 60_000, 0, 3.20, 3.30, 2.20),  # s1 决胜胜出
    ]
    for mid, t_ms, order, oh, od, oa in ticks:
        con.execute(
            """
            INSERT INTO jc_sp_change_event
            VALUES (?, 'hhad', NULL, -1.0, ?, NULL, ?, ?, ?, ?, NULL, NULL, '英超')
            """,
            [mid, datetime.fromtimestamp(t_ms / 1000, tz=UTC), order, oh, od, oa],
        )
    return con


def _bronze_row(mid: str, fetched: str, single: str | None) -> dict[str, object]:
    """一行 bronze 信封：single=None → 无 singleList；否则 HHAD 池旗=single。"""
    payload: dict[str, object] = {
        "oddsHistory": {"leagueAbbName": "英超", "homeTeamAllName": "a"}
    }
    if single is not None:
        payload["oddsHistory"]["singleList"] = [  # type: ignore[union-attr]
            {"poolCode": "CRS", "single": "1"},
            {"poolCode": "HHAD", "single": single},
        ]
    return {"sid": mid, "fetched_at": fetched, "payload": payload}


def _store_with_bronze(tmp_path: Path) -> CorpusStore:
    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(
        "jc",
        "sp_history",
        [
            _bronze_row("m1", "2023-08-31T10:00:00+08:00", "1"),
            _bronze_row("m2", "2023-08-31T10:00:00+08:00", "0"),
            _bronze_row("m3", "2023-08-31T10:00:00+08:00", None),
            # m1 后行胜出：旗翻 '0'（latest 语义）
            _bronze_row("m1", "2023-08-31T12:00:00+08:00", "0"),
            _bronze_row("m9", "2023-08-31T10:00:00+08:00", "1"),  # 桥外场
        ],
    )
    return store


def test_load_single_flags(tmp_path: Path):
    """latest-per-matchId 后行胜出；无 singleList/HHAD='0'/非 HHAD 池 → False。"""
    flags = load_single_flags(_store_with_bronze(tmp_path))
    assert flags == {"m1": False, "m2": False, "m3": False, "m9": True}


def test_build_jc_hhad_gold_rows_and_meta(tmp_path: Path):
    """行集=五特征+时长+旗；digest/mid 挂旗正确；双跑字节级一致。"""
    store = _store_with_bronze(tmp_path)
    con = _duck_fixture(tmp_path)
    try:
        report = build_jc_hhad_gold(store, con, _bridge_db(tmp_path))
    finally:
        con.close()
    assert report["gold_version"] == GOLD_JC_HHAD_VERSION
    assert report["rows"] == 2  # s1/s2（duck fixture 面）
    root = store.gold_path("goalx", "jc_hhad_close")
    table = pq.read_table(root / "all" / "data.parquet")
    assert table.schema.equals(JC_HHAD_GOLD_SCHEMA)
    rows = table.to_pylist()
    by_sid = {r["sid"]: r for r in rows}
    assert set(by_sid) == {"s1", "s2"}
    # s1 决胜 mid=m3（as_of 较晚）→ 无 singleList → False；s2 → m2 '0' → False
    assert by_sid["s1"]["jc_single"] is False
    assert by_sid["s2"]["jc_single"] is False
    # 距停售时长：s1 末笔 −10min → 1/6h；s2 末笔 −60min → 1h
    assert by_sid["s1"]["hours_to_stop"] == round(10 / 60, 3)
    assert by_sid["s2"]["hours_to_stop"] == 1.0
    # kickoff_ms=北京墙钟 ms（票 23 同式）
    ko = int(datetime(2023, 9, 1, 18, 0, tzinfo=BEIJING).timestamp() * 1000)
    assert by_sid["s1"]["kickoff_ms"] == ko
    assert by_sid["s1"]["as_of_ms"] == KICKOFF_MS - 10 * 60_000
    # 五特征随行（s2 末笔三价 2.50/3.10/2.80 简单归一）
    assert by_sid["s2"]["jc_hhad_line"] == -1.0
    assert (
        abs(by_sid["s2"]["jc_hhad_qh"] - (1 / 2.5) / (1 / 2.5 + 1 / 3.1 + 1 / 2.8))
        < 1e-12
    )
    meta = json.loads((root / "_meta.json").read_text())
    assert meta["rows"] == 2
    assert meta["face_digest"] == report["face_digest"]
    # 确定性：双跑 parquet 字节一致（同输入）
    first = (root / "all" / "data.parquet").read_bytes()
    con = _duck_fixture(tmp_path)
    try:
        build_jc_hhad_gold(store, con, _bridge_db(tmp_path))
    finally:
        con.close()
    assert (root / "all" / "data.parquet").read_bytes() == first


def test_mid_of_sid_matches_face_resolution(tmp_path: Path):
    """决胜 mid 维度与 face 同规则（重复 sid 取 as_of 较晚者）——旗不脱钩。"""
    con = _duck_fixture(tmp_path)
    try:
        face, mid_of_sid, audit = build_jc_hhad_face_full(con, _bridge_db(tmp_path))
    finally:
        con.close()
    assert mid_of_sid["s1"] == "m3"
    assert audit["dup_sid_resolved"] == 1
    assert face["s1"].as_of_ms == KICKOFF_MS - 10 * 60_000


def test_swapped_orientation_normalizes_to_sid_direction(tmp_path: Path):
    """续修批 2：真换向链入面时 H/A 与让球符号同翻归一到规范 sid 方向，
    平保持平、PIT 时戳不变；方向无法判定的链不入面。"""
    import sqlite3

    db = tmp_path / "bridge-swapped.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        DROP TABLE IF EXISTS jc_srct_catalog;
        CREATE TABLE jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT, tier TEXT, status TEXT,
            score_check TEXT, strict INTEGER, meta TEXT, method TEXT)
        """
    )
    rows = [
        (
            "m2",
            "s2",
            "tier2",
            "linked",
            "ok",
            1,
            '{"orientation_swap": true}',
            "name_day",
        ),
        (
            "m4",
            "s9",
            "manual",
            "linked",
            "ok",
            1,
            '{"orientation_unknown": true}',
            "manual_adjudicated",
        ),
    ]
    conn.executemany("INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    con = _duck_fixture(tmp_path)
    try:
        face, _, audit = build_jc_hhad_face_full(con, db)
    finally:
        con.close()
    assert set(face) == {"s2"}  # s9（方向未知）不入面
    assert (audit["orientation_flips"], audit["bridge_orientation_unknown"]) == (1, 1)
    # 对照：同一场未打换向旗的桥（m2 原售向 2.50/3.10/2.80，让球 -1）
    con = _duck_fixture(tmp_path)
    try:
        plain = build_jc_hhad_face_full(con, _bridge_db(tmp_path))[0]["s2"]
    finally:
        con.close()
    flipped = face["s2"]
    qh = (1 / 2.5) / (1 / 2.5 + 1 / 3.1 + 1 / 2.8)
    qa = (1 / 2.8) / (1 / 2.5 + 1 / 3.1 + 1 / 2.8)
    assert flipped.line == -plain.line  # 让球符号翻正
    assert flipped.qh == pytest.approx(plain.qa)  # H/A 同翻
    assert flipped.qa == pytest.approx(plain.qh)
    assert flipped.qd == plain.qd  # 平保持平
    assert flipped.cover == pytest.approx(qa / (qh + qa))
    assert flipped.as_of_ms == plain.as_of_ms  # PIT 时戳不变
    assert flipped.feature_dict()["jc_hhad_line"] == 1.0


def test_empty_face_refuses_overwrite(tmp_path: Path):
    """correctness F2 回归：空桥面（0 链接）重建不得清既有好 gold 面。"""
    store = _store_with_bronze(tmp_path)
    con = _duck_fixture(tmp_path)
    try:
        build_jc_hhad_gold(store, con, _bridge_db(tmp_path))
    finally:
        con.close()
    root = store.gold_path("goalx", "jc_hhad_close")
    good_bytes = (root / "all" / "data.parquet").read_bytes()
    # 空桥库：建表零行（load_bridge_links 空）
    empty_db = tmp_path / "empty-bridge.db"
    import sqlite3

    conn = sqlite3.connect(empty_db)
    conn.executescript(
        "CREATE TABLE jc_srct_catalog (jc_match_id TEXT PRIMARY KEY, sid TEXT,"
        " tier TEXT, status TEXT, score_check TEXT, strict INTEGER, meta TEXT,"
        " method TEXT)"
    )
    conn.commit()
    conn.close()
    con = _duck_fixture(tmp_path)
    try:
        with pytest.raises(ValueError, match="空面"):
            build_jc_hhad_gold(store, con, empty_db)
    finally:
        con.close()
    assert (root / "all" / "data.parquet").read_bytes() == good_bytes


def test_day_catalog_only_sid_enters_gold(tmp_path: Path) -> None:
    """v3：开球回退轻量赛程——只在 day_catalog 的场（杯赛决赛中立场）进 gold，
    kickoff_ms / 距停售时长按回退开球算；盘后笔照旧被资格线挡掉（PIT 对回退场
    同样生效）。"""
    import sqlite3
    from datetime import timedelta

    import duckdb

    bridge = tmp_path / "bridge-final.db"
    conn = sqlite3.connect(bridge)
    conn.executescript(
        """
        DROP TABLE IF EXISTS jc_srct_catalog;
        CREATE TABLE jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT, tier TEXT, status TEXT,
            score_check TEXT, strict INTEGER, meta TEXT, method TEXT)
        """
    )
    conn.executemany(
        "INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)",
        [
            ("m1", "1496259", "tier1", "linked", "ok", 1, "{}", "name_day"),
            ("m2", "9000001", "tier1", "linked", "ok", 1, "{}", "name_day"),
        ],
    )
    conn.commit()
    conn.close()

    final_kickoff = datetime(2018, 2, 26, 0, 30, tzinfo=BEIJING)
    con = duckdb.connect()
    try:
        con.execute(
            "CREATE TABLE fixture_universe (sid VARCHAR, league VARCHAR,"
            " season VARCHAR, home VARCHAR, away VARCHAR, kickoff TIMESTAMP)"
        )
        con.execute(
            "CREATE TABLE day_catalog (sid VARCHAR, league VARCHAR, kickoff TIMESTAMP)"
        )
        con.execute(
            "INSERT INTO day_catalog VALUES"
            " ('1496259', '英联杯', TIMESTAMP '2018-02-26 00:30:00'),"
            " ('9000001', '英联杯', TIMESTAMP '2018-02-26 00:30:00')"
        )
        con.execute(
            """
            CREATE TABLE jc_sp_change_event (
                match_id VARCHAR, playtype VARCHAR, outcome VARCHAR, goal_line DOUBLE,
                published_at TIMESTAMP WITH TIME ZONE,
                observed_at TIMESTAMP WITH TIME ZONE,
                source_order INTEGER, odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
                sp DOUBLE, kickoff TIMESTAMP WITH TIME ZONE, league VARCHAR)
            """
        )
        for mid, stamp in (
            ("m1", final_kickoff - timedelta(minutes=10)),  # 决赛盘前末笔
            ("m2", final_kickoff + timedelta(minutes=30)),  # 盘后笔：资格线挡掉
        ):
            con.execute(
                "INSERT INTO jc_sp_change_event VALUES"
                " (?, 'hhad', NULL, -1.0, ?, NULL, 0, 4.05, 3.40, 1.70,"
                " NULL, NULL, '英联杯')",
                [mid, stamp],
            )
        store = CorpusStore(tmp_path / "corpus")
        store.append_bronze(
            "jc", "sp_history", [_bronze_row("m1", "2023-08-31T10:00:00+08:00", "1")]
        )
        report = build_jc_hhad_gold(store, con, bridge)
    finally:
        con.close()
    assert report["gold_version"] == "jc_hhad_gold_v3"
    assert (report["audit"]["kickoff_absent"], report["audit"]["no_valid_tick"]) == (
        0,
        1,
    )
    table = pq.read_table(
        store.gold_path("goalx", "jc_hhad_close") / "all" / "data.parquet"
    )
    rows = table.to_pylist()
    assert [r["sid"] for r in rows] == ["1496259"]
    kickoff_ms = int(final_kickoff.timestamp() * 1000)
    assert (rows[0]["kickoff_ms"], rows[0]["as_of_ms"]) == (
        kickoff_ms,
        kickoff_ms - 10 * 60_000,
    )
    assert rows[0]["hours_to_stop"] == round(10 / 60, 3)
    assert rows[0]["jc_single"] is True  # mid_of_sid 取回退场的官方 ID 挂旗
