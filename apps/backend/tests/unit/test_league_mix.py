"""U11 信号③ 联赛构成漂移周读测试（edge-deep 票 13，E-49）。

口径直证：ISO 周桶 13 周窗 vs corpus 基期（窗前全部史）的类别 PSI
（contraction.psi_categorical 同仪器，阈 0.25 严格 >）；JC 宇宙=
match_codes(jingcai) ∩ CorpusScope 15 联赛（fixtures 属主查询）。
红线：只落 observations（scanner='league-mix'），永不写 findings。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.fixtures import Tier
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import league_mix

NOW = datetime(2026, 11, 16, 1, 5, tzinfo=UTC)


def seed_jc_fixture(
    db: sqlite3.Connection,
    *,
    league: str,
    kickoff_utc: str,
    index: int,
    jc: bool = True,
) -> int:
    """一场竞彩 fixture（jc=False 模拟非竞彩场——不入 JC 宇宙）。"""
    comp = fx_store.upsert_competition(db, league, tier=Tier.TIER1)
    home = fx_store.upsert_team(db, f"{league}主{index}")
    away = fx_store.upsert_team(db, f"{league}客{index}")
    fid = fx_store.upsert_fixture(db, comp, kickoff_utc, home, away)
    if jc:
        db.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
            " VALUES (?, 'jingcai', ?, ?)",
            (fid, kickoff_utc[:10], f"jc{index}"),
        )
    db.commit()
    return fid


def _kickoff(month_day: str, hour: int = 20) -> str:
    """北京时间 20:00 开球 → UTC 12:00（ISO 2026-08/11 周内日子）。"""
    naive = datetime.fromisoformat(f"2026-{month_day}T{hour}:00:00")
    return naive.replace(tzinfo=fx_store.CST).astimezone(UTC).isoformat()


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(league_mix, "MIN_N", 5)


def _seed_stable(db: sqlite3.Connection) -> None:
    """基期+窗同构成：英超 6/西甲 4（基期 2026-05、窗 2026-09..11）。"""
    for i in range(6):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i + 1}"), index=i
        )
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"09-1{i + 1}"), index=100 + i
        )
    for i in range(4):
        seed_jc_fixture(
            db, league="西甲", kickoff_utc=_kickoff(f"05-2{i}"), index=10 + i
        )
        seed_jc_fixture(
            db, league="西甲", kickoff_utc=_kickoff(f"10-2{i}"), index=110 + i
        )


# ---- 冻结常量 ----


def test_frozen_constants() -> None:
    assert league_mix.SCANNER == "league-mix"
    assert league_mix.WINDOW_WEEKS == 13
    assert league_mix.MIN_N == 100
    assert league_mix.PSI_THRESHOLD == 0.25  # contraction 四信号族同阈
    assert len(league_mix.SCOPE_LEAGUES) == 15


def test_window_bounds_13_iso_weeks_ending_reading_week() -> None:
    """窗=读数周 W46 往回 13 个 ISO 周：[2026-08-17 周一, 2026-11-16 周一)（北京）。

    界串=UTC（corr-F1）：北京周一 00:00 = UTC 前日 16:00——与恒 +00:00 的
    kickoff_utc 字典序可比。
    """
    window = league_mix.mix_window(2026, 46)
    assert window["from"] == "2026-08-16T16:00:00+00:00"
    assert window["to"] == "2026-11-15T16:00:00+00:00"  # 半开（下周周一 00:00 北京）
    assert window["weeks"] == 13


def test_window_utc_bounds_keep_beijing_monday_early_kickoffs(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """corr-F1 周窗时区错档回归：北京周一凌晨场不被两端挤出/混入。

    旧病：界串产 +08:00、kickoff_utc 恒 +00:00，字典序比较把窗两端各后移
    8 小时——北京周一 02:00（from 端）被错档出窗、次周一 02:00（to 端）
    反入窗。修后：前者入窗（桶进 W35）、后者不入。
    """
    for i in range(5):  # 基期地板（small_floor=5）
        seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff(f"05-1{i}"), index=i)
    # from 端探针：北京 2026-08-17（W35 周一）02:00 = UTC 08-16T18:00
    early_monday = (
        datetime.fromisoformat("2026-08-17T02:00:00")
        .replace(tzinfo=fx_store.CST)
        .astimezone(UTC)
        .isoformat()
    )
    seed_jc_fixture(db, league="英超", kickoff_utc=early_monday, index=40)
    # to 端探针：北京 2026-11-16（次周一）02:00 = UTC 11-15T18:00（>to）
    next_monday_early = (
        datetime.fromisoformat("2026-11-16T02:00:00")
        .replace(tzinfo=fx_store.CST)
        .astimezone(UTC)
        .isoformat()
    )
    seed_jc_fixture(db, league="英超", kickoff_utc=next_monday_early, index=41)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["coverage"]["n_window"] == 1  # 周一凌晨场入窗、次周一凌晨场不入
    assert report["coverage"]["n_baseline"] == 5
    buckets = report["weekly_buckets"]
    assert set(buckets) <= {f"2026-W{w:02d}" for w in range(34, 47)}
    assert "2026-W34" in buckets  # 周一凌晨场按北京墙钟归 W34 桶（W46−12 周）


# ---- 周读 ----


def test_stable_composition_is_ok(db: sqlite3.Connection, small_floor: None) -> None:
    """基期/窗同构成 → PSI≈0 绿；weekly_buckets 按 ISO 周桶计数。"""
    _seed_stable(db)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["window_key"] == "2026-W46"
    assert report["status"] == league_mix.STATUS_OK
    assert report["coverage"]["n_window"] == 10  # 英超 6 + 西甲 4（窗内）
    assert report["coverage"]["n_baseline"] == 10
    assert report["psi"] == pytest.approx(0.0, abs=1e-9)
    assert report["crossed"] is False
    # ISO 周桶：窗内 20 场全入桶、周键 ∈ [W34, W46]
    buckets = report["weekly_buckets"]
    assert sum(sum(week.values()) for week in buckets.values()) == 10
    assert set(buckets) <= {f"2026-W{w:02d}" for w in range(34, 47)}


def test_composition_shift_fires_drift(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """窗内构成大搬（全换挪超）→ 类别 PSI 越阈=drift；top_movers 点名。"""
    for i in range(6):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i + 1}"), index=i
        )
    for i in range(8):
        seed_jc_fixture(
            db, league="挪超", kickoff_utc=_kickoff(f"09-1{i + 1}"), index=50 + i
        )
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["status"] == league_mix.STATUS_DRIFT
    assert report["crossed"] is True
    movers = report["top_movers"]
    assert movers[0]["competition"] in {"英超", "挪超"}
    assert movers[0]["delta_win_minus_base"] != 0


def test_insufficient_below_floor(db: sqlite3.Connection, small_floor: None) -> None:
    """窗内 n<地板 → insufficient 不判门（比赛周间歇勿虚警）。"""
    for i in range(4):  # 4 < 5
        seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff(f"09-1{i}"), index=i)
    for i in range(10):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i}"), index=20 + i
        )
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["status"] == league_mix.STATUS_INSUFFICIENT
    assert "供给不足" in str(report["note"])


def test_baseline_floor_also_gates(db: sqlite3.Connection, small_floor: None) -> None:
    """基期 n<地板（面初生）→ insufficient（位移无锚可依）。"""
    for i in range(6):
        seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff(f"09-1{i}"), index=i)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["status"] == league_mix.STATUS_INSUFFICIENT


def test_jc_universe_and_scope_filters(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """非竞彩场（无 match_codes）与 CorpusScope 外联赛（如巴甲）不入分母。"""
    for i in range(6):
        seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff(f"09-1{i}"), index=i)
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i}"), index=30 + i
        )
    seed_jc_fixture(
        db, league="英超", kickoff_utc=_kickoff("09-21"), index=99, jc=False
    )  # 非竞彩
    seed_jc_fixture(
        db, league="巴甲", kickoff_utc=_kickoff("09-22"), index=98
    )  # scope 外
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["coverage"]["n_window"] == 6
    assert report["coverage"]["n_baseline"] == 6
    assert "巴甲" not in json.dumps(report["weekly_buckets"])


def test_land_week_observation_only_and_idempotent(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """留痕：observations 同周 REPLACE；越门也不落 findings（红线）。"""
    for i in range(6):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i + 1}"), index=i
        )
    for i in range(8):
        seed_jc_fixture(
            db, league="挪超", kickoff_utc=_kickoff(f"09-1{i + 1}"), index=50 + i
        )
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["status"] == league_mix.STATUS_DRIFT
    league_mix.land_week(db, report)
    league_mix.land_week(db, report)  # 幂等 REPLACE
    rows = db.execute(
        "SELECT COUNT(*) FROM edge_observations WHERE scanner='league-mix'"
    ).fetchone()
    assert rows[0] == 1
    assert db.execute("SELECT COUNT(*) FROM edge_findings").fetchone()[0] == 0


def test_latest_face_and_window_keys(db: sqlite3.Connection, small_floor: None) -> None:
    """读面：最新周键行（晨检消费）；无行 None。"""
    assert league_mix.latest_league_mix_face(db) is None
    _seed_stable(db)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    league_mix.land_week(db, report)
    face = league_mix.latest_league_mix_face(db)
    assert face is not None
    assert face["window_key"] == "2026-W46"
    assert face["created_at"]
    assert league_mix.latest_window_keys(db) == ["2026-W46"]


def test_recent_weeks_are_bucketed_not_merged(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """周桶分立：窗内两批不同周的开球各归各周（按 ISO 周桶口径）。"""
    for i in range(6):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i + 1}"), index=i
        )
    seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff("09-15"), index=200)
    seed_jc_fixture(db, league="英超", kickoff_utc=_kickoff("11-10"), index=201)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    buckets = report["weekly_buckets"]
    assert sum(sum(week.values()) for week in buckets.values()) == 2  # 两个 ISO 周


def test_connect_migrate_roundtrip() -> None:
    """模块导入无副作用（冒烟同族契约）。"""
    conn = connect(":memory:")
    try:
        migrate(conn)
        assert conn.execute("SELECT COUNT(*) FROM edge_observations").fetchone()
    finally:
        conn.close()


def test_window_excludes_post_window_fixtures(
    db: sqlite3.Connection, small_floor: None
) -> None:
    """窗后开球（> 读数周周日）不入窗（未来场不进分母）。"""
    for i in range(6):
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"05-1{i + 1}"), index=i
        )
        seed_jc_fixture(
            db, league="英超", kickoff_utc=_kickoff(f"10-2{i}"), index=60 + i
        )
    # 窗后：11-17（W47 周二）
    naive = datetime.fromisoformat("2026-11-17T20:00:00")
    kickoff = naive.replace(tzinfo=fx_store.CST).astimezone(UTC).isoformat()
    seed_jc_fixture(db, league="挪超", kickoff_utc=kickoff, index=300)
    report = league_mix.compute_league_mix_week(db, 2026, 46)
    assert report["coverage"]["n_window"] == 6
    assert report["coverage"]["n_baseline"] == 6
