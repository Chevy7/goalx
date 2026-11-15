"""E-58 战意二次解剖单测（feature-mining 票 25；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/25-e58-dissect/ 的纯函数
接缝（e58_common/face_assembly/b_arm_face/01_gate 金值常量）——prereg-25
（research/25-e55-second-dissection-prereg.md）+ 首读 19-motivation §8 冻结
值的回归钉：A 臂阈值常数（=首读逐字）、开盘锚供给常量、B 臂块形态
（利害指数/欧战带/交互/分钟窗）、MDE 族 z 常数、仪器数学恒等式、退化
读数 p=1.0。外部 DB/语料不在单测面（真库金值=复现门 01_gate.py 的工作面）。
"""

from __future__ import annotations

import importlib.util
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = (
    _REPO / "docs" / "plans" / "feature-mining-20261115" / "research" / "25-e58-dissect"
)
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    # dataclass 处理需要模块已注册进 sys.modules（否则 __module__ 找不到）
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ec = _load("e58_common")
fa = _load("face_assembly")
bf = _load("b_arm_face")
gate = _load("01_gate")


# —— 冻结常数钉值（A 臂=首读逐字；E-58 增量=prereg-25 §1/§2） ——


def test_frozen_threshold_constants_arm_a_verbatim() -> None:
    """A 臂阈值=首读 19-motivation §8 逐字（只换锚——改动即冻结面漂移）。"""
    assert ec.TAU_GRID == (0.05, 0.10, 0.20)
    assert pytest.approx(1 / 3) == ec.RHO_EARLY
    assert pytest.approx(2 / 3) == ec.RHO_LATE
    assert ec.SHORT_REST_DAYS == 3.0
    assert ec.NO_STAKES_TITLE_GAP == 6
    assert ec.NO_STAKES_RANK_FROM_BOTTOM == 5
    assert ec.NEXT_STRONG_RANK_MAX == 4
    assert ec.NEXT_STRONG_ELO_Z == 1.0
    assert ec.CONSENSUS_MIN_BOOKS == 5
    assert ec.SUPPLY_N_FLOOR == 200
    assert ec.M_FULL_A == 3
    assert ec.M_FULL_B == 5
    assert ec.ALPHA_ONE_SIDED == 0.05
    assert ec.DEV_SEASONS == (
        "2017-18",
        "2018-19",
        "2019-20",
        "2020-21",
        "2021-22",
    )
    assert ec.EVAL_SEASON_MAX == "2025-26"
    assert ec.REFIT_STEP_DAYS == 28
    # top-8 书集=票 05 验收面常量（close_alignment.TOP8_BOOK_NAMES）逐字同集
    from goalx_backend.data.close_alignment import TOP8_BOOK_NAMES as CA_TOP8

    assert ec.TOP8_BOOK_NAMES == CA_TOP8


def test_frozen_constants_arm_b() -> None:
    """B 臂=E-58 新变量面冻结常数（prereg-25 §2 + 备案推荐值）。"""
    assert ec.EURO_RANK_MAX == 5
    assert ec.MINUTES_WINDOWS == (7, 14, 21)
    assert ec.MINUTES_MAIN_WINDOW == 21
    assert ec.DENSITY_INTERACT_WINDOWS == (7, 14)
    assert ec.ASOF_CUTOFF_HOURS == 12
    assert ec.FULL_XI_SIZE == 11
    # MDE₈₀ 族 z：A=Φ⁻¹(1−0.05/3)≈2.128、B=Φ⁻¹(1−0.05/5)≈2.326（§3.2 冻结式）
    assert pytest.approx(2.128045, abs=1e-5) == ec.MDE80_Z_CELL_A
    assert pytest.approx(2.326348, abs=1e-5) == ec.MDE80_Z_CELL_B
    assert pytest.approx(0.8416, abs=1e-4) == ec.MDE80_Z_POWER
    # σ_d 参照带=E-55 实测（W3/W2 主臂；prereg §3 复用）
    assert pytest.approx(0.014922, abs=1e-6) == ec.E55_SIGMA_D_BAND[0]
    assert pytest.approx(0.037843, abs=1e-6) == ec.E55_SIGMA_D_BAND[1]


