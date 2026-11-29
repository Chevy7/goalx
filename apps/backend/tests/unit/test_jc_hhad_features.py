"""票 36（E-67）JC hhad 收盘三特征：派生金值/末笔决胜/PIT/桥准入/确定性。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from goalx_backend.data.jc_hhad_features import (
    BRIDGE_TIERS,
    DROP_NOT_LATEST,
    DROP_WEAK_CLAIM,
    DUP_SID_DROPPED_LIMIT,
    JC_HHAD_FEATURE_KEYS,
    JcHhadClose,
    JcTick,
    _resolve_duplicate_sid,
    build_jc_hhad_face,
    build_jc_hhad_face_full,
    face_digest,
    hhad_close_from_events,
    load_bridge_links,
    load_kickoffs,
)

BEIJING = ZoneInfo("Asia/Shanghai")
KICKOFF_MS = int(datetime(2023, 9, 1, 18, 0, tzinfo=BEIJING).timestamp() * 1000)


def _tick(
    t_off_min: float,
    order: int,
    line: float | None = -1.0,
    odds: tuple[float, float, float] = (4.05, 3.40, 1.70),
) -> JcTick:
    t_ms = KICKOFF_MS + int(t_off_min * 60_000)
    return JcTick(t_ms, order, odds[0], odds[1], odds[2], line)


# ---- 派生金值（票 33 同式：简单归一 + q_h/(q_h+q_a)） ----


def test_derivation_golden():
    """末笔三价 (4.05, 3.40, 1.70) → 三向归一/覆盖概率金值钉死。"""
    built = hhad_close_from_events([_tick(-90, 0)], KICKOFF_MS)
    assert built is not None
    close, n_valid = built
    assert n_valid == 1
    assert close.qh == pytest.approx(0.21864951768488747)
    assert close.qd == pytest.approx(0.2604501607717042)
    assert close.qa == pytest.approx(0.5209003215434084)
    assert close.cover == pytest.approx(0.2956521739130435)  # q_h/(q_h+q_a)
    assert close.line == -1.0
    assert close.as_of_ms == KICKOFF_MS - 90 * 60_000
    assert close.feature_dict().keys() == set(JC_HHAD_FEATURE_KEYS)


def test_cover_identity_matches_ticket33_formula():
    """覆盖概率恒等：cover ≡ qh/(qh+qa)（构造恒等，随机面验证）。"""
    import random

    rng = random.Random(20261115)
    for _ in range(50):
        odds = tuple(1.05 + rng.random() * 8 for _ in range(3))
        built = hhad_close_from_events([_tick(-60, 0, odds=odds)], KICKOFF_MS)
        assert built is not None
        close = built[0]
        assert close.cover == pytest.approx(close.qh / (close.qh + close.qa))


# ---- 末笔决胜与资格过滤（票 33 _hhad_face 同滤） ----


def test_last_tick_selection_and_filters():
    """末笔=(published_at, source_order) 序末位；非整数线/坏价/盘后行剔除。"""
    ticks = [
        _tick(-120, 0),  # 首笔
        _tick(-30, 0, line=-1.5),  # 非整数线 → 剔
        _tick(-30, 1),  # 同刻后行胜出（source_order 决胜）
        _tick(-10, 0, odds=(0.5, 3.0, 1.5)),  # odds_h≤1 → 剔
        _tick(+30, 0, line=-2.0),  # 盘后 → 剔（PIT）
        _tick(-45, 0),  # 中途合法
    ]
    built = hhad_close_from_events(ticks, KICKOFF_MS)
    assert built is not None
    close, n_valid = built
    assert n_valid == 3  # −120 / −45 / −30(order=1)
    assert close.as_of_ms == KICKOFF_MS - 30 * 60_000  # 末笔=−30min order=1


def test_no_valid_tick_returns_none():
    """零资格行 None：全盘后/全坏价/空袋三态。"""
    assert hhad_close_from_events([], KICKOFF_MS) is None
    assert hhad_close_from_events([_tick(+30, 0)], KICKOFF_MS) is None  # 全盘后
    assert (
        hhad_close_from_events([_tick(-30, 0, odds=(0.9, 3.0, 1.5))], KICKOFF_MS)
        is None
    )


def test_pit_all_output_asof_le_kickoff():
    """PIT 钉死：任意 tick 组合下产出 as_of 严格不晚于 kickoff（含恰开球）。"""
    ticks = [_tick(-120, 0), _tick(-1, 1), _tick(0, 2)]  # 恰开球行合法（≤）
    built = hhad_close_from_events(ticks, KICKOFF_MS)
    assert built is not None
    assert built[0].as_of_ms <= KICKOFF_MS
    assert built[0].as_of_ms == KICKOFF_MS  # 恰开球=末笔放行（源侧收盘惯例）


def test_nan_odds_rejected():
    """NaN 三价拒绝（否定式放行陷阱——parquet float64 可载 NaN）。"""
    nan = float("nan")
    assert (
        hhad_close_from_events([_tick(-30, 0, odds=(nan, 3.0, 1.5))], KICKOFF_MS)
        is None
    )


# ---- 桥准入（票 33 主判面同滤） ----


def _bridge_db(tmp_path: Path) -> Path:
    """目录 v3 fixture 库（幂等：双跑 build 共用同库）。"""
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
        ("m4", "s4", "tier1", "linked", "mismatch", 1, "{}", "name_day"),  # 剔
        ("m5", "s5", "tier2", "linked", "ok", 1, '{"is_cancel": 1}', "name_day"),  # 剔
        ("m6", "s6", "tier3", "linked", "ok", 1, "{}", "single_side"),  # tier3 不入
        (
            "m7",
            None,
            "tier1",
            "linked",
            "ok",
            1,
            "{}",
            "name_day",
        ),  # 未链（不入查询面）
        ("m8", "s8", "tier1", "linked", "unsettled", 1, "{}", "name_day"),  # 终态闸剔
        ("m9", "s9", "tier4", "linked", "ok", 0, "{}", "replay"),  # strict 闸剔
        # 批 5 修：manual 盖过 mismatch/岁组/strict（裁定的就是分歧本身）
        ("m10", "s10", "manual", "linked", "mismatch", 0, "{}", "manual_adjudicated"),
    ]
    conn.executemany(
        "INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)",
        [r for r in rows if r[0] != "m7"],  # m7 留缺=miss 面
    )
    conn.commit()
    conn.close()
    return db


def test_bridge_admission_filters(tmp_path: Path):
    """准入=linked+非 mismatch/unsettled/cancel+tier1/2/4+strict+manual 恒可。"""
    links, audit = load_bridge_links(_bridge_db(tmp_path))
    assert links == {"m1": "s1", "m2": "s2", "m3": "s1", "m10": "s10"}
    assert audit["bridge_linked"] == 9
    assert audit["bridge_mismatch"] == 1
    assert audit["bridge_unsettled"] == 1  # correctness F1：赛中截面不入 gold
    assert audit["bridge_cancel"] == 1
    assert audit["bridge_tier3_excluded"] == 1
    assert audit["bridge_strict_excluded"] == 1  # 批 5：tier4 无结算佐证不入
    assert audit["bridge_included"] == 4  # 批 5：manual_adjudicated 恒可
    assert set(BRIDGE_TIERS) == {"tier1", "tier2", "tier4"}


# ---- 全量面：duck fixture + 确定性 + 重复 sid 决胜 ----


def _duck_fixture(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    """内存 duck 桥 fixture：fixture_universe + jc_sp_change_event 两表。"""
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR, home VARCHAR,
            away VARCHAR, kickoff TIMESTAMP)
        """
    )
    ko = datetime(2023, 9, 1, 18, 0)  # 北京墙钟 naive（universe 惯例）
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
        # m1 → s1：两笔合法，末笔 −30min
        ("m1", KICKOFF_MS - 120 * 60_000, 0, 4.10, 3.40, 1.70),
        ("m1", KICKOFF_MS - 30 * 60_000, 1, 4.05, 3.40, 1.70),
        # m2 → s2：一笔合法
        ("m2", KICKOFF_MS - 60 * 60_000, 0, 2.50, 3.10, 2.80),
        # m3 → s1（重复 sid 双挂）：as_of 较晚 → 决胜胜出
        ("m3", KICKOFF_MS - 10 * 60_000, 0, 3.20, 3.30, 2.20),
        # m4：桥侧 mismatch 剔（事件在但不消费——准入门路径）
        ("m4", KICKOFF_MS - 60 * 60_000, 0, 1.90, 3.30, 4.00),
    ]
    for mid, t_ms, order, oh, od, oa in ticks:
        con.execute(
            """
            INSERT INTO jc_sp_change_event
            VALUES (?, 'hhad', NULL, -1.0, ?, NULL, ?, ?, ?, ?, NULL, NULL, '英超')
            """,
            [mid, datetime.fromtimestamp(t_ms / 1000, tz=UTC), order, oh, od, oa],
        )
    con.execute(
        """
        INSERT INTO jc_sp_change_event
        VALUES (?, 'had', NULL, NULL, ?, NULL, 0, 1.90, 3.30, 4.00, NULL, NULL, '英超')
        """,
        ["m9", datetime.fromtimestamp((KICKOFF_MS - 3_600_000) / 1000, tz=UTC)],
    )
    return con


