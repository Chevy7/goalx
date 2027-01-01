"""H8 漂移监测读数面（edge-frontier-20261113 票 01，prereg-h8.md）。

口径直证（预注册 §1-§3 的数字进测试）：
- 纯函数：位移门数学 / BH step-up / 长赔单池 / 三向校准统计 / 周窗；
- compute_h8_week：三读数绿/红/供给不足黄三态、触发位、留痕
  （edge_observations scanner='h8' 周键 REPLACE）与发现落账
  （edge_findings 复用 insert_findings）；
- latest_h8_face 读面、晨检项 27 三态、任务守卫（库/ISO 周/桥金丝雀
  defer）、datasets 注册推导（test_datasets_registry 另钉）。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import edge_scan, h8_drift

# ---- 冻结常量（prereg-h8 §5 自由度清单逐字钉死） ----


def test_prereg_frozen_constants() -> None:
    """窗 90 日/门 2.0·SE/地板 100/RW·BH α=0.05/长赔界 0.30/注册数 25。"""
    assert h8_drift.WINDOW_DAYS == 90
    assert h8_drift.GATE_SE == 2.0
    assert h8_drift.MIN_N == 100
    assert h8_drift.RW_ALPHA == 0.05
    assert h8_drift.RW_REPLICATES == 2000
    assert h8_drift.BH_ALPHA == 0.05
    assert h8_drift.FLB_PROB_CEILING == 0.30
    assert h8_drift.REGISTERED_TESTS == {"r1": 21, "r2": 3, "r3": 1, "total": 25}
    assert h8_drift.SCANNER == "h8"


# ---- 纯函数：周窗 / 位移门 / BH / 长赔池 / 三向统计（预注册 §1.0-§1.3） ----


def test_week_window_is_rolling_90_days_ending_iso_sunday() -> None:
    """窗端点=读数周 ISO 周日；from=end−89 日（2026-W46 周日=11-15）。"""
    assert h8_drift.week_window(2026, 46) == ("2026-08-18", "2026-11-15")


def test_displacement_gate_math() -> None:
    """门=|dev_win−dev_base|>2·√(SE_win²+SE_base²) 且 n_win≥地板（手工算例）。"""
    crossed = h8_drift.displacement_gate(
        n_win=150, dev_win=0.10, se_win=0.03, dev_base=0.005, se_base=0.01
    )
    assert crossed["disp"] == pytest.approx(0.095, abs=1e-6)
    assert crossed["se"] == pytest.approx(math.sqrt(0.001), abs=1e-6)
    assert crossed["crossed"] is True  # 0.095 > 2·0.0316
    below_floor = h8_drift.displacement_gate(
        n_win=99, dev_win=0.10, se_win=0.03, dev_base=0.005, se_base=0.01
    )
    assert below_floor["crossed"] is False  # n<地板
    quiet = h8_drift.displacement_gate(
        n_win=150, dev_win=0.05, se_win=0.04, dev_base=0.005, se_base=0.01
    )
    assert quiet["crossed"] is False  # 0.045 < 2·√0.0017≈0.0825


def test_bh_stepup_monotone_adjustment() -> None:
    """BH step-up 算例：{a:.01,c:.03,b:.04} → adj {a:.03,b:.04,c:.04}。"""
    adjusted = h8_drift.bh_stepup({"a": 0.01, "b": 0.04, "c": 0.03})
    assert adjusted == pytest.approx({"a": 0.03, "b": 0.04, "c": 0.04}, abs=1e-9)


def test_pool_face_aggregates_longshot_observations() -> None:
    """R3 长赔池：p<0.30 三观测合并 n/mp̄/af/dev/se（n 加权均值代数等价）。"""
    rows = [
        edge_scan.ObsRow("d", 0.08, True),
        edge_scan.ObsRow("a", 0.15, False),
        edge_scan.ObsRow("h", 0.25, False),
        edge_scan.ObsRow("h", 0.45, True),  # 0.45≥0.30 不入池
    ]
    pool = h8_drift.pool_face(rows)
    assert pool is not None
    assert pool["n"] == 3
    assert pool["mean_prob"] == pytest.approx(0.16, abs=1e-6)
    assert pool["actual_freq"] == pytest.approx(1 / 3, abs=1e-6)  # 留痕 6 位舍入
    assert pool["dev"] == pytest.approx(1 / 3 - 0.16, abs=1e-6)
    assert pool["se"] == pytest.approx(math.sqrt(0.16 * 0.84 / 3), rel=1e-4)
    assert h8_drift.pool_face([edge_scan.ObsRow("h", 0.45, True)]) is None


def test_direction_face_binomial_stats() -> None:
    """R2 三向统计：h/d/a 各 n/mp̄/af/dev/se（二项 SE，手工算例）。"""
    rows = [
        edge_scan.ObsRow("h", 0.5, True),
        edge_scan.ObsRow("h", 0.4, False),
        edge_scan.ObsRow("d", 0.3, False),
        edge_scan.ObsRow("d", 0.35, False),
        edge_scan.ObsRow("a", 0.2, False),
        edge_scan.ObsRow("a", 0.25, True),
    ]
    face = h8_drift.direction_face(rows)
    assert set(face) == {"h", "d", "a"}
    assert face["h"]["n"] == 2
    assert face["h"]["mean_prob"] == pytest.approx(0.45, abs=1e-9)
    assert face["h"]["dev"] == pytest.approx(0.05, abs=1e-9)
    assert face["h"]["se"] == pytest.approx(math.sqrt(0.45 * 0.55 / 2), rel=1e-4)
    assert face["d"]["dev"] == pytest.approx(-0.325, abs=1e-9)
    assert face["a"]["actual_freq"] == pytest.approx(0.5, abs=1e-9)


def test_displacement_segments_join_and_gate() -> None:
    """win/base 段统计 → 同键位移段（未校正门；供 RW 接线）。"""
    win = {
        "p40-50:h": {
            "n": 150,
            "mean_prob": 0.45,
            "actual_freq": 0.5,
            "dev": 0.05,
            "se": 0.03,
        }
    }
    base = {
        "p40-50:h": {
            "n": 900,
            "mean_prob": 0.44,
            "actual_freq": 0.445,
            "dev": 0.005,
            "se": 0.01,
        },
        "p10-20:d": {
            "n": 500,
            "mean_prob": 0.15,
            "actual_freq": 0.15,
            "dev": 0.0,
            "se": 0.02,
        },
    }
    segments = h8_drift.displacement_segments(win, base)
    assert set(segments) == {"p40-50:h"}  # 交集：win 缺的段不判
    seg = segments["p40-50:h"]
    assert seg["disp"] == pytest.approx(0.045, abs=1e-6)
    assert seg["crossed"] is False  # 0.045 < 2·√(0.0009+0.0001)≈0.0632


# ---- 库面 fixture：已结算竞彩场（test_edge_scan 同款种子形态） ----


def _jc_payload(day: str, *, hg: int, ag: int, settled: bool = True) -> dict[str, Any]:
    """bronze 形态 payload（SP 末笔+官方比分同一行；批 2 起比分须带
    开奖组合佐证才进面——settled=False 即收口拍赛中截面形态）。"""
    return {
        "oddsHistory": {
            "hadList": [
                {
                    "updateDate": day,
                    "updateTime": "22:00:00",
                    "h": JC_ODDS[0],
                    "d": JC_ODDS[1],
                    "a": JC_ODDS[2],
                }
            ]
        },
        "matchResultList": (
            [{"poolCode": "HAD", "code": "H", "combination": "3"}] if settled else []
        ),
        "sectionsNo999": f"{hg}:{ag}",
    }


_JC_PAYLOADS: list[dict[str, Any]] = []


#: 合成 JC 场价组（去水后 h≈0.439/d≈0.276/a≈0.284——h 在 p40-50，d/a 长赔入 R3 池）
JC_ODDS = (2.2, 3.5, 3.4)
#: R2 合成 gold cons 行值（close_rows 注入缝的行形状；Shin 概率原值）
CONS_TRIPLE = {"h": 0.5, "d": 0.3, "a": 0.2}


def _gold_row(day: str, *, home_goals: int, away_goals: int) -> dict[str, Any]:
    return {
        "day": day,
        "home_goals": home_goals,
        "away_goals": away_goals,
        "close1x2_cons_h": CONS_TRIPLE["h"],
        "close1x2_cons_d": CONS_TRIPLE["d"],
        "close1x2_cons_a": CONS_TRIPLE["a"],
    }


def _close_rows(rows: list[dict[str, Any]]) -> Any:
    return lambda: list(rows)


def _seed_baseline(
    db: sqlite3.Connection, n: int = 4, *, home_win: bool = True
) -> None:
    """基线带：2026-07 上旬 n 场（day < 窗起 2026-08-18）。"""
    for i in range(n):
        _JC_PAYLOADS.append(
            _jc_payload(
                f"2026-07-{10 + i:02d}",
                hg=2 if home_win else 0,
                ag=0 if home_win else 2,
            )
        )


def _seed_window(db: sqlite3.Connection, n: int = 4, *, home_win: bool = True) -> None:
    """窗内（2026-W46=[08-18..11-15]）：11 月中旬 n 场。"""
    for i in range(n):
        _JC_PAYLOADS.append(
            _jc_payload(
                f"2026-11-{10 + i:02d}",
                hg=2 if home_win else 0,
                ag=0 if home_win else 2,
            )
        )


def _jc_face(iso_year: int, iso_week: int) -> h8_drift.JcFace:
    """快照当前种子 payload，按指定周窗用真装载核心切窗/基线（消费即清）。"""
    payloads = [dict(row) for row in _JC_PAYLOADS]
    _JC_PAYLOADS.clear()

    def face() -> tuple[
        list[Any], list[tuple[float, float, float]], list[Any], dict[str, int]
    ]:
        window_from, window_end = h8_drift.week_window(iso_year, iso_week)
        return h8_drift.jc_face_from_payloads(
            payloads, window_from=window_from, window_end=window_end
        )

    return face


def _compute(
    db: sqlite3.Connection, iso_year: int, iso_week: int, *, close_rows: Any
) -> dict[str, Any]:
    report = h8_drift.compute_h8_week(
        db,
        iso_year,
        iso_week,
        close_rows=close_rows,
        jc_face=_jc_face(iso_year, iso_week),
    )
    # 物理钟钉周键：record_observation 落真实墙钟，而晨检断言用固定假钟
    # now——混钟会让 >8 天陈旧线随真实日期漂移（2026-11-22 起永久红）。
    # 钉=窗末日+1 日 01:05（该周晨检时点），周键间严格单调。
    _, window_end = h8_drift.week_window(iso_year, iso_week)
    stamp = (
        (datetime.fromisoformat(window_end) + timedelta(days=1))
        .replace(hour=1, minute=5, tzinfo=UTC)
        .isoformat()
    )
    db.execute(
        "UPDATE edge_observations SET created_at=? WHERE scanner='h8' AND window_key=?",
        (stamp, f"{iso_year}-W{iso_week:02d}"),
    )
    db.commit()
    return report


def _green_close_rows(n: int = 4) -> list[dict[str, Any]]:
    """R2 供给：基线/窗同分布（主胜）——绿。"""
    return [
        _gold_row(f"2026-07-{10 + i:02d}", home_goals=2, away_goals=0) for i in range(n)
    ] + [
        _gold_row(f"2026-11-{10 + i:02d}", home_goals=2, away_goals=0) for i in range(n)
    ]


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """地板压到 3（合成小库可判；生产常量 100 由 prereg-h8 冻结）。"""
    monkeypatch.setattr(h8_drift, "MIN_N", 3)


def _h8_finding_keys(db: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in db.execute("SELECT segment_key FROM edge_findings WHERE scanner='h8'")
    }


# ---- compute_h8_week：三读数三态 + 留痕 + 发现落账 ----


def test_compute_week_green_lands_observation_only(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """窗/基线同分布 → 三读数绿、不触发、只留观测零发现。"""
    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=True)
    report = _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    assert report["window_key"] == "2026-W46"
    assert report["window"] == {"from": "2026-08-18", "to": "2026-11-15", "days": 90}
    assert report["registered_tests"] == {"r1": 21, "r2": 3, "r3": 1, "total": 25}
    assert report["triggered"] is False
    for name in h8_drift.READINGS:
        assert report["readings"][name]["status"] == "ok", (
            name,
            report["readings"][name],
        )
    row = db.execute(
        "SELECT payload FROM edge_observations"
        " WHERE scanner='h8' AND window_key='2026-W46'"
    ).fetchone()
    assert row is not None
    payload = json.loads(str(row[0]))
    assert payload["triggered"] is False
    assert payload["gate"]["gate_se"] == 2.0
    assert (
        db.execute("SELECT COUNT(*) FROM edge_findings WHERE scanner='h8'").fetchone()[
            0
        ]
        == 0
    )


def test_compute_week_r1_r3_drift_on_outcome_flip(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """基线全主胜、窗全客胜（同价组）→ R1/R3 位移越门（RW/单检验），R2 绿。"""
    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=False)
    report = _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    readings = report["readings"]
    assert readings[h8_drift.READING_R1]["status"] == "drift"
    assert readings[h8_drift.READING_R3]["status"] == "drift"
    assert readings[h8_drift.READING_R2]["status"] == "ok"  # 三读数独立判
    assert report["triggered"] is True
    keys = _h8_finding_keys(db)
    assert "p40-50:h" in keys  # R1 段位移发现
    assert "flb:p00-30" in keys  # R3 池位移发现
    # 幂等：同窗重跑不重复落发现（UNIQUE 吸收），观测 REPLACE 单行
    _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    assert db.execute(
        "SELECT COUNT(*) FROM edge_findings WHERE scanner='h8'"
    ).fetchone()[0] == len(keys)
    assert (
        db.execute(
            "SELECT COUNT(*) FROM edge_observations WHERE scanner='h8'"
        ).fetchone()[0]
        == 1
    )


def test_compute_week_r2_drift_lands_close_findings(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """R2 面：cons 同概率基线主胜/窗客胜 → h/a 向位移越门，落 close 发现。"""
    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=True)  # R1/R3 面同分布绿
    rows = [
        _gold_row(f"2026-07-{10 + i:02d}", home_goals=2, away_goals=0) for i in range(4)
    ]
    rows += [
        _gold_row(f"2026-11-{10 + i:02d}", home_goals=0, away_goals=2) for i in range(4)
    ]
    report = _compute(db, 2026, 46, close_rows=_close_rows(rows))
    reading = report["readings"][h8_drift.READING_R2]
    assert reading["status"] == "drift"
    directions = reading["directions"]
    assert directions["h"]["crossed"] is True  # disp=−1.0 vs 门≈0.707
    assert directions["a"]["crossed"] is True
    assert directions["d"]["crossed"] is False  # 同分布向：位移 0
    assert directions["h"]["crossed_bh"] is True  # BH 落账门（p_bh≈0.007≤α）
    assert report["triggered"] is True
    assert {"close1x2:h", "close1x2:a"} <= _h8_finding_keys(db)


def test_compute_week_insufficient_window_is_yellow_not_trigger(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗内覆盖 <地板 → 三读数「供给不足-黄」不判门不触发（注记带比赛周原文）。"""
    monkeypatch.setattr(h8_drift, "MIN_N", 10)
    _seed_baseline(db, n=6, home_win=True)  # 基线 6 场（池 12≥10 通过）
    _seed_window(db, n=2, home_win=False)  # 窗 2 场（面 2<10、池 6<10）
    rows = [
        _gold_row(f"2026-07-{10 + i:02d}", home_goals=2, away_goals=0) for i in range(6)
    ] + [_gold_row(f"2026-11-1{i}", home_goals=0, away_goals=2) for i in range(2)]
    report = _compute(db, 2026, 46, close_rows=_close_rows(rows))
    for name in h8_drift.READINGS:
        reading = report["readings"][name]
        assert reading["status"] == "insufficient", (name, reading)
        assert "供给不足" in str(reading.get("note", ""))
    assert "国际比赛周" in str(report["readings"][h8_drift.READING_R2].get("note", ""))
    assert report["triggered"] is False
    assert (
        db.execute("SELECT COUNT(*) FROM edge_findings WHERE scanner='h8'").fetchone()[
            0
        ]
        == 0
    )


