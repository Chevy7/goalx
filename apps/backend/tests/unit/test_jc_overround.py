"""U11 信号②a 分玩法 overround rolling 周读（edge-deep 票 13，E-49）。

口径直证：
- 纯函数：五玩法末笔解析（ticket 16 键结构裁剪）/ 位移门数学 / 断点 era 面；
- 周读：窗=滚动 90 日（止于读数周周日）vs 紧邻前 90 日窗，分玩法均值位移；
- 留痕：edge_observations（scanner='jc-overround'，键另起勿复用 'h8'）
  同周 REPLACE 幂等；**永不写 edge_findings**（红线：不产候选）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import jc_overround

# ---- 合成 payload（真实 bronze 形态裁剪：五玩法各一笔 + f 旗 + goalLine） ----

#: had 三价去水后 overround=1.1290（ticket 16 同量级）
HAD_TRIPLE = (2.20, 3.50, 3.40)
HHAD_TRIPLE = (2.30, 4.80, 2.06)
TTG_PRICES = ("100.0", "20.00", "8.75", "5.65", "4.60", "4.75", "5.80", "3.95")
HAFU_PRICES = tuple("7.50" for _ in range(9))
CRS_PRICES = dict.fromkeys(jc_overround.KEYS_BY_PLAY["crs"], "25.00")
CRS_PRICES.update({"s00s00": "8.00", "s01s00": "15.00", "s02s01": "20.00"})


def _row(day: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    row = {"updateDate": day, "updateTime": "22:00:00", **(extra or {})}
    return row


def _payload(
    day: str,
    *,
    had: tuple[str, str, str] | None = None,
    hhad: tuple[str, str, str] | None = None,
    ttg: tuple[str, ...] | None = None,
    hafu: tuple[str, ...] | None = None,
    crs: dict[str, str] | None = None,
) -> dict[str, Any]:
    history: dict[str, list[dict[str, str]]] = {}
    if had is not None:
        history["hadList"] = [_row(day, {"h": had[0], "d": had[1], "a": had[2]})]
    if hhad is not None:
        history["hhadList"] = [
            _row(day, {"h": hhad[0], "d": hhad[1], "a": hhad[2], "goalLine": "-1"})
        ]
    if ttg is not None:
        flags = {f"s{i}f": "0" for i in range(8)}
        history["ttgList"] = [
            _row(day, {**dict(zip(TTG_KEYS_REF, ttg, strict=True)), **flags})
        ]
    if hafu is not None:
        history["hafuList"] = [_row(day, dict(zip(HAFU_KEYS_REF, hafu, strict=True)))]
    if crs is not None:
        flags = {f"{key}f": "0" for key in crs}
        history["crsList"] = [_row(day, {**crs, **flags, "goalLine": ""})]
    return {"oddsHistory": history, "sectionsNo999": "3:0"}


TTG_KEYS_REF = tuple(f"s{i}" for i in range(8))
HAFU_KEYS_REF = ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa")


def _full_payload(day: str) -> dict[str, Any]:
    return _payload(
        day,
        had=tuple(str(v) for v in HAD_TRIPLE),
        hhad=tuple(str(v) for v in HHAD_TRIPLE),
        ttg=TTG_PRICES,
        hafu=HAFU_PRICES,
        crs=CRS_PRICES,
    )


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jc_overround, "MIN_N", 3)


# ---- 冻结常量与键结构（票 16 键结构逐字钉死） ----


def test_frozen_constants_and_key_shapes() -> None:
    assert jc_overround.SCANNER == "jc-overround"  # 键另起，勿复用 "h8"
    assert jc_overround.PLAYS == ("had", "hhad", "ttg", "crs", "hafu")
    assert jc_overround.KEYS_BY_PLAY["had"] == ("h", "d", "a")
    assert jc_overround.KEYS_BY_PLAY["hhad"] == ("h", "d", "a")
    assert jc_overround.KEYS_BY_PLAY["ttg"] == tuple(f"s{i}" for i in range(8))
    assert len(jc_overround.KEYS_BY_PLAY["crs"]) == 31  # crs 31 格
    assert len(jc_overround.KEYS_BY_PLAY["hafu"]) == 9  # hafu 9 格
    assert "sNf" not in jc_overround.KEYS_BY_PLAY["ttg"]  # 封盘旗不入和
    assert jc_overround.WINDOW_DAYS == 90
    assert jc_overround.MIN_N == 100
    assert jc_overround.GATE_SE == 2.0


# ---- 纯函数：五玩法末笔解析 ----


def test_playtype_terminal_overround_per_play() -> None:
    """末笔 Σ1/SP 逐玩法手工算例：had=1.1290 / ttg 8 格含长赔 / crs 31 格。"""
    payload = _full_payload("2026-11-10")
    day, overround = jc_overround.playtype_terminal(payload, "had")
    assert day == "2026-11-10"
    assert overround == pytest.approx(1 / 2.2 + 1 / 3.5 + 1 / 3.4, abs=1e-9)
    _d, hhad_or = jc_overround.playtype_terminal(payload, "hhad")
    assert hhad_or == pytest.approx(1 / 2.3 + 1 / 4.8 + 1 / 2.06, abs=1e-9)
    _d, ttg_or = jc_overround.playtype_terminal(payload, "ttg")
    assert ttg_or == pytest.approx(sum(1 / float(v) for v in TTG_PRICES), abs=1e-9)
    _d, crs_or = jc_overround.playtype_terminal(payload, "crs")
    assert crs_or == pytest.approx(
        sum(1 / float(v) for v in CRS_PRICES.values()), abs=1e-9
    )
    _d, hafu_or = jc_overround.playtype_terminal(payload, "hafu")
    assert hafu_or == pytest.approx(9 * (1 / 7.5), abs=1e-9)


def test_playtype_terminal_takes_last_row_and_guards() -> None:
    """末笔=列表最后一行；空列表/缺格/价≤1/无日期 → None（不冒充部分和）。"""
    payload = _full_payload("2026-11-10")
    # 多笔：末笔胜出（day 取最后一笔）
    payload["oddsHistory"]["hadList"].insert(
        0, _row("2026-11-09", {"h": "2.5", "d": "3.6", "a": "3.5"})
    )
    day, overround = jc_overround.playtype_terminal(payload, "had")
    assert day == "2026-11-10"
    assert overround == pytest.approx(1 / 2.2 + 1 / 3.5 + 1 / 3.4, abs=1e-9)
    # 空玩法（合法空：非 JC 面/未开售）→ None
    assert jc_overround.playtype_terminal({"oddsHistory": {}}, "had") is None
    # ttg 缺一格 → None（全档位有效才成锚）
    broken = _payload("2026-11-10", ttg=TTG_PRICES)
    del broken["oddsHistory"]["ttgList"][0]["s7"]
    assert jc_overround.playtype_terminal(broken, "ttg") is None
    # 价 ≤1（封盘价 "0"/长赔价 1.0）→ None
    bad_price = _full_payload("2026-11-10")
    bad_price["oddsHistory"]["hafuList"][0]["dd"] = "1.0"
    assert jc_overround.playtype_terminal(bad_price, "hafu") is None
    # 末笔无 updateDate → None
    no_day = _full_payload("2026-11-10")
    del no_day["oddsHistory"]["crsList"][0]["updateDate"]
    assert jc_overround.playtype_terminal(no_day, "crs") is None


def test_terminal_overrounds_coverage_counts() -> None:
    """面装载：逐玩法 (day, overround) 列 + 覆盖账（玩法缺席如实分列）。"""
    payloads = [_full_payload("2026-11-10"), _full_payload("2026-08-01")]
    partial = _payload("2026-07-01", had=tuple(str(v) for v in HAD_TRIPLE))
    payloads.append(partial)
    by_play, coverage = jc_overround.terminal_overrounds(payloads)
    assert coverage["n_bronze"] == 3
    assert coverage["n_parsed"] == {"had": 3, "hhad": 2, "ttg": 2, "crs": 2, "hafu": 2}
    assert len(by_play["had"]) == 3
    assert len(by_play["crs"]) == 2


# ---- 纯函数：位移门 / 断点 era 面 ----


def test_overround_gate_worked_example() -> None:
    """门=|Δmean|>2·√(SE_win²+SE_prev²) 且双侧 n≥地板（样本 SE 手工算例）。"""
    win = [1.14, 1.15, 1.16]  # mean 1.15
    prev = [1.10, 1.11, 1.12]  # mean 1.11
    gate = jc_overround.overround_gate(win, prev, min_n=3)
    assert gate["n_win"] == 3
    assert gate["n_prev"] == 3
    assert gate["mean_win"] == pytest.approx(1.15, abs=1e-9)
    assert gate["mean_prev"] == pytest.approx(1.11, abs=1e-9)
    assert gate["disp"] == pytest.approx(0.04, abs=1e-9)
    se_win = (sum((v - 1.15) ** 2 for v in win) / 2) ** 0.5 / 3**0.5
    se_prev = (sum((v - 1.11) ** 2 for v in prev) / 2) ** 0.5 / 3**0.5
    se = (se_win**2 + se_prev**2) ** 0.5
    assert gate["se"] == pytest.approx(se, abs=1e-6)  # 留痕 6 位舍入
    assert gate["crossed"] is True  # 0.04 > 2·0.00816（手工比较）
    # 地板：n_prev=2 < 3 → insufficient 不判门
    below = jc_overround.overround_gate(win, prev[:2], min_n=3)
    assert below["status"] == jc_overround.STATUS_INSUFFICIENT
    assert below["crossed"] is False


def test_era_face_detects_step_shift() -> None:
    """断点 era 面：[bp−90,bp) vs [bp,bp+90) 水平位移（2019 断点同构算例）。"""
    before = [(f"2019-01-{d:02d}", 1.10) for d in range(1, 28)]
    after = [(f"2019-03-{d:02d}", 1.13) for d in range(1, 28)]
    face = jc_overround.era_face(before + after, "2019-02-11", min_n=20)
    assert face["n_before"] == 27
    assert face["n_after"] == 27
    assert face["mean_before"] == pytest.approx(1.10, abs=1e-9)
    assert face["mean_after"] == pytest.approx(1.13, abs=1e-9)
    assert face["disp"] == pytest.approx(0.03, abs=1e-9)
    assert face["crossed"] is True  # 常数位移零方差 → SE=0 → 必越门
    # 窗外行不入面
    outside = jc_overround.era_face(
        before + after + [("2018-06-01", 1.10)], "2019-02-11", min_n=20
    )
    assert outside["n_before"] == 27
    # 单侧空 → insufficient
    one_sided = jc_overround.era_face(before, "2019-02-11", min_n=20)
    assert one_sided["status"] == jc_overround.STATUS_INSUFFICIENT


# ---- 周读编排：compute_overround_week + 留痕 ----


def test_compute_week_bucketizes_and_gates_per_play(
    small_floor: None,
) -> None:
    """周读：窗 [08-18..11-15] vs 前窗 [05-20..08-17]（2026-W46 端点）。"""
    payloads = [_full_payload(f"2026-11-{10 + i:02d}") for i in range(4)]
    payloads += [_full_payload(f"2026-07-{10 + i:02d}") for i in range(4)]
    report = jc_overround.compute_overround_week(payloads, 2026, 46)
    assert report["window_key"] == "2026-W46"
    assert report["window"] == {"from": "2026-08-18", "to": "2026-11-15", "days": 90}
    assert report["prev"]["from"] == "2026-05-20"
    assert report["prev"]["to"] == "2026-08-17"
    assert report["status"] == jc_overround.STATUS_OK  # 同分布 → 绿
    for play in jc_overround.PLAYS:
        reading = report["plays"][play]
        assert reading["status"] == jc_overround.STATUS_OK, (play, reading)
        assert reading["n_win"] == 4
        assert reading["n_prev"] == 4


def test_compute_week_drift_on_vig_step(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """前窗 had 高赔（低抽水）→ 窗内低赔（高抽水）：had 位移越门，ttg 同分布绿。"""
    win_had = ("1.8", "2.6", "4.4")  # Σ1/SP≈1.29（构造算例，门只看位移）
    prev_had = ("3.1", "3.3", "3.2")  # Σ1/SP≈0.97
    payloads = [
        _payload(f"2026-11-{10 + i:02d}", had=win_had, ttg=TTG_PRICES) for i in range(4)
    ]
    payloads += [
        _payload(f"2026-07-{10 + i:02d}", had=prev_had, ttg=TTG_PRICES)
        for i in range(4)
    ]
    report = jc_overround.compute_overround_week(payloads, 2026, 46)
    assert report["plays"]["had"]["status"] == jc_overround.STATUS_DRIFT
    assert report["plays"]["had"]["crossed"] is True
    assert report["plays"]["ttg"]["status"] == jc_overround.STATUS_OK
    assert report["status"] == jc_overround.STATUS_DRIFT


def test_compute_week_insufficient_below_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """双侧样本 <地板 → 各玩法 insufficient 不判门（宁缺毋假）。"""
    monkeypatch.setattr(jc_overround, "MIN_N", 10)
    payloads = [_full_payload("2026-11-10"), _full_payload("2026-07-10")]
    report = jc_overround.compute_overround_week(payloads, 2026, 46)
    for play in jc_overround.PLAYS:
        assert report["plays"][play]["status"] == jc_overround.STATUS_INSUFFICIENT
    assert report["status"] == jc_overround.STATUS_INSUFFICIENT


def test_land_week_observation_only_never_findings(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """留痕：observations 同周 REPLACE 幂等；越门也不落 findings（红线）。"""
    win_had = ("1.8", "2.6", "4.4")
    prev_had = ("3.1", "3.3", "3.2")
    payloads = [_payload(f"2026-11-{10 + i:02d}", had=win_had) for i in range(4)] + [
        _payload(f"2026-07-{10 + i:02d}", had=prev_had) for i in range(4)
    ]
    report = jc_overround.compute_overround_week(payloads, 2026, 46)
    jc_overround.land_week(db, report)
    row = db.execute(
        "SELECT payload FROM edge_observations"
        " WHERE scanner='jc-overround' AND window_key='2026-W46'"
    ).fetchone()
    assert row is not None
    assert json.loads(str(row[0]))["plays"]["had"]["crossed"] is True
    assert (
        db.execute("SELECT COUNT(*) FROM edge_findings").fetchone()[0] == 0
    )  # 红线：不产候选
    # 幂等：同周重跑 REPLACE 单行
    jc_overround.land_week(db, report)
    assert (
        db.execute(
            "SELECT COUNT(*) FROM edge_observations WHERE scanner='jc-overround'"
        ).fetchone()[0]
        == 1
    )


def test_latest_face_and_window_keys(db: sqlite3.Connection, small_floor: None) -> None:
    """读面：最新周键行（晨检消费）；无行 None。"""
    assert jc_overround.latest_overround_face(db) is None
    payloads = [_full_payload(f"2026-11-{10 + i:02d}") for i in range(4)]
    payloads += [_full_payload(f"2026-07-{10 + i:02d}") for i in range(4)]
    report = jc_overround.compute_overround_week(payloads, 2026, 46)
    jc_overround.land_week(db, report)
    face = jc_overround.latest_overround_face(db)
    assert face is not None
    assert face["window_key"] == "2026-W46"
    assert face["created_at"]
    assert jc_overround.latest_window_keys(db) == ["2026-W46"]


def test_bronze_unreadable_note_lands_insufficient(db: sqlite3.Connection) -> None:
    """bronze 面不可读：读数 insufficient + 成因注记（宁缺毋假，不冒充供给黄）。"""
    report = jc_overround.compute_overround_week([], 2026, 46, bronze_error=True)
    assert report["status"] == jc_overround.STATUS_INSUFFICIENT
    assert "不可读" in str(report["note"])
    jc_overround.land_week(db, report)
    face = jc_overround.latest_overround_face(db)
    assert face is not None
    assert "不可读" in str(face["payload"].get("note", ""))


# ---- 任务面（tasks 接线在 test_u11_tasks；此处只钉纯面） ----


def test_connect_migrate_roundtrip() -> None:
    """模块导入不触发副作用（connect/migrate 形状冒烟——契约同 h8 测试族）。"""
    conn = connect(":memory:")
    try:
        migrate(conn)
        assert conn.execute("SELECT COUNT(*) FROM edge_observations").fetchone()
    finally:
        conn.close()
