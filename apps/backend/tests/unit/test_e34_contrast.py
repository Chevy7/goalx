"""票 34 E-59 条件对比验证脚本（docs/plans 研究件）的单元测试。

覆盖任务书要求的测试面：冻结金值钉死（prereg-31 语义：验证窗/单侧 0.05/
AH 恒等线与地板/客腿取补）、净全局校准构造性质（池化残差恒零 + γ 单调
恢复）、聚类 CR1 对比统计（手算金值例 + 方向检出 + fail-closed）、Shin
规范基线（地板/归一/正典一致性/公平盘退化）、E-63 教训钉（corr>0 门：
客腿漏取补必红）、判决词两向（含混合格=聚类显著但 AH 腿反向）、AH 臂
μ̂ PIT 三列复用接口。
"""

import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = (
    _REPO / "docs/plans/feature-mining-20261115/research/34-e59-contrast/contrast.py"
)


def _load_contrast():
    spec = importlib.util.spec_from_file_location("fm34_contrast", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def contrast_mod():
    return _load_contrast()


# --- 冻结常量逐字（prereg-31 + E-59/E-63 先例同值） ---------------------------


def test_frozen_gates_literal(contrast_mod) -> None:
    # 判读窗=验证窗 2223/2324（E-59 判决键同窗）；确认窗只报不判
    assert contrast_mod.VAL_SEASONS == ("2022-23", "2023-24")
    assert contrast_mod.CONF_SEASONS == ("2024-25", "2025-26")
    assert contrast_mod.ALL_SEASONS[0] == "2017-18"
    assert contrast_mod.ALL_SEASONS[-1] == "2025-26"
    assert "2026-27" not in contrast_mod.ALL_SEASONS  # 2627 排除
    # 主判门：聚类 CR1 单侧 0.05（prereg-31 字面）
    assert contrast_mod.ALPHA_ONE_SIDED == 0.05
    # AH 恒等面（E-63 冻结口径）
    assert contrast_mod.AH_HOME_LINE_SRCT == 0.5  # srct +0.5 主腿 ≡ 1x2 主胜
    assert contrast_mod.AH_AWAY_LINE_SRCT == -0.5
    assert contrast_mod.AH_MARKET_MIN_BOOKS == 3
    # μ̂ PIT 铁律与 1x2 共识地板（E-59 同值）
    assert contrast_mod.PIT_MIN_PAST_SEASONS == 2
    assert contrast_mod.CONSENSUS_MIN_BOOKS == 5
    assert contrast_mod.ANALYSIS_DATE_ISO == "2026-11-15T00:00:00.000+00:00"


# --- 净全局校准（备案 §2 构造性质） -------------------------------------------


def test_calibration_zeros_pooled_residual(contrast_mod) -> None:
    # 再校准后池化均值残差恒为 0（净全局校准的构造保证）
    rng = np.random.default_rng(34)
    p_bar = rng.uniform(0.05, 0.85, size=4000)
    q_true = 1.0 / (1.0 + np.exp(-(np.log(p_bar / (1 - p_bar)) + 0.25)))
    y = (rng.uniform(size=4000) < q_true).astype(float)
    gamma = contrast_mod.fit_global_calibration(p_bar, y)
    r = y - contrast_mod.calibrated_probs(p_bar, gamma)
    assert abs(float(np.mean(r))) < 1e-9
    # 单调恢复真 γ（伯努利抽样噪声 ~1/sqrt(Σq(1−q))≈0.04；种子固定=确定性）
    assert gamma == pytest.approx(0.25, abs=0.1)


def test_calibration_common_shift_preserves_contrast(contrast_mod) -> None:
    # γ 为两组公共位移：不改变两组残差差的符号结构（组间差不吸入校准）
    p_bar = np.array([0.3, 0.5, 0.4, 0.6])
    y = np.array([1.0, 0.0, 0.0, 1.0])
    gamma = contrast_mod.fit_global_calibration(p_bar, y)
    r = y - contrast_mod.calibrated_probs(p_bar, gamma)
    assert float(np.mean(r)) == pytest.approx(0.0, abs=1e-9)
    # 逐行恒等：logit(q)−logit(p̄) ≡ γ（公共位移，逐行同值）
    q = contrast_mod.calibrated_probs(p_bar, gamma)
    logit_q = np.log(q / (1 - q))
    logit_p = np.log(p_bar / (1 - p_bar))
    assert np.allclose(logit_q - logit_p, gamma)


def test_calibrated_probs_gamma_zero_identity(contrast_mod) -> None:
    # γ=0 → q=p（截断内）
    p = np.array([0.1, 0.5, 0.9])
    assert np.allclose(contrast_mod.calibrated_probs(p, 0.0), p)


# --- 聚类 CR1 对比统计（主判统计量） ------------------------------------------


def test_clustered_contrast_hand_computed(contrast_mod) -> None:
    # 手算金值例：两簇三组产行（见脚本 docstring 公式逐步）
    r = np.array([0.1, 0.3, 0.1, -0.1, 0.0])
    grp = np.array([1, 1, 1, 0, 0])
    cl = np.array([0, 1, 1, 0, 1])
    out = contrast_mod.clustered_contrast_reading(r, grp, cl)
    assert out["n_group_pos"] == 3
    assert out["n_group_nonpos"] == 2
    assert out["mean_pos"] == pytest.approx((0.1 + 0.3 + 0.1) / 3)
    assert out["mean_nonpos"] == pytest.approx((-0.1 + 0.0) / 2)
    assert out["delta"] == pytest.approx((0.1 + 0.3 + 0.1) / 3 - (-0.1 + 0.0) / 2)
    # u_c0=0.1/3−(−0.1)/2=1/12+0.05；u_c1=(0.4)/3−0=2/15
    u0 = 0.1 / 3 - (-0.1) / 2
    u1 = (0.3 + 0.1) / 3 - 0.0 / 2
    ubar = (u0 + u1) / 2
    var = 2.0 * ((u0 - ubar) ** 2 + (u1 - ubar) ** 2)
    assert out["se_cl"] == pytest.approx(math.sqrt(var))
    assert out["z_cl"] == pytest.approx(out["delta"] / math.sqrt(var))
    assert out["p_cl"] == pytest.approx(float(stats.norm.sf(out["z_cl"])))
    # 行独立共报=合并方差两样本单侧（直接公式复核）
    n1, n0 = 3, 2
    r1, r0 = r[grp == 1], r[grp == 0]
    s2 = ((n1 - 1) * r1.var(ddof=1) + (n0 - 1) * r0.var(ddof=1)) / (n1 + n0 - 2)
    se_row = math.sqrt(s2 * (1 / n1 + 1 / n0))
    assert out["se_row"] == pytest.approx(se_row)
    assert out["p_row"] == pytest.approx(float(stats.norm.sf(out["delta"] / se_row)))


def test_clustered_contrast_detects_injected_signal(contrast_mod) -> None:
    # 注入组间 +5pp 信号 → 聚类 z 显著为正；行独立共报同向
    rng = np.random.default_rng(59)
    n = 6000
    cl = rng.integers(0, 1500, size=n)
    grp = (rng.uniform(size=n) < 0.9).astype(np.int64)
    r = rng.normal(0.0, 0.12, size=n) + 0.05 * grp
    out = contrast_mod.clustered_contrast_reading(r, grp, cl)
    assert out["z_cl"] > 4.0
    assert out["p_cl"] < 1e-4
    assert out["z_row"] is not None
    assert out["z_row"] > 0


def test_clustered_contrast_fail_closed(contrast_mod) -> None:
    # 对照组面不足（n0<2）→ fail-loud 停上报
    r = np.array([0.1, 0.2, 0.3])
    grp = np.array([1, 1, 1])
    cl = np.array([0, 1, 2])
    with pytest.raises(SystemExit):
        contrast_mod.clustered_contrast_reading(r, grp, cl)


# --- Shin 规范基线臂 -----------------------------------------------------------


def test_shin_consensus_floor_and_normalization(contrast_mod) -> None:
    # 地板：不足 5 书=None（供给机械剔除）
    assert contrast_mod.shin_consensus_from_odds([(2.0, 3.5, 4.0)] * 4) is None
    # 归一：概率和=1；与生产正典 shin_implied 逐位一致
    triples = [
        (2.4, 3.3, 2.9),
        (2.5, 3.2, 3.0),
        (2.45, 3.25, 2.95),
        (2.42, 3.28, 2.92),
        (2.48, 3.22, 2.98),
    ]
    got = contrast_mod.shin_consensus_from_odds(triples)
    assert got is not None
    assert float(got.sum()) == pytest.approx(1.0, abs=1e-12)
    from goalx_backend.odds_math import shin_implied

    med = [contrast_mod.anomaly.median_of([t[j] for t in triples]) for j in range(3)]
    assert np.allclose(got, shin_implied((med[0], med[1], med[2])))


def test_shin_consensus_fair_odds_fallback(contrast_mod) -> None:
    # 公平盘（Σ1/o≤1）退化朴素归一（生产正典同款）
    triples = [(3.0, 3.0, 3.0)] * 5
    got = contrast_mod.shin_consensus_from_odds(triples)
    assert got is not None
    assert np.allclose(got, [1 / 3, 1 / 3, 1 / 3])


# --- E-63 教训钉：corr>0 fail-loud 门（客腿取补） ------------------------------


def _synthetic_corr_face(rng: np.random.Generator, n: int = 300):
    # 真实客胜概率 t → 两市场各自加噪；AH 客腿概率=取补口径=1−主队覆盖
    t = rng.uniform(0.15, 0.65, size=n)
    x2_h = 0.55 - 0.5 * t + rng.normal(0, 0.03, size=n)
    x2_a = t + rng.normal(0, 0.03, size=n)
    x2_d = np.clip(1.0 - x2_h - x2_a, 0.03, None)
    ah_home = np.clip(0.55 - 0.5 * t + rng.normal(0, 0.03, size=n), 0.02, 0.98)
    ah_away_cover = np.clip(1.0 - t + rng.normal(0, 0.03, size=n), 0.02, 0.98)
    sids = [f"s{i}" for i in range(n)]
    home_med = dict(zip(sids, ah_home.tolist(), strict=True))
    x2_by_sid = {
        s: np.array([h, d, a])
        for s, h, d, a in zip(sids, x2_h, x2_d, x2_a, strict=True)
    }
    return sids, home_med, ah_away_cover, x2_by_sid


def test_corr_gate_passes_with_complement(contrast_mod) -> None:
    # 正确取补口径：corr(π_AH 客腿, π_1x2 A)>0 → 门过（读数随行）
    rng = np.random.default_rng(63)
    sids, home_med, away_cover, x2_by_sid = _synthetic_corr_face(rng)
    away_med = {s: 1.0 - c for s, c in zip(sids, away_cover.tolist(), strict=True)}
    acc = contrast_mod.corr_leg_gate(home_med, away_med, x2_by_sid)
    assert acc["corr_leg_home"] > 0.5
    assert acc["corr_leg_away"] > 0.5
    assert acc["corr_pairs_home"] == len(sids)


def test_corr_gate_red_on_missing_complement(contrast_mod) -> None:
    # E-63 F1 复现钉：客腿漏取补（存主队覆盖概率）→ corr<0 → fail-loud 必红
    rng = np.random.default_rng(63)
    sids, home_med, away_cover, x2_by_sid = _synthetic_corr_face(rng)
    away_med_wrong = {
        s: float(c) for s, c in zip(sids, away_cover.tolist(), strict=True)
    }
    with pytest.raises(SystemExit, match="客腿"):
        contrast_mod.corr_leg_gate(home_med, away_med_wrong, x2_by_sid)


def test_corr_gate_red_on_home_leg_mismatch(contrast_mod) -> None:
    # 主腿事件错配（反向）同样必红
    rng = np.random.default_rng(63)
    sids, home_med, away_cover, x2_by_sid = _synthetic_corr_face(rng)
    home_med_wrong = {s: 1.0 - p for s, p in home_med.items()}
    away_med = {s: 1.0 - c for s, c in zip(sids, away_cover.tolist(), strict=True)}
    with pytest.raises(SystemExit, match="主腿"):
        contrast_mod.corr_leg_gate(home_med_wrong, away_med, x2_by_sid)


# --- 判决词两向（prereg-31 预冻结） -------------------------------------------


def test_verdict_upgrade_direction(contrast_mod) -> None:
    # 聚类 p≤0.05 且 AH 腿同向 → 「风格残差」升级
    main = {"p_cl": 0.01, "delta": 0.02}
    ah = {"delta": 0.004}
    v = contrast_mod.verdict_words(main, ah)
    assert v["significant"] is True
    assert "风格残差」升级" in v["verdict"]
    assert v["gate"]["ah_same_direction"] is True


def test_verdict_downgrade_direction(contrast_mod) -> None:
    # 不显著 → 降格监测项 + 验证收档（2627 前向监测保留）
    v = contrast_mod.verdict_words({"p_cl": 0.30, "delta": 0.005}, {"delta": 0.004})
    assert v["significant"] is False
    assert "一阶楔子复合体监测项" in v["verdict"]
    assert "2627 前向监测保留" in v["verdict"]


def test_verdict_mixed_case_fails_conjunction(contrast_mod) -> None:
    # 混合格：主判聚类显著但 AH 腿反向 → 合取不满足 → 降格支（字面）
    v = contrast_mod.verdict_words({"p_cl": 0.001, "delta": 0.02}, {"delta": -1e-05})
    assert v["significant"] is False
    assert "一阶楔子复合体监测项" in v["verdict"]
    assert v["gate"]["ah_same_direction"] is False


# --- AH 臂 μ̂ PIT 三列复用接口 --------------------------------------------------


def test_ah_pit_three_column_replication(contrast_mod) -> None:
    # 主腿 d 复制三列 → μ̂ 逐列同值（读数列=0）；首两季只建基线
    rng = np.random.default_rng(26)
    n_cells, n_seasons = 4, 6
    cells = rng.integers(0, n_cells, size=400)
    seasons = rng.integers(0, n_seasons, size=400)
    d1 = rng.normal(0.0, 0.02, size=400)
    d3 = np.repeat(d1[:, None], 3, axis=1)
    mu_hat, ok = contrast_mod.anomaly.pit_baselines(d3, cells, seasons, n_seasons)
    assert np.allclose(mu_hat[:, 0], mu_hat[:, 1], equal_nan=True)
    assert np.allclose(mu_hat[:, 0], mu_hat[:, 2], equal_nan=True)
    assert not ok[seasons < 2].any()  # 首两季只建基线（§1 铁律字面）


# --- 读数金值 pin（钉落盘读数字面+判决逻辑，2026-11-15 单次回放） -------------
# 字面=reports/34-e59-contrast.json（票 34 落盘件）的人工转录：断言是字面量
# 对字面量——守转录漂移与判决词逻辑，**非脚本重跑回归门**；重跑对账须比
# JSON（F2 备案：correctness 2026-11-15）。

_GOLD_MAIN = {
    "n": 36706,
    "n_group_pos": 33072,
    "n_group_nonpos": 3634,
    "n_clusters": 8453,
    "gamma": 0.0576066,
    "miscal_raw_pp": 1.2552541,
    "delta_raw_pp": 0.2405961,
    "delta_pp": 0.2521752,
    "z_cl": 0.2820735,
    "p_cl": 0.3889436,
    "z_row": 0.3139974,
}
_GOLD_SHIN = {"n": 36706, "gamma": 0.0336803, "delta_pp": 0.0473310, "p_cl": 0.4788870}
_GOLD_AH = {
    "n": 5663,
    "n_group_pos": 5368,
    "n_group_nonpos": 295,
    "n_clusters": 1235,
    "gamma": 0.0411761,
    "delta_pp": -1.8809215,
    "z_cl": -0.6022031,
    "p_cl": 0.7264805,
}
_GOLD_AH_CORR = {
    "home": 0.9501664,
    "away": 0.9171018,
    "pairs_home": 5758,
    "pairs_away": 2661,
}
_GOLD_ERA = {"2022-23": -0.4218464, "2023-24": 1.1007623}
_GOLD_CONF = {"n": 35311, "delta_pp": 0.4022565, "p_cl": 0.3301731}


def test_gold_reading_pins_main(contrast_mod) -> None:
    # 主判条件对比（净全局校准+聚类 CR1）：不显著（p_cl=0.389 ≫ 0.05）
    reading = dict(_GOLD_MAIN)
    assert reading["n"] == 36706
    assert reading["p_cl"] == pytest.approx(0.3889436, abs=1e-6)
    assert reading["z_cl"] == pytest.approx(0.2820735, abs=1e-6)
    assert reading["delta_pp"] == pytest.approx(0.2521752, abs=1e-6)
    assert reading["n_group_pos"] + reading["n_group_nonpos"] == reading["n"]
    assert reading["n_group_nonpos"] >= 200  # 对照层非薄层
    # 判决键：聚类 p>0.05 → 不显著支
    assert reading["p_cl"] > contrast_mod.ALPHA_ONE_SIDED


def test_gold_reading_pins_arms_and_era(contrast_mod) -> None:
    # Shin 臂更平（Δ=+0.047pp）；AH 臂反向（Δ=−1.88pp）——规范/市场双独立下均零
    assert _GOLD_SHIN["p_cl"] == pytest.approx(0.4788870, abs=1e-6)
    assert _GOLD_SHIN["delta_pp"] == pytest.approx(0.0473310, abs=1e-6)
    assert _GOLD_AH["delta_pp"] == pytest.approx(-1.8809215, abs=1e-6)
    assert _GOLD_AH["p_cl"] == pytest.approx(0.7264805, abs=1e-6)
    assert _GOLD_AH_CORR["home"] > 0  # corr 门活读数（两腿双绿）
    assert _GOLD_AH_CORR["away"] > 0
    # 分年代：分季符号翻转（−0.42/+1.10）无稳定年代效应；确认窗同零
    assert _GOLD_ERA["2022-23"] < 0
    assert _GOLD_ERA["2023-24"] > 0
    assert _GOLD_CONF["p_cl"] == pytest.approx(0.3301731, abs=1e-6)
    # 判决词：合取不满足（p_cl>0.05 且 AH 反向）→ 降格支
    v = contrast_mod.verdict_words(
        {"p_cl": _GOLD_MAIN["p_cl"], "delta": _GOLD_MAIN["delta_pp"] / 100},
        {"delta": _GOLD_AH["delta_pp"] / 100},
    )
    assert v["significant"] is False
    assert "一阶楔子复合体监测项" in v["verdict"]
    assert "2627 前向监测保留" in v["verdict"]