def test_gate_gold_values_pinned() -> None:
    """复现门金值钉（E-55 同款四道+B2 供给链）。"""
    assert gate.GOLD_UNIVERSE_ROWS == 49_239
    assert gate.GOLD_CONTEXT_ROWS == 49_239
    assert gate.GOLD_SCHEDULE_ROWS == 98_478
    assert gate.GOLD_CROSSCHECK_BASELINE == 22_182
    assert gate.GOLD_BOOK_CLOSE_ROWS == 8_470_926
    assert gate.GOLD_INVALID_ODDS_ROWS == 64
    assert gate.GOLD_COVERAGE_MIN == 0.987
    assert gate.GOLD_SNAPSHOT_COUNTS == {
        "player_valuations": 656_301,
        "appearances": 1_894_350,
        "games": 88_958,
        "game_lineups": 3_179_016,
    }
    assert gate.GOLD_BRIDGE_LINKS == 12_343
    assert gate.GOLD_BRIDGE_QUEUE == 5_423
    assert gate.GOLD_BRIDGE_ANCHOR_FIXTURES == 22_476


# —— A 臂特征块（首读逐字——只换锚不改块） ——


def test_arm_a_blocks_unchanged() -> None:
    ctx = {
        "round_index": 3,
        "rounds_in_group": 30,
        "home_rank_pre": 2,
        "home_title_gap": 5,
        "home_bottom_gap": 30,
        "home_rank_from_bottom": 19,
        "away_rank_pre": 17,
        "away_title_gap": 20,
        "away_bottom_gap": 12,
        "away_rank_from_bottom": 4,
    }
    z = fa.block_w1(ctx)
    assert len(z) == 14
    assert z["seg_early"] == 1.0
    assert z["rank_diff"] == 2 - 17
    home = {"matches_prev_7d": 3, "matches_prev_14d": 5, "days_since_prev": 2.5}
    away = {"matches_prev_7d": 1, "matches_prev_14d": 2, "days_since_prev": None}
    z2 = fa.block_w2(home, away)
    assert len(z2) == 11
    assert z2["m7_diff"] == 2
    assert z2["home_short_rest"] == 1.0
    assert z2["away_off_season"] == 1.0
    ctx3 = {
        "home_title_gap": 10,
        "home_rank_from_bottom": 12,
        "away_title_gap": 1,
        "away_rank_from_bottom": 2,
    }
    h3 = {"nextlg_opponent_rank_now": 2}
    a3 = {"nextlg_opponent_rank_now": 14}
    z3 = fa.block_w3(ctx3, h3, a3, None, None)
    assert z3 == {"hold_home": 1.0, "hold_away": 0.0, "hold_diff": 1.0}


# —— B 臂特征块（prereg-25 §2 新变量面） ——


def test_stakes_index_continuous() -> None:
    # 连续利害=max(−title_gap, −rank_from_bottom)（首读常数块两轴的连续化）
    assert ec.stakes_index(0, 18) == 0.0  # 榜首（title_gap=0 → −0=0）
    assert ec.stakes_index(20, 1) == -1.0  # 副班长（rank_from_bottom=1 → −1）
    assert ec.stakes_index(10, 12) == -10.0  # 双无欲=两端都远（max(−10,−12)）
    assert ec.stakes_index(3, 12) == -3.0  # 争冠带
    assert ec.stakes_index(None, 12) is None
    assert ec.stakes_index(3, None) is None


def test_euro_band() -> None:
    assert ec.euro_band(1) == 1.0
    assert ec.euro_band(5) == 1.0  # ≤5 恰界=带内
    assert ec.euro_band(6) == 0.0
    assert ec.euro_band(None) is None