def test_build_face_and_determinism(tmp_path: Path):
    """全量面构造+双跑 digest 一致（确定性重放门）；重复 sid 取 as_of 较晚者。"""
    con = _duck_fixture(tmp_path)
    try:
        face, audit = build_jc_hhad_face(con, _bridge_db(tmp_path))
        assert set(face) == {"s1", "s2"}
        # s1 双挂（m1 vs m3）→ m3 as_of（−10min）胜出
        assert face["s1"].as_of_ms == KICKOFF_MS - 10 * 60_000
        assert audit["dup_sid_resolved"] == 1
        assert audit["face_size"] == 2
        # PIT：全部产出 as_of ≤ kickoff
        assert all(c.as_of_ms <= KICKOFF_MS for c in face.values())
        # 确定性：双跑逐位一致
        face2, audit2 = build_jc_hhad_face(con, _bridge_db(tmp_path))
        assert face_digest(face) == face_digest(face2)
        assert audit == audit2
    finally:
        con.close()


def test_face_digest_discriminates_content(tmp_path: Path):
    """摘要内容寻址：单值差 ⇒ digest 差。"""
    con = _duck_fixture(tmp_path)
    try:
        face, _ = build_jc_hhad_face(con, _bridge_db(tmp_path))
    finally:
        con.close()
    tweaked = dict(face)
    sid = next(iter(tweaked))
    c = tweaked[sid]
    tweaked[sid] = type(c)(**{**c.__dict__, "cover": c.cover + 0.01})
    assert face_digest(face) != face_digest(tweaked)


