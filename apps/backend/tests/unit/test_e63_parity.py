"""E-63 欧亚转换分歧语义单测（feature-mining 票 30；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/30-e63-parity/ 的
e63_lib 纯函数接缝与冻结常量——prereg-28（research/30-
e63-cross-parity-prereg.md）冻结值的回归钉。构造红线（恒等面严格半整数
结算等价）在此钉死：AH−0.5 主胜⇔1x2 主胜逐场对账（合成比分全网格）+
JC goalLine 同结算事件等价。外部 DB/语料不在单测面（真库核验=
01_coverage 的工作面）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = (
    _REPO / "docs" / "plans" / "feature-mining-20261115" / "research" / "30-e63-parity"
)
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


L = _load("e63_lib")


# —— 冻结常数钉值（prereg §2/§4；改动即冻结面漂移，必须过人裁） ——


def test_frozen_constants() -> None:
    assert L.M_FULL == 5
    assert L.ALPHA == 0.05
    assert L.SUPPLY_FLOOR == 200
    assert L.CONSENSUS_MIN_BOOKS_1X2 == 5
    assert L.AH_MARKET_MIN_BOOKS == 3
    assert L.TAU_GRID == (0.05, 0.10, 0.20)
    assert L.REFIT_STEP_DAYS == 28
    assert L.SEASON_MAX == "2025-26"
    assert L.SEASON_2627 == "2026-27"
    assert L.DEV_SEASONS == ("2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
    assert L.IDENTITY_LINES_SRCT == (0.5, -0.5)
    assert L.MIXED_LINES_SRCT == (0.25, -0.25, 0.75, -0.75)
    # MDE₈₀ 系数=Φ⁻¹(1−0.05/5)+Φ⁻¹(0.8)（σ_d 只入功效）
    assert pytest.approx(3.167969, abs=1e-5) == L.MDE80_K


def test_top8_book_set() -> None:
    assert set(L.TOP8_BOOK_NAMES) == {
        "Bet 365",
        "Pinnacle",
        "William Hill",
        "Ladbrokes",
        "Crown",
        "Interwetten",
        "1xBet",
        "Betfair",
    }


# —— 构造红线：恒等面严格半整数结算等价（prereg §0；逐场对账） ——


def test_identity_home_leg_settlement_equals_1x2_home_win() -> None:
    """AH−0.5（欧洲）=srct+0.5 主腿 ⇔ 1x2 主胜：合成比分全网格逐场对账。"""
    for hg in range(0, 8):
        for ag in range(0, 8):
            cover = L.ah_home_cover(hg, ag, 0.5)
            assert cover is not None  # 半线无 push
            assert cover == (1 if hg > ag else 0)
            assert L.leg_outcome(0.5, "home", hg, ag) == (1 if hg > ag else 0)


def test_identity_away_leg_settlement_equals_1x2_away_win() -> None:
    """AH+0.5（欧洲）=srct−0.5 客腿 ⇔ 1x2 客胜：逐场对账。"""
    for hg in range(0, 8):
        for ag in range(0, 8):
            cover = L.ah_home_cover(hg, ag, -0.5)
            assert cover is not None
            # srct −0.5：主覆盖=净胜差+0.5>0 ⟺ 净胜差≥0（主胜∪平）
            assert cover == (1 if hg >= ag else 0)
            # 客腿=反侧 ⟺ 客胜
            assert L.leg_outcome(-0.5, "away", hg, ag) == (1 if ag > hg else 0)


def test_identity_dc_legs() -> None:
    """X4 对照腿：srct −0.5 主腿 ≡ 主胜∪平；srct +0.5 客腿 ≡ 平∪客胜。"""
    for hg in range(0, 6):
        for ag in range(0, 6):
            assert L.leg_outcome(-0.5, "home", hg, ag) == (1 if hg >= ag else 0)
            assert L.leg_outcome(0.5, "away", hg, ag) == (1 if ag >= hg else 0)


def test_half_ladder_and_push() -> None:
    assert L.on_half_ladder(0.5)
    assert L.on_half_ladder(-0.5)
    assert L.on_half_ladder(1.5)
    assert not L.on_half_ladder(0.25)
    assert not L.on_half_ladder(0.0)
    assert L.ah_home_cover(2, 1, 1.0) is None  # 整数线边际=push（防御）
    assert L.ah_home_cover(1, 1, 1.0) == 0  # 主让1球打平=主腿输（非 push）
    assert L.on_quarter_ladder(0.25)
    assert not L.on_quarter_ladder(0.3)


# —— JC 恒等面（|goalLine|=1）：同结算事件等价 ——


def test_jc_hhad_equiv_mapping() -> None:
    # srct −0.5 主腿（双机会主）→ JC L=+1 主胜；srct +0.5 客腿 → L=−1 负
    assert L.jc_hhad_equiv(-0.5, "home") == (1, "home")
    assert L.jc_hhad_equiv(0.5, "away") == (-1, "away")


def test_jc_settlement_identity_on_grid() -> None:
    """JC hhad |L|=1 腿事件 ≡ 对应 1x2 并集：合成比分全网格。"""
    for hg in range(0, 8):
        for ag in range(0, 8):
            # L=+1 主胜 = {hg+1 > ag} = {hg ≥ ag} = 主胜∪平
            jc_home = 1 if hg + 1 > ag else 0
            assert jc_home == (1 if hg >= ag else 0)
            # L=−1 负 = {hg−1 < ag} = {hg ≤ ag} = 平∪客胜
            jc_away = 1 if hg - 1 < ag else 0
            assert jc_away == (1 if hg <= ag else 0)
            # 与 srct 恒等腿逐场对账
            assert jc_home == L.leg_outcome(-0.5, "home", hg, ag)
            assert jc_away == L.leg_outcome(0.5, "away", hg, ag)


def test_jc_union_and_leg_idx() -> None:
    assert L.jc_union_idx(1, "home") == (0, 1)  # π_H+π_D
    assert L.jc_union_idx(-1, "away") == (1, 2)  # π_D+π_A
    assert L.jc_union_idx(-1, "home") is None  # L=−1 主胜=净胜2+（非并集）
    assert L.jc_union_idx(2, "home") is None  # |L|≥2 非恒等面
    assert L.jc_hhad_leg_idx(1, "home") == 0
    assert L.jc_hhad_leg_idx(-1, "away") == 2


def test_jc_expected_settled() -> None:
    # L=+1 主胜腿：y=1→H；y=0（客胜）→ D（净胜1）或 A（净胜≥2）
    assert L.jc_expected_settled("home", 1) == "H"
    assert L.jc_expected_settled("home", 0) == ("D", "A")
    # L=−1 负腿：y=1（平或客胜）→ D 或 A；y=0（主胜）→ D（净胜1）或 H（≥2）
    assert L.jc_expected_settled("away", 1) == ("D", "A")
    assert L.jc_expected_settled("away", 0) == ("D", "H")


# —— 去水（同结算事件两侧可比性的读侧基础） ——


def test_devig_binary_symmetric_and_sentinel() -> None:
    assert L.devig_binary(0.95, 0.95) == pytest.approx(0.5)
    # hw=0.9/aw=1.0：1/(1.9) vs 1/(2.0) 归一
    p = L.devig_binary(0.9, 1.0)
    assert p == pytest.approx((1 / 1.9) / (1 / 1.9 + 1 / 2.0))
    assert L.devig_binary(0.0, 1.0) is None
    assert L.devig_binary(-0.1, 1.0) is None
    assert L.devig_binary(float("nan"), 1.0) is None


def test_devig3_normalization_and_sentinel() -> None:
    q = L.devig3(2.0, 3.5, 4.0)
    assert q is not None
    assert sum(q) == pytest.approx(1.0, abs=1e-12)
    assert q[0] > q[1] > q[2]
    assert L.devig3(1.0, 3.5, 4.0) is None
    assert L.devig3(2.0, 0.9, 4.0) is None


# —— 读数统计缝 ——


def test_stratified_z_fail_closed() -> None:
    out = L.stratified_z(np.array([0.1]), np.array(["a"]))
    assert out["p"] == 1.0
    same = L.stratified_z(np.array([1.0, 1.0, 1.0]), np.array(["a", "a", "b"]))
    assert same["p"] == 1.0  # SE=0（d 恒同）——E-32 修订 C


def test_stratified_z_matches_pooled_mean() -> None:
    rng = np.random.default_rng(7)
    v = rng.normal(0.01, 0.05, 4000)
    s = np.where(rng.random(4000) < 0.5, "a", "b")
    out = L.stratified_z(v, s)
    assert out["mean"] == pytest.approx(float(v.mean()))
    assert "z" in out
    assert abs(out["z"]) > 3  # 均值 0.01/SE 小


def test_paired_reading_degenerate() -> None:
    d = L.paired_reading(np.zeros(5), np.zeros(5))
    assert d["p_t"] == 1.0
    rng = np.random.default_rng(3)
    new = 1.0 - 0.01 + rng.normal(0.0, 0.001, 100)
    out = L.paired_reading(np.full(100, 1.0), new)
    assert out["mean"] == pytest.approx(0.01, abs=1e-4)
    assert out["p_t"] < 1e-6
    assert "mde80" in out  # σ_d 只入功效


def test_binom_sign_test() -> None:
    assert L.binom_sign_test(0, 0) == 1.0
    assert L.binom_sign_test(10, 10) < 0.001
    assert L.binom_sign_test(5, 10) == pytest.approx(0.623, abs=1e-3)


# —— H-X5 仪器恒等式（E-40 逐字） ——


def test_probs_1x2_identity() -> None:
    q = np.array([[0.5, 0.3, 0.2], [0.4, 0.35, 0.25]])
    z = np.zeros((2, 1))
    theta = np.zeros(2)
    p = L.probs_1x2(q, z, theta)
    assert np.allclose(p, q, atol=1e-12)  # β=0 → 恒等基线
    assert np.allclose(p.sum(axis=1), 1.0)
    # 非零 β：Σ 仍 1 且方向敏感
    p2 = L.probs_1x2(q, np.array([[1.0], [-1.0]]), np.array([0.2, -0.1]))
    assert np.allclose(p2.sum(axis=1), 1.0)


def test_monthly_folds_expanding() -> None:
    rows = [{"kms": i * L.DAY_MS} for i in range(100)]
    folds = L.monthly_folds(rows, 0, 100 * L.DAY_MS)
    assert folds
    # train=严格早于折点；eval=折窗内
    step = 28 * L.DAY_MS
    for f in folds:
        assert all(r["kms"] < f["cut_ms"] for r in f["train"])
        assert all(f["cut_ms"] <= r["kms"] < f["cut_ms"] + step for r in f["eval"])


# —— 真库金值漂移绊线（tracked 报告面钉值；语料=分析日冻结只读） ——
# 覆盖/回放 json 是 01/02 对冻结语料的单次读数落账——若重跑后这些数漂移，
# 本测试红=面变化需人裁（一读不回头的守门形态，非普通回归）。

_GOLD_COVERAGE = {
    "identity_face.leg_rows_total": 8745,
    "identity_face.home_leg_srctp05": 5992,
    "identity_face.away_leg_srctm05": 2753,
    "book_face.rows_total": 78584,
    "h_x2_fixed_panel_rows": 5535,
    "jc_face.abs1_rows": 26587,
    "jc_face.world_joined": 4923,
    "jc_face.settlement_check.disagree": 0,
    "universe.season_2627_excluded_monitor": 1481,
    # F1 修复后逐腿事件同向钉（客腿漏取补时 corr_away≈−0.9138 必红）
    "leg_event_alignment_gate_f1.corr_home": 0.9429919241802609,
    "leg_event_alignment_gate_f1.corr_away": 0.9137796516132706,
    "universe.face_season_min": "2016-17",
    "universe.face_season_max": "2025-26",
}


def _fetch(dct: dict, dotted: str) -> object:
    cur: object = dct
    for part in dotted.split("."):
        assert isinstance(cur, dict)
        cur = cur[part]
    return cur


def test_tracked_face_gold_no_drift() -> None:
    import json

    cov = json.loads(
        (
            _REPO / "docs/plans/feature-mining-20261115/reports/30-e63-coverage.json"
        ).read_text(encoding="utf-8")
    )
    rep = json.loads(
        (
            _REPO / "docs/plans/feature-mining-20261115/reports/30-e63-parity.json"
        ).read_text(encoding="utf-8")
    )
    for key, want in _GOLD_COVERAGE.items():
        assert _fetch(cov, key) == want, f"覆盖面金值漂移：{key}"
    gold_replay = {
        ("H-X1", "n"): 8745,
        ("H-X2", "n"): 5535,
        ("H-X3", "n_rows"): 78584,
        ("H-X4", "n"): 4923,
        ("H-X5", "n_read"): 5928,
    }
    for (hypo, field), want in gold_replay.items():
        assert rep["hypotheses"][hypo][field] == want, f"回放面金值漂移：{hypo}.{field}"


# —— correctness 批修（F1-F7）修正读数钉：改判「全阴归档」的依据面 ——


def test_corrected_reading_gold_no_drift() -> None:
    """F1 修复后五假设修正读数（correctness 审查对表值；漂移=需人裁）。"""
    import json

    rep = json.loads(
        (
            _REPO / "docs/plans/feature-mining-20261115/reports/30-e63-parity.json"
        ).read_text(encoding="utf-8")
    )
    h1 = rep["hypotheses"]["H-X1"]
    assert h1["primary"]["z"] == pytest.approx(1.0646, abs=1e-3)
    assert h1["primary"]["p"] == pytest.approx(0.1435, abs=1e-4)
    assert rep["verdict"]["per_hypothesis"]["H-X1"]["adj_p_filtered"] == pytest.approx(
        0.2391, abs=1e-4
    )
    # F2：楔/信息分拆——中心化得分（纯方向性）≈ −0.06pp
    assert h1["wedge_decomposition_f2"]["centered_score_pp"] == pytest.approx(
        -0.0606, abs=1e-3
    )
    h3 = rep["hypotheses"]["H-X3"]
    assert h3["primary"]["k"] == 7
    assert h3["primary"]["n_books"] == 11
    assert h3["primary"]["p"] == pytest.approx(0.2744, abs=1e-4)
    assert h3["economic_pp"] == pytest.approx(0.404, abs=1e-3)
    # F4：X4 机械双门数字不变但按结构常数改判（passes=False）
    h4 = rep["verdict"]["per_hypothesis"]["H-X4"]
    assert h4["adj_p_filtered"] < 1e-100
    assert h4["passes"] is False
    # F7：X2 机械成分（楔自身收缩 0.15pp≈闭合 74%）
    mech = rep["hypotheses"]["H-X2"]["mechanical_component_f7"]
    assert mech["wedge_contraction"] == pytest.approx(0.0015, abs=1e-4)
    assert mech["mechanical_share_of_closure"] == pytest.approx(0.7375, abs=1e-3)
    # 改判词=全阴归档
    assert rep["verdict"]["direction"] == "archive"


# —— F1 回归缝：腿概率口径与事件同向门 ——


def test_leg_prob_convention() -> None:
    """devig_binary=主队覆盖概率：主腿直读、客腿取补（F1 修复钉）。"""
    assert L.leg_prob("home", 0.62) == 0.62
    assert L.leg_prob("away", 0.62) == pytest.approx(0.38)
    with pytest.raises(ValueError, match="leg"):
        L.leg_prob("draw", 0.5)


def test_leg_event_alignment_corr_gate_semantics() -> None:
    """事件错配→逐腿 corr<0（01 fail-loud 门的语义面）。

    客腿面 π_1x2=客胜概率随客强升；若 π_AH 误存主队双机会（F1 bug 形态），
    两序列反向（corr<0）——正是 01 覆盖账 corr>0 门要拦的形态。
    """
    rng = np.random.default_rng(11)
    away_strength = rng.uniform(0.2, 0.8, 500)  # 客胜真概率
    pi_x2_away = away_strength + rng.normal(0, 0.02, 500)
    pi_ah_home_dc = (1.0 - away_strength) + rng.normal(0, 0.02, 500)  # bug 形态
    corr_bug = L.pearson_corr(list(pi_ah_home_dc), list(pi_x2_away))
    assert corr_bug is not None
    assert corr_bug < 0  # 错配必红
    pi_ah_away = 1.0 - pi_ah_home_dc  # 修复=取补
    corr_fixed = L.pearson_corr(list(pi_ah_away), list(pi_x2_away))
    assert corr_fixed is not None
    assert corr_fixed > 0
    assert L.pearson_corr([1.0, 1.0, 1.0], [0.1, 0.5, 0.9]) is None  # 零方差
    assert L.pearson_corr([0.1], [0.1]) is None  # n<2