def test_block_b1_shape() -> None:
    ctx = {
        "home_rank_pre": 4,
        "home_title_gap": 2,
        "home_rank_from_bottom": 17,
        "away_rank_pre": 9,
        "away_title_gap": 15,
        "away_rank_from_bottom": 8,
    }
    z = ec.block_b1(ctx)
    assert set(z) == {
        "stakes_home",
        "stakes_away",
        "stakes_diff",
        "euro_band_home",
        "euro_band_away",
        "euro_band_diff",
        "eurox_home",
        "eurox_away",
        "eurox_diff",
    }
    assert z["stakes_home"] == -2.0  # max(−2, −17)
    assert z["stakes_away"] == -8.0  # max(−15, −8)
    assert z["stakes_diff"] == 6.0
    assert z["euro_band_home"] == 1.0
    assert z["euro_band_away"] == 0.0
    assert z["eurox_home"] == -2.0  # 1.0×(−2)
    assert z["eurox_away"] == 0.0  # 0.0×(−8)（带外主效应=0）
    assert z["eurox_diff"] == -2.0


def test_block_b3_interaction_only() -> None:
    ctx = {
        "home_title_gap": 2,
        "home_rank_from_bottom": 17,
        "away_title_gap": 15,
        "away_rank_from_bottom": 8,
    }
    home = {"matches_prev_7d": 3, "matches_prev_14d": 5}
    away = {"matches_prev_7d": 1, "matches_prev_14d": 2}
    z = ec.block_b3(ctx, home, away)
    assert z["sxm7_home"] == -2.0 * 3
    assert z["sxm7_away"] == -8.0 * 1
    assert z["sxm7_diff"] == (-2.0 * 3) - (-8.0 * 1)
    assert z["sxm14_home"] == -2.0 * 5
    # 密集度缺（None）→ 交互诚实缺
    home2 = {"matches_prev_7d": None, "matches_prev_14d": 5}
    z2 = ec.block_b3(ctx, home2, away)
    assert z2["sxm7_home"] is None
    assert z2["sxm7_diff"] is None


def test_block_b4_elo_interaction() -> None:
    ctx = {
        "home_title_gap": 2,
        "home_rank_from_bottom": 17,
        "away_title_gap": 15,
        "away_rank_from_bottom": 8,
    }
    home = {"elo_now": 1600.0}
    away = {"elo_now": 1500.0}
    z = ec.block_b4(ctx, home, away)
    assert z["elo_diff"] == 100.0
    assert z["sxelo_home"] == -2.0 * 100.0
    assert z["sxelo_away"] == -8.0 * 100.0
    assert z["sxelo_diff"] == 6.0 * 100.0  # stakes_diff=(−2)−(−8)=6
    # Elo 缺一侧 → 全块诚实缺
    z2 = ec.block_b4(ctx, {"elo_now": None}, away)
    assert z2["elo_diff"] is None
    assert z2["sxelo_home"] is None


def test_block_b5_next_strength_continuous() -> None:
    home = {"nextlg_opponent_elo_now": 1680.5, "nextlg_opponent_rank_now": 3}
    away = {"nextlg_opponent_elo_now": 1450.0, "nextlg_opponent_rank_now": 12}
    z = ec.block_b5(home, away)
    assert len(z) == 6
    assert z["nstr_elo_diff"] == 230.5
    assert z["nstr_rank_diff"] == 3 - 12
    away2 = {"nextlg_opponent_elo_now": 1450.0, "nextlg_opponent_rank_now": None}
    z2 = ec.block_b5(home, away2)
    assert z2["nstr_rank_diff"] is None
    assert z2["nstr_elo_diff"] == 230.5  # Elo 通道不受 rank 幻影影响