def test_compute_week_insufficient_baseline_is_yellow(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """基线带不足（<地板）→ 位移无锚可依 → 黄不判（宁缺毋假）。"""
    _seed_baseline(db, n=2, home_win=True)
    _seed_window(db, n=4, home_win=True)
    report = _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows(n=4)))
    readings = report["readings"]
    assert readings[h8_drift.READING_R1]["status"] == "insufficient"
    assert "基线" in str(readings[h8_drift.READING_R1].get("note", ""))
    assert report["triggered"] is False


def test_compute_week_r1_landing_gate_is_rw_corrected(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RW 接线红线：落账门=未校正门 ∧ p_rw≤α——p_rw 压平 → R1 不落账不触发。"""
    monkeypatch.setattr(h8_drift, "MIN_N", 3)
    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=False)
    monkeypatch.setattr(
        edge_scan,
        "romano_wolf_stepdown",
        lambda probs, segments, **_kw: {
            key: {"p_raw": 1.0, "p_rw": 1.0, "crossed_rw": False} for key in segments
        },
    )
    report = _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    reading = report["readings"][h8_drift.READING_R1]
    assert reading["status"] == "ok"  # 未越 RW 落账门 → 读数非 drift
    assert not any(re.fullmatch(r"p\d\d-\d\d:[hda]", k) for k in _h8_finding_keys(db))


def test_latest_h8_face_reads_latest_week(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """读面：最新周键行（无行=None）。"""
    assert h8_drift.latest_h8_face(db) is None
    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=True)
    _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    face = h8_drift.latest_h8_face(db)
    assert face is not None
    assert face["window_key"] == "2026-W46"
    assert face["payload"]["triggered"] is False
    assert face["created_at"]


# ---- 任务面（tasks.h8_drift_weekly：守卫 + 桥金丝雀 defer + 接线） ----


def _isolated_settings(tmp_path: Path) -> Any:
    """隔离文件库 settings（任务面自开连接，不走 :memory: fixture）。"""
    from goalx_backend.config import Settings

    return Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        observations_dir=tmp_path / "observations",
    )


def test_weekly_task_guards(tmp_path: Path) -> None:
    """库缺 FileNotFoundError；--iso-year/--iso-week 须成对；未来周拒收。"""
    from datetime import UTC, datetime

    from goalx_backend import tasks

    settings = _isolated_settings(tmp_path)
    with pytest.raises(FileNotFoundError, match="运行面库"):
        tasks.h8_drift_weekly(settings=settings)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    face = connect(settings.db_path)
    try:
        migrate(face)
    finally:
        face.close()
    with pytest.raises(ValueError, match="成对"):
        tasks.h8_drift_weekly(iso_year=2026, settings=settings)
    now = datetime(2026, 11, 16, 1, 10, tzinfo=UTC)  # 周一 09:10 北京 → 最近完整周=W46
    with pytest.raises(ValueError, match="未来"):
        tasks.h8_drift_weekly(iso_year=2026, iso_week=47, settings=settings, now=now)


def test_weekly_task_defers_without_corpus_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语料桥缺席=deferred 不落行（金丝雀先例：覆盖塌缩不冒充供给黄）。"""
    from datetime import UTC, datetime

    from goalx_backend import tasks
    from goalx_backend.data import corpus_duckdb

    settings = _isolated_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    face = connect(settings.db_path)
    try:
        migrate(face)
    finally:
        face.close()

    def _broken_connect(_settings: object, **_kwargs: object) -> Any:
        raise OSError("corpus duckdb 缺席")

    monkeypatch.setattr(corpus_duckdb, "connect_lockfree", _broken_connect)
    payload = tasks.h8_drift_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=datetime(2026, 11, 16, 1, 10, tzinfo=UTC),  # 周一 09:10 北京 → W46 可读
    )
    assert "deferred" in payload
    assert "corpus" in str(payload["deferred"])
    face = connect(settings.db_path)
    try:
        assert (
            face.execute(
                "SELECT COUNT(*) FROM edge_observations WHERE scanner='h8'"
            ).fetchone()[0]
            == 0
        )
    finally:
        face.close()


