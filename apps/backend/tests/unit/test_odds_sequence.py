"""E-56 赔率序列特征族核心件（fm 票 23）：prereg-20 §1 口径的金值直证。

- 去水（HK 水位/三向简单归一）与 #31 恒等式内检；
- 中位轨道/窗界锚（含等于）/窗内 TV/转折/斜率/密度质心——合成轨道金值；
- 结算四口径（1x2 三向、AH/OU 二值 push、hhad 让球三向、ttg 8 档带）；
- E-40 仪器（softmax Σβ=0/logistic MAP、τ 收缩、配对读数 t/DM、RPS、BH）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats as sps

from goalx_backend.evaluation import odds_sequence as osq

# ---- 冻结常量（prereg-20 §1/§4 逐字） ----


def test_prereg_frozen_constants() -> None:
    """锚点窗界/τ 网格/MDE80 倍数/线阶=prereg §1.1-§1.3 与 §3.2 钉值。"""
    assert osq.ANCHOR_BOUNDARIES_MS == (
        -10 * 86_400_000,
        -3 * 86_400_000,
        -86_400_000,
        0,
    )
    assert osq.WINDOWS_MS == (
        (-10 * 86_400_000, -3 * 86_400_000),
        (-3 * 86_400_000, -86_400_000),
        (-86_400_000, 0),
    )
    assert osq.TAU_GRID == (0.05, 0.10, 0.20)
    assert osq.REFIT_STEP_DAYS == 28
    assert pytest.approx(2.802) == osq.MDE80_K
    assert osq.LINE_STEP == 0.25


# ---- 去水与恒等式内检 ----


def test_devig2_hk_golden() -> None:
    """HK 水位 p=1/(1+w) 后归一（F1 朝向更正 2026-11-15）：低水位=热门侧高概率。"""
    assert osq.devig2_hk(1.0, 1.0) == (0.5, 0.5)
    assert osq.devig2_hk(0.75, 0.75) == (0.5, 0.5)
    # (0.5,1.0)：主 1/1.5、客 1/2.0 → 归一 4/7、3/7（原 w/(1+w) 反转值 0.4/0.6 作废）
    assert osq.devig2_hk(0.5, 1.0) == pytest.approx((4.0 / 7.0, 3.0 / 7.0))
    # 朝向钉死：热门（低水位）侧概率>0.5——反转实现在此必红
    assert osq.devig2_hk(0.7, 1.05)[0] > 0.5
    assert osq.devig2_hk(1.05, 0.7)[0] < 0.5


def test_devig3_golden() -> None:
    """三向简单归一：等价 1/2,1/4,1/4 → 0.5/0.25/0.25 且 Σπ≡1。"""
    assert osq.devig3(2.0, 4.0, 4.0) == pytest.approx((0.5, 0.25, 0.25))
    assert math.fsum(osq.devig3(2.05, 3.4, 3.9)) == pytest.approx(1.0)


def test_sum_pi_violations_and_tv_steps_identity() -> None:
    """#31 内检：Σπ 违例如实计；TV/0.125 为整（半阶点合法、网格外=违例）。"""
    rows = [osq.devig3(2.0, 4.0, 4.0), (0.5, 0.2, 0.2)]
    assert osq.sum_pi_violations(rows) == 1
    on_grid = [(0, 1.0), (86_400_000, 1.25), (2 * 86_400_000, 1.0)]
    assert osq.tv_line_steps_identity(on_grid)
    half_step = [(0, 1.0), (86_400_000, 1.375)]  # 偶数书中位半阶点（合法）
    assert osq.tv_line_steps_identity(half_step)
    off_grid = [(0, 1.0), (86_400_000, 1.3)]  # 网格外（如误用均值聚合）
    assert not osq.tv_line_steps_identity(off_grid)


# ---- 中位轨道/锚/形态块 ----


def test_build_median_track_golden() -> None:
    """逐书阶梯→跨书中位：单书=自身；双书偶数中位=均值；书商阶梯保持。"""
    events = [
        (300, "A", 0.75),
        (100, "A", 0.5),
        (200, "B", 0.25),
    ]
    assert osq.build_median_track(events) == [
        (100, 0.5),
        (200, 0.375),
        (300, 0.5),
    ]


def test_anchor_value_boundary_inclusive() -> None:
    """窗界锚=边界时刻前最后观测（含等于）；全晚 → None。"""
    points = [(100, 1.0), (200, 1.25), (300, 1.0)]
    assert osq.anchor_value(points, 200) == 1.25  # 含等于
    assert osq.anchor_value(points, 199) == 1.0
    assert osq.anchor_value(points, 99) is None


def test_window_series_tv_and_turns() -> None:
    """窗内序列=入窗锚+窗内点；TV=Σ|Δ|；转折=相邻非零段变号。"""
    points = [(0, 1.0), (50, 1.25), (150, 1.0), (250, 1.25)]
    series = osq.window_series(points, 100, 300)
    assert series == [1.25, 1.0, 1.25]  # 入窗锚 t=50 + (100,300] 两点
    assert osq.total_variation(series) == pytest.approx(0.5)
    assert osq.turn_count(series) == 1
    assert osq.total_variation([1.0, 1.25, 1.0, 1.25]) == pytest.approx(0.75)
    assert osq.turn_count([1.0, 1.25, 1.0, 1.25]) == 2
    assert osq.total_variation([1.0]) == 0.0