def test_block_b2_windows() -> None:
    blocks = ec.block_b2(
        {7: 700.0, 14: 1300.0, 21: 2000.0}, {7: 600.0, 14: 1200.0, 21: 1900.0}
    )
    assert set(blocks) == {"min7", "min14", "min21"}
    assert blocks["min21"] == {
        "min21_home": 2000.0,
        "min21_away": 1900.0,
        "min21_diff": 100.0,
    }
    # 零链接侧=None 诚实缺（diff=None）
    blocks2 = ec.block_b2(
        {7: None, 14: None, 21: None}, {7: 600.0, 14: 1200.0, 21: 1900.0}
    )
    assert blocks2["min21"]["min21_home"] is None
    assert blocks2["min21"]["min21_diff"] is None


# —— B2 分钟供给链（MinutesStore 前缀和+as-of 折叠） ——


def test_minutes_store_window_sums() -> None:
    d = lambda y, m, dd: datetime(y, m, dd).date().toordinal()  # noqa: E731
    rows = [
        (101, d(2025, 1, 1), 90.0),
        (101, d(2025, 1, 5), 90.0),
        (101, d(2025, 1, 30), 45.0),
        (202, d(2025, 1, 2), 90.0),
    ]
    store = bf.MinutesStore(rows)
    # 窗 [D−7, D)：D=1/6 → 含 1/1、1/5 两天（1/5 恰界 hi=开）
    assert store.window_minutes(101, d(2025, 1, 6) - 7, d(2025, 1, 6)) == 180.0
    # 窗 [D−21, D)：D=1/6 → 1/1+1/5（1/30 排除）
    assert store.window_minutes(101, d(2025, 1, 6) - 21, d(2025, 1, 6)) == 180.0
    # D=1/31 → 21 日窗 [1/10, 1/31) 只含 1/30
    assert store.window_minutes(101, d(2025, 1, 31) - 21, d(2025, 1, 31)) == 45.0
    # 无出场球员=0；未链接球员=0
    assert store.window_minutes(999, 0, 10**6) == 0.0
    assert store.window_minutes(202, 0, 10**6) == 90.0


def test_asof_cutoff_date() -> None:
    ko = datetime(2025, 3, 15, 2, 0)  # 北京 naive 墙钟
    assert bf.asof_cutoff_date(ko) == datetime(2025, 3, 14, 14, 0).date().toordinal()
    # 恰界 12h：12:00 开球 → 00:00 当日（12h 线落在开球日 0 点）
    assert (
        bf.asof_cutoff_date(datetime(2025, 3, 15, 12, 0))
        == datetime(2025, 3, 15).date().toordinal()
    )
    assert (
        bf.asof_cutoff_date(datetime(2025, 3, 15, 11, 59))
        == datetime(2025, 3, 14).date().toordinal()
    )


# —— 共识锚（开盘/收盘共用中位+去水） ——


def test_consensus_median_and_gate() -> None:
    assert ec.consensus_odds([(2.0, 3.0, 4.0)] * 4) is None  # <5 书
    med = ec.consensus_odds(
        [
            (2.0, 3.0, 4.0),
            (2.2, 3.2, 4.2),
            (2.4, 3.4, 4.4),
            (2.6, 3.6, 4.6),
            (2.8, 3.8, 4.8),
        ]
    )
    assert med == (2.4, 3.4, 4.4)
    even = ec.consensus_odds(
        [
            (2.0, 3.0, 4.0),
            (2.2, 3.0, 4.0),
            (2.4, 3.0, 4.0),
            (2.6, 3.0, 4.0),
            (2.8, 3.0, 4.0),
            (3.0, 3.0, 4.0),
        ]
    )
    assert even == pytest.approx((2.5, 3.0, 4.0))