# ---- 开球回退轻量赛程（v3）与重复 sid 弱认领先剔 ----


def test_load_kickoffs_falls_back_to_day_catalog() -> None:
    """fixture_universe 优先；取不到开球的 sid（不在深度赛程、或深度行开球
    为空）回退轻量赛程 day_catalog——同一北京墙钟口径。不传 fallback_sids
    时只读 fixture_universe（旧行为）。"""
    con = duckdb.connect()
    con.execute("CREATE TABLE fixture_universe (sid VARCHAR, kickoff TIMESTAMP)")
    con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('s1', '2023-09-01 18:00:00'), ('s9', NULL)"
    )
    con.execute("CREATE TABLE day_catalog (sid VARCHAR, kickoff TIMESTAMP)")
    con.execute(
        "INSERT INTO day_catalog VALUES"
        " ('s1', '2030-01-01 00:00:00'), ('s9', '2023-09-01 18:00:00'),"
        " ('1496259', '2018-02-26 00:30:00')"
    )

    assert set(load_kickoffs(con)) == {"s1"}  # 不给回退名单：旧行为
    got = load_kickoffs(con, fallback_sids=["s1", "s9", "1496259", "zzz"])
    assert got["s1"] == KICKOFF_MS  # fixture_universe 优先，不被 day_catalog 覆盖
    assert got["s9"] == KICKOFF_MS  # 深度行开球为空 → 回退
    assert got["1496259"] == int(
        datetime(2018, 2, 26, 0, 30, tzinfo=BEIJING).timestamp() * 1000
    )
    assert "zzz" not in got


