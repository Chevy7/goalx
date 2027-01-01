"""票 36（E-67）：JC 特征档引擎接线——双臂隔离 fail-loud/特征面身份/off 透传。"""

from __future__ import annotations

from typing import Any

import pytest

from goalx_backend.evaluation.backtest import BacktestParams, _validate_layer_params
from goalx_backend.modelling.gbm_model import (
    GBM_FEATURES,
    JC_GBM_FEATURES,
    feature_row,
    fit_gbm_model,
)

# ---- 双臂隔离（票 08 gbm_tuning 同惯例）：jc=on 仅 GBM 合法 + 桥必填 ----


def test_jc_on_with_dc_rejected() -> None:
    """DC 对照臂不消费价格特征：jc_features=on + model=dc 开跑前拒绝。"""
    with _raises_jc("仅 model=gbm"):
        _validate_layer_params(BacktestParams(model="dc", jc_features="on"))


def test_jc_on_without_bridge_rejected() -> None:
    with _raises_jc("jc_bridge_db"):
        _validate_layer_params(
            BacktestParams(model="gbm", jc_features="on", jc_bridge_db="")
        )


def test_jc_invalid_level_rejected() -> None:
    with _raises_jc("未知 JC 特征档"):
        _validate_layer_params(BacktestParams(model="gbm", jc_features="maybe"))


def test_jc_off_default_valid_and_gbm_on_valid() -> None:
    """缺省 off 合法（行为不变）；on+gbm+桥合法。"""
    _validate_layer_params(BacktestParams(model="dc"))
    _validate_layer_params(
        BacktestParams(model="gbm", jc_features="on", jc_bridge_db="/tmp/b.db")
    )


def _raises_jc(match: str) -> Any:
    import pytest

    return pytest.raises(ValueError, match=match)


# ---- 特征面身份（L-19：不同特征面 ⇒ 不同 run 身份） ----


def _sample(jc_cover: float | None) -> tuple[dict[str, float | None], str]:
    row: dict[str, float | None] = dict.fromkeys(GBM_FEATURES)
    row["elo_diff"] = 50.0
    row["fair_h"], row["fair_d"], row["fair_a"] = 0.4, 0.3, 0.3
    if jc_cover is not None:
        row.update(dict.fromkeys(JC_GBM_FEATURES))
        row["jc_hhad_cover"] = jc_cover
        row["jc_hhad_line"] = -1.0
        row["jc_hhad_qh"], row["jc_hhad_qd"], row["jc_hhad_qa"] = 0.3, 0.3, 0.4
    return row, "H"


def test_feature_plane_identity_separated() -> None:
    """同一样本（JC 列有值 vs 缺）在扩展特征面下身份分离；off 面不含 jc 列。"""
    pytest.importorskip("lightgbm")
    samples = [_sample(0.4), _sample(0.6)]
    extended = GBM_FEATURES + JC_GBM_FEATURES
    off_artifact = fit_gbm_model(samples, train_window_end="d")
    on_artifact = fit_gbm_model(samples, train_window_end="d", feature_names=extended)
    assert off_artifact.feature_names == GBM_FEATURES
    assert on_artifact.feature_names == extended
    assert off_artifact.data_fingerprint != on_artifact.data_fingerprint


def test_extended_plane_predict_reads_jc_columns() -> None:
    """扩展面预测按名取 JC 列（缺=NaN 不炸），输出合法分布。"""
    pytest.importorskip("lightgbm")
    samples = [_sample(0.2), _sample(0.7)] * 30
    extended = GBM_FEATURES + JC_GBM_FEATURES
    artifact = fit_gbm_model(samples, train_window_end="d", feature_names=extended)
    probe = feature_row(
        {"elo_diff": 10.0},
        {"h": 0.4, "d": 0.3, "a": 0.3},
        {"ah_line_drift": 0.0},
        jc={
            "jc_hhad_cover": 0.7,
            "jc_hhad_line": -1.0,
            "jc_hhad_qh": 0.42,
            "jc_hhad_qd": 0.28,
            "jc_hhad_qa": 0.30,
        },
    )
    out = artifact.predict(probe)
    assert sum(out.values()) == pytest.approx(1.0)
    missing = dict.fromkeys(extended)
    missing["elo_diff"] = 10.0
    out2 = artifact.predict(missing)
    assert sum(out2.values()) == pytest.approx(1.0)


def test_feature_row_jc_none_is_transparent() -> None:
    """jc=None（off 臂/缺场）行为不变：行内无 jc 键。"""
    base = feature_row({"elo_diff": 1.0}, {"h": 0.5, "d": 0.3, "a": 0.2}, {})
    assert not set(base) & set(JC_GBM_FEATURES)


# ---- hhad 并列臂注册（hhad-impl I-04；spec §2.5 三硬律：off 缺省/门未过接线不开） ----


def test_hhad_arm_invalid_rejected() -> None:
    with _raises_jc("未知 hhad 并列臂"):
        _validate_layer_params(BacktestParams(hhad_arm="magic"))


def test_hhad_arm_gate_closed_before_frozen_gate() -> None:
    """注册≠接线：门（hhad_replay 判读词 A）未落前非 off 一律 fail-closed。"""
    for arm in ("skellam", "gbm_linecond"):
        with pytest.raises(ValueError, match="接线未开"):
            _validate_layer_params(BacktestParams(hhad_arm=arm))


def test_hhad_arm_off_default_valid() -> None:
    """缺省 off 合法（run 行为/指纹逐字节不变——票 08/36 同惯例）。"""
    _validate_layer_params(BacktestParams())
