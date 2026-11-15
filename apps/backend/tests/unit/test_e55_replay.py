"""E-55 战意族回放语义单测（feature-mining 票 22；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/22-e55-replay/ 的纯函数
接缝（e55_common/face_assembly/01_gate 金值常量）——prereg
19-motivation-prereg-draft.md §8 冻结值的回归钉：阈值常数（段位切分/
短休/利害/下强/密集窗）、共识门槛、供给地板、MDE 式常数、仪器数学
（softmax(log q+Zβ) 恒等式、MAP 收缩、退化读数 p=1.0）、特征块形态
（14/11/3 维与主客差）。外部 DB/语料不在单测面（真库金值=复现门
01_gate.py 的工作面）。
"""

from __future__ import annotations

import importlib.util
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "docs/plans/feature-mining-20261115/research/22-e55-replay"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    # dataclass 处理需要模块已注册进 sys.modules（否则 __module__ 查不到）
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ec = _load("e55_common")
fa = _load("face_assembly")
gate = _load("01_gate")
rep = _load("03_replay")


# —— 冻结常数钉值（§8-②/§4；改动即冻结面漂移，必须过人裁） ——


def test_frozen_threshold_constants() -> None:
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
    assert ec.M_FULL == 3
    assert ec.ALPHA_ONE_SIDED == 0.05
    assert ec.DEV_SEASONS == (
        "2017-18",
        "2018-19",
        "2019-20",
        "2020-21",
        "2021-22",
    )
    assert ec.EVAL_SEASON_MAX == "2025-26"
    # MDE₈₀=（Φ⁻¹(1−0.05/3)+Φ⁻¹(0.80)）·σ_d/√n（§3.2 冻结式）
    assert pytest.approx(2.128045, abs=1e-5) == ec.MDE80_Z_CELL
    assert pytest.approx(0.8416, abs=1e-4) == ec.MDE80_Z_POWER
    assert ec.REFIT_STEP_DAYS == 28


def test_gate_gold_values_pinned() -> None:
    """复现门金值钉（prereg §6：07 三行数/22,182；05 8.47M/64/0.987）。"""
    assert gate.GOLD_UNIVERSE_ROWS == 49_239
    assert gate.GOLD_CONTEXT_ROWS == 49_239
    assert gate.GOLD_SCHEDULE_ROWS == 98_478
    assert gate.GOLD_CROSSCHECK_BASELINE == 22_182
    assert gate.GOLD_BOOK_CLOSE_ROWS == 8_470_926
    assert gate.GOLD_INVALID_ODDS_ROWS == 64
    assert gate.GOLD_COVERAGE_MIN == 0.987


# —— 特征块操作化（§1.1） ——


def test_segment_boundaries() -> None:
    assert ec.segment_of(10, 30) == "early"  # ρ=1/3 恰界=早段（≤）
    assert ec.segment_of(11, 30) == "mid"
    assert ec.segment_of(19, 30) == "mid"
    assert ec.segment_of(20, 30) == "late"  # ρ=2/3 恰界=晚段（≥）
    assert ec.segment_of(30, 30) == "late"
    assert ec.segment_of(None, 30) is None
    assert ec.segment_of(3, 0) is None


def test_short_rest_and_offseason() -> None:
    assert ec.short_rest(3.0) == 1  # ≤3 恰界=短休
    assert ec.short_rest(3.1) == 0
    assert ec.short_rest(None) == 0  # 休赛间歇=恢复语境非断供
    assert ec.off_season_first(None) == 1
    assert ec.off_season_first(5.0) == 0


def test_no_stakes_face_value_constants() -> None:
    assert ec.no_stakes(7, 6) == 1
    assert ec.no_stakes(6, 6) == 0  # title_gap>6 严格
    assert ec.no_stakes(7, 5) == 0  # rank_from_bottom>5 严格
    assert ec.no_stakes(None, 6) is None


def test_next_strong_channels() -> None:
    assert ec.next_strong(4, None) == 1  # rank≤4 恰界
    assert ec.next_strong(5, None) == 0
    assert ec.next_strong(None, 1.0) == 1  # Elo 高档恰界（z≥+1.0）
    assert ec.next_strong(None, 0.99) == 0
    assert ec.next_strong(None, None) is None  # 两通道全缺
    assert ec.next_strong(None, None, cup_next=1) == 1  # 杯通道（敏感性臂）
    assert ec.next_strong(9, 0.1, cup_next=1) == 1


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
    assert med == (2.4, 3.4, 4.4)  # 奇数书=中位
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
    assert even == pytest.approx((2.5, 3.0, 4.0))  # 偶数书=两中位均值