def test_weekly_task_computes_via_injected_close_rows(tmp_path: Path) -> None:
    """close_rows 注入=免桥全链路：计算+留痕+返回周报 payload。"""
    from datetime import UTC, datetime

    from goalx_backend import tasks

    settings = _isolated_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    face = connect(settings.db_path)
    try:
        migrate(face)
        _seed_baseline(face, home_win=True)
        _seed_window(face, home_win=True)
        face.commit()
    finally:
        face.close()
    payload = tasks.h8_drift_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=datetime(2026, 11, 16, 1, 10, tzinfo=UTC),
        close_rows=_close_rows(_green_close_rows()),
    )
    assert payload["window_key"] == "2026-W46"
    assert payload["triggered"] is False
    face = connect(settings.db_path)
    try:
        row = face.execute(
            "SELECT payload FROM edge_observations WHERE scanner='h8'"
            " AND window_key='2026-W46'"
        ).fetchone()
    finally:
        face.close()
    assert row is not None
    assert json.loads(str(row[0]))["registered_tests"]["total"] == 25


# ---- 晨检项 27（check_h8_drift 三态：红=漂移触发 / 黄=供给不足或陈旧 / 绿） ----


def test_morning_check_item_green(db: sqlite3.Connection, small_floor: None) -> None:
    from goalx_backend.morning_check import check_h8_drift

    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=True)
    _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    item = check_h8_drift(db, now=datetime(2026, 11, 16, 1, 5, tzinfo=UTC))
    assert item.status == "ok"
    assert "r1=ok" in item.detail
    assert "r2=ok" in item.detail
    assert "r3=ok" in item.detail