def test_load_kickoffs_without_day_catalog_does_not_fall_back(tmp_path: Path) -> None:
    """轻量赛程视图缺席（未建/夹具）：不回退、不炸。"""
    con = _duck_fixture(tmp_path)
    try:
        got = load_kickoffs(con, fallback_sids=["s1", "s-not-listed"])
    finally:
        con.close()
    assert got == {"s1": KICKOFF_MS, "s2": KICKOFF_MS, "s9": KICKOFF_MS}


def _claims_db(path: Path, rows: list[tuple[str, str, str, str, object]]) -> Path:
    """目录最小桥库：jc_match_id, sid, tier, score_check, meta。"""
    db = sqlite3.connect(path)
    db.executescript(
        """
        DROP TABLE IF EXISTS jc_srct_catalog;
        CREATE TABLE jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT, tier TEXT, status TEXT,
            score_check TEXT, strict INTEGER, meta TEXT, method TEXT)
        """
    )
    db.executemany(
        "INSERT INTO jc_srct_catalog VALUES (?,?,?,?,?,?,?,?)",
        [
            (mid, sid, tier, "linked", score, 1, json.dumps(meta), "name_day")
            for mid, sid, tier, score, meta in rows
        ],
    )
    db.commit()
    db.close()
    return path


def _close(as_of_ms: int, line: float = -1.0) -> JcHhadClose:
    return JcHhadClose(
        cover=0.3, line=line, qh=0.3, qd=0.25, qa=0.45, as_of_ms=as_of_ms
    )


def test_resolve_duplicate_sid_drops_weak_claims_before_comparing_as_of() -> None:
    """决胜规则：有强认领时弱认领（league_free / 非 strict）不参与 as_of 比较；
    全是弱认领照旧取 as_of 较晚者、并列 jc_match_id 升序；被丢弃的 (mid, 原因)
    按 mid 升序返回。"""
    weak = frozenset({"m-weak"})
    winner, close, dropped = _resolve_duplicate_sid(
        [("m-weak", _close(-1)), ("m-strong", _close(-60))], weak
    )
    assert (winner, close.as_of_ms) == ("m-strong", -60)  # 弱认领虽更晚仍被剔
    assert dropped == [("m-weak", DROP_WEAK_CLAIM)]

    # 全弱：按 as_of
    winner, close, dropped = _resolve_duplicate_sid(
        [("a", _close(-60)), ("b", _close(-10))], frozenset({"a", "b"})
    )
    assert (winner, close.as_of_ms, dropped) == ("b", -10, [("a", DROP_NOT_LATEST)])

    # 并列：jc_match_id 升序
    winner, _, dropped = _resolve_duplicate_sid(
        [("b", _close(-10)), ("a", _close(-10))]
    )
    assert (winner, dropped) == ("a", [("b", DROP_NOT_LATEST)])