def test_slopes_from_anchors_golden_and_degrade() -> None:
    """多锚斜率=相邻锚差/固定段宽（7d/2d/1d）；早锚缺 → 首段 None。"""
    day = 86_400_000
    kickoff = 10 * day
    points = [
        (0, 1.0),  # ≤ T−10d
        (kickoff - 3 * day, 1.25),  # ≤ T−72h
        (kickoff - day, 1.0),  # ≤ T−24h
        (kickoff, 0.75),  # 收盘（含等于）
    ]
    assert osq.slopes_from_anchors(points, kickoff) == pytest.approx(
        (0.25 / 7.0, -0.25 / 2.0, -0.25 / 1.0)
    )
    late_only = [(kickoff - day, 1.0), (kickoff, 0.75)]
    slopes = osq.slopes_from_anchors(late_only, kickoff)
    assert slopes[0] is None
    assert slopes[1] is None
    assert slopes[2] == pytest.approx(-0.25)


def test_density_features_golden() -> None:
    """质心=均值、IQR=p75−p25（经验分位索引 int(q·(n−1))）；n<4 → IQR None。"""
    centroid, iqr = osq.density_features([-10.0, -5.0, -2.0, -1.0])
    assert centroid == pytest.approx(-4.5)
    assert iqr == pytest.approx(8.0)  # q25=−10、q75=−2
    c2, i2 = osq.density_features([-3.0, -1.0])
    assert c2 == pytest.approx(-2.0)
    assert i2 is None
    assert osq.density_features([]) == (None, None)


# ---- 结算四口径 ----


def test_settlement_goldens() -> None:
    """1x2/AH（主让为正）/OU/hhad（主让为负）/ttg——prereg §1.3 结算口径。"""
    assert (osq.outcome_1x2(2, 1), osq.outcome_1x2(1, 1), osq.outcome_1x2(0, 1)) == (
        0,
        1,
        2,
    )
    # AH：margin−line>0 主队覆盖；整数线一球=push
    assert osq.settle_binary(1, 0.5) == 1
    assert osq.settle_binary(0, 0.5) == 0
    assert osq.settle_binary(1, 1.0) is None  # push（让一球赢一球）
    assert osq.settle_binary(0, -0.5) == 1  # 受让半球平局即覆盖
    # OU：total−line
    assert osq.settle_binary(3, 2.5) == 1
    assert osq.settle_binary(2, 2.5) == 0
    assert osq.settle_binary(3, 3.0) is None  # push
    # hhad：JC 线主让为负（−1=让一球）：赢一球=平、赢两球=主、其他=客
    assert osq.outcome_hhad(2, 1, -1.0) == 1
    assert osq.outcome_hhad(3, 1, -1.0) == 0
    assert osq.outcome_hhad(1, 1, -1.0) == 2
    # ttg 8 档带：7+=档 7
    assert (osq.ttg_band(0, 0), osq.ttg_band(2, 2), osq.ttg_band(3, 4)) == (0, 4, 7)


# ---- E-40 仪器 ----


def test_standardizer_missing_zero_and_frozen() -> None:
    """缺失→0（贡献置零）；统计量=开发窗均值/sd；退化方差恒等标准化。"""
    rows = [{"z1": 1.0, "z2": None}, {"z1": 3.0, "z2": 5.0}]
    std = osq.Standardizer.fit(rows, ("z1", "z2"))
    assert std.mean["z1"] == pytest.approx(2.0)
    assert std.sd["z1"] == pytest.approx(np.std([1.0, 3.0]))
    assert (std.mean["z2"], std.sd["z2"]) == (0.0, 1.0)  # 单值退化
    vec = std.row_vector({"z1": 3.0, "z2": None}, ("z1", "z2"))
    assert vec[0] == pytest.approx(1.0)
    assert vec[1] == 0.0


def test_probs_softmax_zero_theta_and_sum_to_zero() -> None:
    """θ=0 → p̂≡q（Σπ≡1）；Σβ=0：单特征 g=(b,0,−b)。"""
    q = np.array([[0.5, 0.25, 0.25], [0.2, 0.3, 0.5]])
    z = np.zeros((2, 1))
    theta = np.zeros((1, 2))
    assert osq.probs_softmax(q, z, theta) == pytest.approx(q)
    z1 = np.array([[1.0]])
    theta1 = np.array([[1.0, 0.0]])
    p = osq.probs_softmax(np.array([[1 / 3, 1 / 3, 1 / 3]]), z1, theta1)[0]
    s = math.e + 1.0 + 1.0 / math.e
    assert p == pytest.approx((math.e / s, 1.0 / s, (1 / math.e) / s), rel=1e-12)