def test_morning_check_item_red_on_drift(
    db: sqlite3.Connection, small_floor: None
) -> None:
    from goalx_backend.morning_check import check_h8_drift

    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=False)
    _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows()))
    item = check_h8_drift(db, now=datetime(2026, 11, 16, 1, 5, tzinfo=UTC))
    assert item.is_fail
    assert "drift" in item.detail
    assert "重扫" in item.detail  # 红态注记=触发 prereg-h8 §4 重扫协议（人裁执行）


def test_morning_check_item_yellow_states(db: sqlite3.Connection) -> None:
    from goalx_backend.morning_check import check_h8_drift

    now = datetime(2026, 11, 16, 1, 5, tzinfo=UTC)
    unstarted = check_h8_drift(db, now=now)
    assert unstarted.status == "degraded"  # 未首跑：不绿冒充
    assert "未首跑" in unstarted.detail
    # 供给不足黄（比赛周间歇注记原文进 detail——勿虚警）
    monkey = pytest.MonkeyPatch()
    monkey.setattr(h8_drift, "MIN_N", 10)
    try:
        _seed_baseline(db, n=6, home_win=True)
        _seed_window(db, n=2, home_win=False)
        rows = [
            _gold_row(f"2026-07-{10 + i:02d}", home_goals=2, away_goals=0)
            for i in range(6)
        ] + [_gold_row(f"2026-11-1{i}", home_goals=0, away_goals=2) for i in range(2)]
        _compute(db, 2026, 46, close_rows=_close_rows(rows))
    finally:
        monkey.undo()
    yellow = check_h8_drift(db, now=now)
    assert yellow.status == "degraded"
    assert "insufficient" in yellow.detail
    assert "国际比赛周" in yellow.detail  # 供给间歇注记原文（prereg-h8 §2）
    stale = check_h8_drift(db, now=datetime(2026, 11, 30, 1, 5, tzinfo=UTC))
    assert stale.status == "degraded"  # >8 天无新周行 → 黄
    assert "8" in stale.detail