def test_duplicate_sid_drops_weak_claim_and_records_it(tmp_path: Path) -> None:
    """同 sid 多认领：league_free 认领（as_of 更晚）让位给联赛门内强认领，
    被丢弃的 (sid, jc_match_id, 原因) 记进审计；两条都强时仍是 as_of 较晚者。"""
    con = _duck_fixture(tmp_path)
    try:
        con.execute(
            "INSERT INTO jc_sp_change_event VALUES"
            " ('m6', 'hhad', NULL, -1.0, ?, NULL, 0, 3.00, 3.30, 2.30,"
            " NULL, NULL, '英超')",
            [datetime.fromtimestamp((KICKOFF_MS - 5 * 60_000) / 1000, tz=UTC)],
        )
        # s1 两笔认领：m3（tier4 强认领，as_of −10min）vs m6（league_free，as_of −5min）
        weak_first = _claims_db(
            tmp_path / "weak.db",
            [
                ("m3", "s1", "tier4", "ok", {}),
                ("m6", "s1", "tier2", "ok", {"league_free": True}),
            ],
        )
        face, mid_of_sid, audit = build_jc_hhad_face_full(con, weak_first)
        assert mid_of_sid["s1"] == "m3"
        assert face["s1"].as_of_ms == KICKOFF_MS - 10 * 60_000
        assert audit["dup_sid_resolved"] == 1
        assert audit["dup_sid_dropped_total"] == 1
        assert audit["dup_sid_dropped"] == [
            {"sid": "s1", "jc_match_id": "m6", "reason": DROP_WEAK_CLAIM}
        ]

        both_strong = _claims_db(
            tmp_path / "strong.db",
            [
                ("m1", "s1", "tier1", "ok", {}),
                ("m3", "s1", "tier4", "ok", {}),
                ("m6", "s1", "tier2", "ok", {}),
            ],
        )
        face, mid_of_sid, audit = build_jc_hhad_face_full(con, both_strong)
        assert mid_of_sid["s1"] == "m6"  # as_of 较晚者胜出
        assert face["s1"].as_of_ms == KICKOFF_MS - 5 * 60_000
        assert audit["dup_sid_dropped"] == [
            {"sid": "s1", "jc_match_id": "m1", "reason": DROP_NOT_LATEST},
            {"sid": "s1", "jc_match_id": "m3", "reason": DROP_NOT_LATEST},
        ]
        assert audit["dup_sid_dropped_total"] == 2
    finally:
        con.close()


def test_duplicate_sid_dropped_audit_is_bounded(tmp_path: Path) -> None:
    """被丢弃认领的留名有界（最多 DUP_SID_DROPPED_LIMIT 条），总数不截断。"""
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE fixture_universe (sid VARCHAR, kickoff TIMESTAMP)")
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
        n = DUP_SID_DROPPED_LIMIT + 11
        rows: list[tuple[str, str, str, str, object]] = []
        for i in range(n):
            sid, strong, weak = f"s{i:03d}", f"m{i:03d}", f"w{i:03d}"
            con.execute(
                "INSERT INTO fixture_universe VALUES (?, ?)",
                [sid, datetime(2023, 9, 1, 18, 0)],
            )
            for mid, offset_min in ((strong, -30), (weak, -5)):
                con.execute(
                    "INSERT INTO jc_sp_change_event VALUES"
                    " (?, 'hhad', NULL, -1.0, ?, NULL, 0, 2.50, 3.10, 2.80,"
                    " NULL, NULL, '英超')",
                    [
                        mid,
                        datetime.fromtimestamp(
                            (KICKOFF_MS + offset_min * 60_000) / 1000, tz=UTC
                        ),
                    ],
                )
            rows.append((strong, sid, "tier1", "ok", {}))
            rows.append((weak, sid, "tier2", "ok", {"league_free": True}))
        bridge = _claims_db(tmp_path / "bounded.db", rows)
        face, mid_of_sid, audit = build_jc_hhad_face_full(con, bridge)
        assert len(face) == n
        assert all(mid_of_sid[sid].startswith("m") for sid in face)  # 强认领全胜
        assert audit["dup_sid_dropped_total"] == n
        assert len(audit["dup_sid_dropped"]) == DUP_SID_DROPPED_LIMIT
        assert {entry["reason"] for entry in audit["dup_sid_dropped"]} == {
            DROP_WEAK_CLAIM
        }
        assert audit["dup_sid_dropped"][0] == {
            "sid": "s000",
            "jc_match_id": "w000",
            "reason": DROP_WEAK_CLAIM,
        }
    finally:
        con.close()