def test_devig_and_shin() -> None:
    q = ec.devig_simple(2.0, 3.5, 4.0)
    assert sum(q) == pytest.approx(1.0)
    qs = ec.shin_probs(2.0, 3.5, 4.0)
    assert sum(qs) == pytest.approx(1.0)
    # 含水价上两法分派（Shin 非线性重分配≠比例归一；方向随 margin 结构）
    assert qs != pytest.approx(q)
    # 无水价（Σ1/o=1）两法恒等
    fair = (3.0, 3.0, 3.0)
    assert ec.devig_simple(*fair) == pytest.approx(ec.shin_probs(*fair))


# —— 特征块形态（14/11/3 维；主客差） ——


def test_block_w1_shape_and_diffs() -> None:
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
    assert z["seg_late"] == 0.0
    assert z["rank_diff"] == 2 - 17
    assert z["title_gap_diff"] == 5 - 20
    assert z["rank_from_bottom_diff"] == 19 - 4


def test_block_w2_shape_and_diffs() -> None:
    home = {"matches_prev_7d": 3, "matches_prev_14d": 5, "days_since_prev": 2.5}
    away = {"matches_prev_7d": 1, "matches_prev_14d": 2, "days_since_prev": None}
    z = fa.block_w2(home, away)
    assert len(z) == 11
    assert z["home_short_rest"] == 1.0
    assert z["away_short_rest"] == 0.0
    assert z["away_off_season"] == 1.0
    assert z["home_off_season"] == 0.0
    assert z["m7_diff"] == 2
    assert z["m14_diff"] == 3


def test_block_w3_hold_interaction() -> None:
    ctx = {
        "home_title_gap": 10,
        "home_rank_from_bottom": 12,
        "away_title_gap": 1,
        "away_rank_from_bottom": 2,
    }
    home = {"nextlg_opponent_rank_now": 2}
    away = {"nextlg_opponent_rank_now": 14}
    z = fa.block_w3(ctx, home, away, None, None)
    assert len(z) == 3
    assert z["hold_home"] == 1.0  # 无欲 × 下强
    assert z["hold_away"] == 0.0  # 有欲侧
    assert z["hold_diff"] == 1.0


def test_cup_next_flag() -> None:
    assert (
        fa.cup_next_flag(
            {
                "next_stage": "knockout",
                "next_cup_phase": "knockout",
                "next_days_gap": 2.0,
            }
        )
        == 1
    )
    assert (
        fa.cup_next_flag(
            {
                "next_stage": "knockout",
                "next_cup_phase": "knockout",
                "next_days_gap": 4.0,
            }
        )
        == 0
    )  # gap≤3 恰界外
    assert (
        fa.cup_next_flag(
            {"next_stage": "league", "next_cup_phase": None, "next_days_gap": 2.0}
        )
        == 0
    )
    assert (
        fa.cup_next_flag(
            {"next_stage": None, "next_cup_phase": None, "next_days_gap": None}
        )
        is None
    )


# —— 仪器数学（E-40 复刻） ——


def test_probs_identifiability() -> None:
    """θ=0 ⇒ p̂=q（识别约束下零扰动退回基线——仪器恒等式）。"""
    q = np.array([[0.5, 0.3, 0.2], [0.2, 0.3, 0.5]])
    z = np.array([[1.0, -2.0], [0.5, 0.5]])
    p = ec.probs_mat(q, z, np.zeros(4))
    assert np.allclose(p, q, atol=1e-12)
    assert np.allclose(p.sum(axis=1), 1.0)


def test_standardizer_missing_to_zero_and_frozen() -> None:
    rows = [
        {"a": 1.0, "b": None},
        {"a": 3.0, "b": 2.0},
        {"a": 5.0, "b": 4.0},
    ]
    std = ec.Standardizer.fit(rows, ("a", "b"))
    assert std.mean["a"] == pytest.approx(3.0)
    # 缺失→0（贡献置零）；非缺失标准化
    vec = std.row_vector(rows[0], ("a", "b"))
    assert vec[1] == 0.0
    assert vec[0] == pytest.approx((1.0 - 3.0) / std.sd["a"])
    # 全缺失特征退化 (0,1)
    rows_c = [{"c": None}, {"c": None}]
    std_c = ec.Standardizer.fit(rows_c, ("c",))
    assert (std_c.mean["c"], std_c.sd["c"]) == (0.0, 1.0)