# ---- 三轴 review 修正回归（F1 crossed_keys R3 / F2 注记成因分立 / F3 周键缺档） ----


def test_crossed_keys_covers_r3_only_trigger() -> None:
    """F1：仅 R3 越门（单检验无族）→ 红面 scope 不得为空（与 findings 键同构）。"""
    payload: dict[str, Any] = {
        "triggered": True,
        "readings": {
            h8_drift.READING_R1: {"status": "ok", "crossed_rw": []},
            h8_drift.READING_R2: {"status": "ok", "crossed_bh": []},
            h8_drift.READING_R3: {"status": "drift", "crossed": True},
        },
    }
    assert h8_drift.crossed_keys(payload) == [h8_drift.R3_FINDING_KEY]
    mixed: dict[str, Any] = {
        "triggered": True,
        "readings": {
            h8_drift.READING_R1: {"status": "ok", "crossed_rw": []},
            h8_drift.READING_R2: {"status": "drift", "crossed_bh": ["d"]},
            h8_drift.READING_R3: {"status": "drift", "crossed": True},
        },
    }
    assert h8_drift.crossed_keys(mixed) == ["close1x2:d", h8_drift.R3_FINDING_KEY]


def test_morning_check_red_detail_names_r3_scope(db: sqlite3.Connection) -> None:
    """F1 接线：R3-only 触发 → 晨检红面 scope 含 flb:p00-30（人裁入口不空指）。"""
    from goalx_backend.morning_check import check_h8_drift

    edge_scan.record_observation(
        db,
        h8_drift.SCANNER,
        "2026-W46",
        {
            "triggered": True,
            "readings": {
                h8_drift.READING_R1: {"status": "ok", "crossed_rw": []},
                h8_drift.READING_R2: {"status": "ok", "crossed_bh": []},
                h8_drift.READING_R3: {"status": "drift", "crossed": True},
            },
        },
    )
    db.commit()
    item = check_h8_drift(db, now=datetime(2026, 11, 16, 1, 5, tzinfo=UTC))
    assert item.is_fail
    assert "flb:p00-30" in item.detail