def test_devig_and_shin() -> None:
    q = ec.devig_simple(2.0, 3.5, 4.0)
    assert sum(q) == pytest.approx(1.0)
    qs = ec.shin_probs(2.0, 3.5, 4.0)
    assert sum(qs) == pytest.approx(1.0)
    assert qs != pytest.approx(q)
    fair = (3.0, 3.0, 3.0)
    assert ec.devig_simple(*fair) == pytest.approx(ec.shin_probs(*fair))


# —— 仪器数学（E-40 复刻=E-55 逐字） ——


def test_probs_identifiability() -> None:
    q = np.array([[0.5, 0.3, 0.2], [0.2, 0.3, 0.5]])
    z = np.array([[1.0, -2.0], [0.5, 0.5]])
    p = ec.probs_mat(q, z, np.zeros(4))
    assert np.allclose(p, q, atol=1e-12)
    assert np.allclose(p.sum(axis=1), 1.0)


def test_standardizer_missing_to_zero() -> None:
    rows = [{"a": 1.0, "b": None}, {"a": 3.0, "b": 2.0}, {"a": 5.0, "b": 4.0}]
    std = ec.Standardizer.fit(rows, ("a", "b"))
    vec = std.row_vector(rows[0], ("a", "b"))
    assert vec[1] == 0.0
    assert vec[0] == pytest.approx((1.0 - 3.0) / std.sd["a"])


def test_fit_map_recovers_planted_direction() -> None:
    rng = np.random.RandomState(11)
    n = 4000
    q = rng.dirichlet([2.5, 1.6, 1.8], size=n)
    z = rng.randn(n, 1)
    beta_true = 0.6
    s = np.log(q)
    s[:, 0] += beta_true * z[:, 0]
    s[:, 1] += -0.5 * beta_true * z[:, 0]
    s[:, 2] += -(beta_true - 0.5 * beta_true) * z[:, 0]
    p = np.exp(s - s.max(axis=1, keepdims=True))
    p /= p.sum(axis=1, keepdims=True)
    u = rng.uniform(size=(n, 1))
    y = (u < p.cumsum(axis=1)).argmax(axis=1)
    theta = ec.fit_map(q, z, y, tau=0.2)
    assert theta.shape == (2,)
    assert theta[0] > 0.3


# —— 读数统计（族 MDE z 分臂） ——


def test_paired_reading_known_values_and_family_z() -> None:
    d = np.array([0.1, -0.05, 0.2, 0.15, -0.1, 0.05, 0.3, -0.02, 0.08, 0.12])
    r = ec.paired_reading(d, np.zeros(10), mde_z_cell=ec.MDE80_Z_CELL_B)
    se = d.std(ddof=1) / math.sqrt(10)
    assert r["mean"] == pytest.approx(d.mean())
    assert r["sigma_d"] == pytest.approx(d.std(ddof=1))
    assert r["mde80"] == pytest.approx((ec.MDE80_Z_CELL_B + ec.MDE80_Z_POWER) * se)
    # 缺省=A 臂族 z
    r_a = ec.paired_reading(d, np.zeros(10))
    assert r_a["mde80"] == pytest.approx((ec.MDE80_Z_CELL_A + ec.MDE80_Z_POWER) * se)


def test_paired_reading_degenerate_rules() -> None:
    r = ec.paired_reading(np.ones(5), np.zeros(5))
    assert r["p_t"] == 1.0
    assert r["se"] == 0.0
    r2 = ec.paired_reading(np.array([0.3]), np.array([0.1]))
    assert r2["p_t"] == 1.0
    assert r2["n"] == 1


def test_rps_reading_direction() -> None:
    y = np.array([0, 1, 2])
    sharp = np.array([[0.98, 0.01, 0.01], [0.01, 0.98, 0.01], [0.01, 0.01, 0.98]])
    flat = np.full((3, 3), 1 / 3)
    r_sharp = ec.rps_reading(ec.rps_vec(y, flat), ec.rps_vec(y, sharp))
    assert r_sharp["mean"] > 0  # 锐化 vs 平铺=改善（d=prev−new 正向）