def test_fit_map_recovers_planted_direction() -> None:
    """合成面上 MAP 找回植入的 log-odds 方向（仪器可检测性）。"""
    rng = np.random.RandomState(11)
    n = 4000
    q = rng.dirichlet([2.5, 1.6, 1.8], size=n)
    z = rng.randn(n, 1)
    beta_true = 0.6
    s = np.log(q)
    s[:, 0] += beta_true * z[:, 0]
    s[:, 1] += -0.5 * beta_true * z[:, 0]
    s[:, 2] += -(beta_true - 0.5 * beta_true) * z[:, 0]  # β_a=−β_h−β_d
    p = np.exp(s - s.max(axis=1, keepdims=True))
    p /= p.sum(axis=1, keepdims=True)
    u = rng.uniform(size=(n, 1))
    y = (u < p.cumsum(axis=1)).argmax(axis=1)
    theta = ec.fit_map(q, z, y, tau=0.2)
    assert theta.shape == (2,)  # F=1 → (β_h, β_d)
    assert theta[0] > 0.3  # 主胜方向找回（收缩后仍同号）


# —— 读数统计 ——


def test_paired_reading_known_values() -> None:
    d = np.array([0.1, -0.05, 0.2, 0.15, -0.1, 0.05, 0.3, -0.02, 0.08, 0.12])
    prev, new = d, np.zeros(10)
    r = ec.paired_reading(prev, new)
    mean = d.mean()
    se = d.std(ddof=1) / math.sqrt(10)
    assert r["mean"] == pytest.approx(mean)
    assert r["se"] == pytest.approx(se)
    assert r["sigma_d"] == pytest.approx(d.std(ddof=1))
    assert r["mde80"] == pytest.approx((ec.MDE80_Z_CELL + ec.MDE80_Z_POWER) * se)
    t_stat = mean / se
    from scipy import stats as sps

    assert r["p_t"] == pytest.approx(1.0 - sps.t.cdf(t_stat, 9))


def test_paired_reading_degenerate_rules() -> None:
    # SE=0（d 恒同）→ p=1.0 入族（E-32 修订 C）
    r = ec.paired_reading(np.ones(5), np.zeros(5))
    assert r["p_t"] == 1.0
    assert r["se"] == 0.0
    # n<2 → p=1.0
    r2 = ec.paired_reading(np.array([0.3]), np.array([0.1]))
    assert r2["p_t"] == 1.0
    assert r2["n"] == 1


def test_rps_reading_direction() -> None:
    y = np.array([0, 1, 2])
    sharp = np.array([[0.98, 0.01, 0.01], [0.01, 0.98, 0.01], [0.01, 0.01, 0.98]])
    flat = np.full((3, 3), 1 / 3)
    r = ec.rps_reading(ec.rps_vec(y, flat), ec.rps_vec(y, sharp))
    assert r["mean"] > 0  # 锐利概率 RPS 更低（d=flat−sharp 正）


# —— 绊线回归（correctness F6：共面装配缺陷读数前 fail-loud） ——


def _synthetic_row(i: int, z: dict[str, float | None]):
    return fa.FaceRow(
        sid=f"s{i}",
        league="英超",
        season="2017-18",
        kickoff=datetime(2017, 8, 1) + timedelta(days=i),
        stage="league",
        outcome=i % 3,
        q=(0.45, 0.28, 0.27),
        q_shin=(0.46, 0.28, 0.26),
        n_books=7,
        z=z,
    )


def test_tripwire_missing_block_fails_loud() -> None:
    """键缺失面（首跑废读形态：z 块未接线）→ RuntimeError，零读数外泄。"""
    rows = [_synthetic_row(i, {}) for i in range(40)]
    with pytest.raises(RuntimeError, match="零方差"):
        rep.run_hypothesis("W1", rows, lambda _s: None)


def test_tripwire_single_dead_feature_fails_loud() -> None:
    """升强形态：单键漏接（仅一特征恒定）同抓——任一零方差即 fail。"""
    rows = []
    for i in range(40):
        z: dict[str, float | None] = dict.fromkeys(rep.FEATS["W1"])
        z["seg_early"] = float(i % 2 == 0)
        z["seg_late"] = float(i % 2 == 1)
        z["home_title_gap"] = float(i % 7)
        z["home_rank_pre"] = 5.0  # 恒定键（漏接形态：单一特征不变动）
        rows.append(_synthetic_row(i, z))
    with pytest.raises(RuntimeError, match="home_rank_pre"):
        rep.run_hypothesis("W1", rows, lambda _s: None)