def test_baseline_insufficient_note_has_no_matchweek_claim(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """F2：基线侧不足成因分立——宁缺毋假，不带比赛周间歇文案。"""
    _seed_baseline(db, n=2, home_win=True)
    _seed_window(db, n=4, home_win=True)
    report = _compute(db, 2026, 46, close_rows=_close_rows(_green_close_rows(n=4)))
    note = str(report["readings"][h8_drift.READING_R1]["note"])
    assert "宁缺毋假" in note
    assert "国际比赛周" not in note


def test_week_gap_note_names_missing_weeks() -> None:
    """F3 纯函数：最新两键跳档 ≥2 周指名缺周；相邻/单键/跨年界不误报。"""
    gap = h8_drift.week_gap_note(["2026-W47", "2026-W45"])
    assert gap is not None
    assert "2026-W46" in gap
    assert h8_drift.week_gap_note(["2026-W46", "2026-W45"]) is None
    # 2026=ISO 53 周年（1/1 周四）：W52→W01 间真缺 W53；W53→W01 才相邻
    assert h8_drift.week_gap_note(["2027-W01", "2026-W53"]) is None
    assert "2026-W53" in (h8_drift.week_gap_note(["2027-W01", "2026-W52"]) or "")
    assert h8_drift.week_gap_note(["2026-W46"]) is None


def test_morning_check_degrades_on_week_gap(db: sqlite3.Connection) -> None:
    """F3 接线：W45+W47 留痕（W46 deferred 缺档）→ 晨检黄并点名缺周。"""
    from goalx_backend.morning_check import check_h8_drift

    _seed_baseline(db, home_win=True)
    _seed_window(db, home_win=True)
    green = _close_rows(_green_close_rows())
    _compute(db, 2026, 45, close_rows=green)
    _compute(db, 2026, 47, close_rows=green)
    assert h8_drift.latest_window_keys(db) == ["2026-W47", "2026-W45"]
    item = check_h8_drift(db, now=datetime(2026, 11, 23, 1, 5, tzinfo=UTC))
    assert item.status == "degraded"
    assert "缺档" in item.detail
    assert "2026-W46" in item.detail


# ---- 修订 1：bronze JC 十年自包含面（窗与基线同源） ----


def test_jc_face_from_payloads_splits_window_baseline_and_guards() -> None:
    """装载核心：窗/基线/窗后三分；无比分与 min(odds)≤1 跳过；命中向正确。"""
    payloads = [
        _jc_payload("2026-11-10", hg=2, ag=0),  # 窗内（W46=[08-18..11-15]）
        _jc_payload("2026-07-10", hg=0, ag=2),  # 基线（< 窗起）
        _jc_payload("2026-11-20", hg=1, ag=1),  # 窗后弃
        {
            "oddsHistory": {
                "hadList": [{"updateDate": "2026-11-11", "h": 2.2, "d": 3.5, "a": 3.4}]
            }
        },  # 无比分
        _jc_payload("2026-11-12", hg=1, ag=1),  # 覆写为坏赔率后剔除
    ]
    payloads[-1]["oddsHistory"]["hadList"][0]["h"] = 1.0
    window_from, window_end = h8_drift.week_window(2026, 46)
    win_rows, win_probs, base_rows, cov = h8_drift.jc_face_from_payloads(
        payloads, window_from=window_from, window_end=window_end
    )
    assert cov == {
        "n_bronze": 5,
        "n_had": 5,
        "n_scored": 3,
        "n_win": 1,
        "n_base": 1,
        "n_unsettled": 0,
    }
    assert len(win_rows) == 3
    assert len(base_rows) == 3
    assert len(win_probs) == 1
    home_row = next(r for r in win_rows if r.direction == "h")
    away_row = next(r for r in base_rows if r.direction == "a")
    assert home_row.hit is True  # 官方比分→命中向
    assert away_row.hit is True
    assert home_row.prob == pytest.approx(
        (1 / 2.2) / (1 / 2.2 + 1 / 3.5 + 1 / 3.4), abs=1e-9
    )  # normalized_implied(2.2,3.5,3.4)


def test_load_bronze_jc_payloads_latest_wins_and_cancel_skipped(tmp_path: Any) -> None:
    """gz 壳：append 序后行胜出；isCancel 行不进 latest。"""
    import gzip as _gzip

    path = tmp_path / "sp_history.ndjson.gz"
    lines = [
        {"sid": "s1", "payload": {"isCancel": True, "oddsHistory": {}}},
        {
            "sid": "s2",
            "payload": {"oddsHistory": {"hadList": [{"updateDate": "2026-11-10"}]}},
        },
        {
            "sid": "s2",
            "payload": {
                "oddsHistory": {"hadList": [{"updateDate": "2026-11-11"}]},
                "sectionsNo999": "1:0",
            },
        },
    ]
    with _gzip.open(path, "wt", encoding="utf-8") as fh:
        for line in lines:
            fh.write(json.dumps(line) + "\n")
    latest = h8_drift.load_bronze_jc_payloads(str(path))
    assert set(latest) == {"s2"}
    assert latest["s2"]["sectionsNo999"] == "1:0"


def test_weekly_task_bronze_missing_degrades_r1r3_not_r2(tmp_path: Path) -> None:
    """任务降落：bronze 缺席 → R1/R3 黄（成因注记=面源不可读），R2 照算。"""
    from goalx_backend import tasks

    settings = _isolated_settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    face = connect(settings.db_path)
    try:
        migrate(face)
    finally:
        face.close()
    report = tasks.h8_drift_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=datetime(2026, 11, 16, 1, 10, tzinfo=UTC),
        close_rows=_close_rows([]),
    )
    readings = report["readings"]
    assert readings[h8_drift.READING_R1]["status"] == "insufficient"
    assert "不可读" in str(readings[h8_drift.READING_R1]["note"])
    assert readings[h8_drift.READING_R2]["status"] == "insufficient"  # 空行=窗内覆盖 0
    assert report["jc_face_coverage"].get("bronze_error") == 1
    assert report["triggered"] is False


