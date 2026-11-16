"""hhad-impl I-04：Skellam 臂数值件（06 bake-off 同源纪律）。"""

from __future__ import annotations

import numpy as np
import pytest

from goalx_backend.modelling.hhad_arms import (
    HHAD_GBM_FEATURES,
    SkellamTrainRow,
    fit_skellam_hhad,
    skellam_three_way,
)


def test_three_way_normalizes_and_symmetry():
    """行归一 + 对称 λ 在 0 线 → 主客三向对称（0 线仅数值自检，JC 面无 0 线）。"""
    lam = np.array([1.4, 1.4])
    out = skellam_three_way(lam, lam, np.array([0.0]))[0]
    assert out.sum() == pytest.approx(1.0)
    assert out[0] == pytest.approx(out[2])
    assert 0.0 < out[1] < 1.0


def test_line_shift_moves_mass():
    """JC 线 -1→+1（同 λ，主强）：H 增、D 与 A 减（让球利好折进主胜格）。"""
    lam_h, lam_a = np.array([1.8]), np.array([1.0])
    p_minus1 = skellam_three_way(lam_h, lam_a, np.array([-1.0]))[0]
    p_plus1 = skellam_three_way(lam_h, lam_a, np.array([1.0]))[0]
    assert p_plus1[0] > p_minus1[0]
    assert p_plus1[1] < p_minus1[1]
    assert p_plus1[2] < p_minus1[2]


def test_fit_recovers_linear_map():
    """合成线性面 margin=sup+line、total=2·ou → 系数回收（OLS 无偏）。"""
    rng = np.random.default_rng(20261115)
    rows = []
    for _ in range(500):
        sup = float(rng.uniform(-2, 2))
        line = float(rng.choice([-1.0, 1.0, -2.0]))
        ou = float(rng.uniform(1.5, 3.5))
        rows.append(
            SkellamTrainRow(
                supremacy=sup,
                jc_line=line,
                margin=round(sup + line),
                ou_line=ou,
                total=round(2.0 * ou),
            )
        )
    art = fit_skellam_hhad(rows)
    assert art is not None
    b_sup, b_line, a = art.margin_beta
    assert b_sup == pytest.approx(1.0, abs=0.05)
    assert b_line == pytest.approx(1.0, abs=0.05)
    assert a == pytest.approx(0.0, abs=0.05)
    assert art.total_beta[0] == pytest.approx(2.0, abs=0.1)  # int 取整噪声
    # 预测端：三向归一
    probs = art.predict_hhad(0.5, 2.5, -1.0)
    assert probs is not None
    assert sum(probs.values()) == pytest.approx(1.0)


def test_fit_degenerate_returns_none():
    """零方差输入（rank 亏）→ None 不硬配。"""
    row = SkellamTrainRow(supremacy=1.0, jc_line=-1.0, margin=0, ou_line=2.5, total=2)
    assert fit_skellam_hhad([row] * 10) is None


def test_predict_none_paths():
    """缺 supremacy/OU/λ 越下限 → None（臂缺席语义）。"""
    rng = np.random.default_rng(7)
    rows = [
        SkellamTrainRow(
            supremacy=float(rng.uniform(-2, 2)),
            jc_line=float(rng.choice([-1.0, 1.0])),
            margin=int(rng.integers(-3, 4)),
            ou_line=float(rng.uniform(1.5, 3.5)),
            total=int(rng.integers(0, 6)),
        )
        for _ in range(200)
    ]
    art = fit_skellam_hhad(rows)
    assert art is not None
    assert art.predict_hhad(None, 2.5, -1.0) is None
    assert art.predict_hhad(0.5, None, -1.0) is None


def test_feature_list_shape():
    """特征面单一真相源：72 列（63 赛前+5 JC+4 派生）、无重复、无 inplay（票 02）。"""
    assert len(HHAD_GBM_FEATURES) == 72
    assert len(set(HHAD_GBM_FEATURES)) == 72
    # 赛中相位计数不得回流赛前名单——按不变量钉（任何 inplay 列名，非仅两字面名）
    assert not any("inplay" in f for f in HHAD_GBM_FEATURES)


def test_determinism_two_fits_same():
    """同输入双跑逐位一致（OLS 确定性；线两值并存否则 rank 亏=None）。"""
    rng = np.random.default_rng(3)
    rows = [
        SkellamTrainRow(
            supremacy=float(rng.uniform(-2, 2)),
            jc_line=float(rng.choice([-1.0, 1.0])),
            margin=int(rng.integers(-3, 4)),
            ou_line=float(rng.uniform(1.5, 3.5)),
            total=int(rng.integers(0, 6)),
        )
        for _ in range(100)
    ]
    a1, a2 = fit_skellam_hhad(rows), fit_skellam_hhad(rows)
    assert a1 is not None
    assert a2 is not None
    assert a1 == a2