def test_fit_map_softmax_recovers_direction() -> None:
    """MAP 收敛且信号方向恢复（合成：z↑ → 类 0 概率↑）。"""
    rng = np.random.default_rng(20261115)
    n = 800
    q = np.full((n, 3), 1.0 / 3.0)
    z = rng.normal(size=(n, 1))
    beta_true = np.array([[0.8, -0.3]])
    p = osq.probs_softmax(q, z, beta_true)
    y = np.array([rng.choice(3, p=p[i]) for i in range(n)])
    theta, ok = osq.fit_map_softmax(q, z, y.astype(int), tau=0.10)
    assert ok
    beta = theta.reshape(1, 2)
    assert beta[0, 0] > 0.4
    assert beta[0, 1] < 0.0


def test_fit_map_binary_and_probs() -> None:
    """logistic MAP：θ=0 → p̂≡q；合成恢复 β 符号与量级（收缩内缩）。"""
    q = np.full(4, 0.5)
    z = np.zeros((4, 1))
    p0 = osq.probs_binary(q, z, np.zeros(1))
    assert p0 == pytest.approx(np.full(4, 0.5))
    rng = np.random.default_rng(23)
    n = 1200
    qb = np.clip(rng.uniform(0.2, 0.8, n), 0.05, 0.95)
    zb = rng.normal(size=(n, 1))
    beta_t = np.array([0.7])
    pp = osq.probs_binary(qb, zb, beta_t)
    yb = (rng.uniform(size=n) < pp).astype(int)
    theta, ok = osq.fit_map_binary(qb, zb, yb, tau=0.05)
    assert ok
    assert 0.2 < theta[0] <= 0.75  # 方向+量级（强先验内缩上界）


def test_paired_reading_golden() -> None:
    """t/DM/MDE80 与 scipy 直算一致；n<2 与 SE=0 → p=1.0 入族。"""
    rng = np.random.default_rng(5)
    prev = rng.normal(1.1, 0.05, 500)
    new = prev - 0.002 + rng.normal(0, 0.04, 500)
    r = osq.paired_reading(prev, new)
    d = prev - new
    se = float(np.std(d, ddof=1) / math.sqrt(len(d)))
    assert r.mean == pytest.approx(float(d.mean()))
    assert r.se == pytest.approx(se)
    assert r.p_t == pytest.approx(
        float(1.0 - sps.t.cdf(float(d.mean()) / se, len(d) - 1))
    )
    assert r.mde80 == pytest.approx(osq.MDE80_K * se)
    assert r.p_dm == pytest.approx(
        float(1.0 - sps.norm.cdf(r.dm)) if r.dm is not None else 1.0
    )
    r1 = osq.paired_reading(np.array([1.0]), np.array([0.9]))
    assert r1.p_t == 1.0
    assert r1.note is not None
    r0 = osq.paired_reading(np.ones(10), np.ones(10))
    assert r0.p_t == 1.0
    assert r0.note is not None


def test_rps_vec_multiclass_golden() -> None:
    """K=3 手算金值 0.15625；K=2 半 Brier 自洽。"""
    probs = np.array([[0.5, 0.25, 0.25]])
    assert osq.rps_vec_multiclass(probs, np.array([0]))[0] == pytest.approx(0.15625)
    two = np.array([[0.75, 0.25]])
    assert osq.rps_vec_multiclass(two, np.array([0]))[0] == pytest.approx(0.5 * 0.25**2)


def test_bh_adjust_golden_and_full_denominator() -> None:
    """BH step-up 手算金值；m>实读数=全分母口径（过滤双报）。"""
    pvals = {"a": 0.01, "b": 0.04, "c": 0.03}
    adj = osq.bh_adjust(pvals)
    assert adj["a"] == pytest.approx(0.03)
    assert adj["c"] == pytest.approx(0.04)  # step-up 单调性拉平到 b 的 0.04
    assert adj["b"] == pytest.approx(0.04)
    adj_full = osq.bh_adjust({"a": 0.01}, m=7)
    assert adj_full["a"] == pytest.approx(0.07)


def test_monthly_cut_points() -> None:
    """28 日网格：起点含、终点不越。"""
    day = 86_400_000
    cuts = osq.monthly_cut_points(0, 60 * day)
    assert cuts == [0, 28 * day, 56 * day]


def test_shin_probs_golden() -> None:
    """K 向 Shin：无水分退化简单归一；有水分 Σπ=1 且压缩 favourite。"""
    no_vig = osq.shin_probs((3.0, 3.0, 3.0))
    assert no_vig == pytest.approx((1 / 3, 1 / 3, 1 / 3))
    vig = osq.shin_probs((1.9, 3.6, 4.2))  # 真实水位（Σ1/o=1.042）
    assert math.fsum(vig) == pytest.approx(1.0)
    assert vig[0] > osq.devig3(1.9, 3.6, 4.2)[0]  # Shin 抬 favourite 压长赔
    assert vig[2] < osq.devig3(1.9, 3.6, 4.2)[2]
    vig8 = osq.shin_probs((8.5, 4.0, 3.15, 3.65, 5.8, 10.5, 19.0, 29.0))
    assert math.fsum(vig8) == pytest.approx(1.0)
    assert min(vig8) > 0.0