def _seed_rescan_ledger(db: sqlite3.Connection, executed: str, keys: list[str]) -> None:
    db.execute(
        """
        INSERT OR REPLACE INTO edge_observations
            (scanner, window_key, payload, created_at)
        VALUES (?, '2026-W45', ?, ?)
        """,
        (
            h8_drift.RESCAN_LEDGER_SCANNER,
            json.dumps(
                {"executed_at": executed, "window": "2026-W45", "segment_keys": keys}
            ),
            executed,
        ),
    )
    db.commit()


def test_rescan_annotation_cools_same_direction(db: sqlite3.Connection) -> None:
    """修订 2：越门键 ⊆ 90 日内重扫台账 ⇒ 注记态文案（晨检黄非红）。"""
    _seed_rescan_ledger(db, "2026-11-14T13:30:00+00:00", ["flb:p00-30", "p20-30:d"])
    note = h8_drift.rescan_annotation(
        db, ["flb:p00-30"], now=datetime(2026, 12, 1, tzinfo=UTC)
    )
    assert note is not None
    assert "慢性趋势已处置" in note


def test_rescan_annotation_new_key_stays_red(db: sqlite3.Connection) -> None:
    """新键不在台账覆盖内 ⇒ None（照常红——反向/新族不受注记庇护）。"""
    _seed_rescan_ledger(db, "2026-11-14T13:30:00+00:00", ["flb:p00-30"])
    assert (
        h8_drift.rescan_annotation(
            db, ["p20-30:d"], now=datetime(2026, 11, 20, tzinfo=UTC)
        )
        is None
    )


def test_rescan_annotation_expires_after_90_days(db: sqlite3.Connection) -> None:
    """超 90 日冷却 ⇒ None（窗滑出趋势段，注记自然结束）。"""
    _seed_rescan_ledger(db, "2026-11-14T13:30:00+00:00", ["flb:p00-30"])
    assert (
        h8_drift.rescan_annotation(
            db, ["flb:p00-30"], now=datetime(2027, 3, 1, tzinfo=UTC)
        )
        is None
    )


def test_rescan_annotation_revoked_row_ignored(db: sqlite3.Connection) -> None:
    """修订 2 撤销：人裁以同键 REPLACE 落 revoked 行 ⇒ 注记失效（照常红）。"""
    _seed_rescan_ledger(db, "2026-11-14T13:30:00+00:00", ["flb:p00-30"])
    db.execute(
        """
        INSERT OR REPLACE INTO edge_observations
            (scanner, window_key, payload, created_at)
        VALUES (?, '2026-W45', ?, '2026-11-15T00:00:00+00:00')
        """,
        (
            h8_drift.RESCAN_LEDGER_SCANNER,
            json.dumps({"revoked": True}),
        ),
    )
    db.commit()
    assert (
        h8_drift.rescan_annotation(
            db, ["flb:p00-30"], now=datetime(2026, 11, 20, tzinfo=UTC)
        )
        is None
    )


def test_rescan_annotation_future_timestamp_ignored(db: sqlite3.Connection) -> None:
    """执行时点在未来（时钟错乱行）不计入冷却——窗口只向过去看。"""
    _seed_rescan_ledger(db, "2026-12-01T00:00:00+00:00", ["flb:p00-30"])
    assert (
        h8_drift.rescan_annotation(
            db, ["flb:p00-30"], now=datetime(2026, 11, 20, tzinfo=UTC)
        )
        is None
    )


def test_rescan_annotation_bad_ledger_rows_skipped(db: sqlite3.Connection) -> None:
    """correctness F1：坏行（naive/缺键/非 dict JSON）跳过；坏 JSON 被 CHECK 拒。"""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """
            INSERT OR REPLACE INTO edge_observations
                (scanner, window_key, payload, created_at)
            VALUES (?, 'bad-json-raw', '{not json', '2026-11-14T00:00:00+00:00')
            """,
            (h8_drift.RESCAN_LEDGER_SCANNER,),
        )
    for key, payload in (
        (
            "bad-naive",
            json.dumps(
                {
                    "executed_at": "2026-11-14T13:30:00",
                    "window": "W",
                    "segment_keys": ["flb:p00-30"],
                }
            ),
        ),
        ("bad-missing", json.dumps({"executed_at": "2026-11-14T13:30:00+00:00"})),
        ("bad-shape", json.dumps("not-a-dict")),
    ):
        db.execute(
            """
            INSERT OR REPLACE INTO edge_observations
                (scanner, window_key, payload, created_at)
            VALUES (?, ?, ?, '2026-11-14T00:00:00+00:00')
            """,
            (h8_drift.RESCAN_LEDGER_SCANNER, key, payload),
        )
    db.commit()
    # 坏行后跟一行好的（naive 时戳行归一后同样在冷却内）⇒ 注记照常生效
    assert (
        h8_drift.rescan_annotation(
            db, ["flb:p00-30"], now=datetime(2026, 11, 20, tzinfo=UTC)
        )
        is not None
    )
    db.execute(
        "DELETE FROM edge_observations WHERE scanner=? AND window_key='bad-naive'",
        (h8_drift.RESCAN_LEDGER_SCANNER,),
    )
    db.commit()
    assert (
        h8_drift.rescan_annotation(
            db, ["flb:p00-30"], now=datetime(2026, 11, 20, tzinfo=UTC)
        )
        is None
    )
