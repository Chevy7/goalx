"""E-60 滚存补贴结构边回放语义单测（feature-mining 票 27；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/27-e60-rollover/e60_rollover.py
的纯函数接缝与冻结常数——prereg-27 E-60 段的回归钉：支付线/税线/封顶/判据
阈值/Bootstrap 参数、税函数边界、判决线、到账口径滚存构造（封顶溢出/W2=0
双滚/年缝断链/crumb）、逐轮平均注 ROI 数学（奖级合并计税、W=0 全滚）、
Bootstrap 固定种子确定性、GOLD 首读值完整性。外部 DB 不在单测面（真库
金值=脚本 GOLD 门工作面，e55 先例同构）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "docs/plans/feature-mining-20261115/research/27-e60-rollover"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


e60 = _load("e60_rollover")


# —— 冻结常数钉值（改动即冻结面漂移，必须过人裁） ——


def test_frozen_constants() -> None:
    assert e60.T1_RATE == 0.448
    assert e60.T2_RATE == 0.192
    assert e60.POOL_RATE == 0.64
    assert pytest.approx(0.36) == e60.RAKE
    assert e60.CAP_PER_NOTE == 5_000_000.0
    assert e60.TAX_LINE == 10_000.0
    assert e60.TAX_RATE == 0.20
    assert e60.CRUMB_THRESHOLD == 10_000.0
    assert e60.B_BOOTSTRAP == 10_000
    assert e60.SEED == 20261115
    assert e60.SUPPLY_GATE_N == 30
    # prereg 判据两向的量纲桥：净 ROI 抽水线 = −RAKE
    assert pytest.approx(-0.36) == -e60.RAKE


# —— 税函数边界（E-31：>¥1 万全额 20%；恰在线上不计） ——


def test_aftertax_boundaries() -> None:
    assert e60.aftertax(10_000.0) == 10_000.0
    assert e60.aftertax(10_000.01) == pytest.approx(8_000.008)
    assert e60.aftertax(0.0) == 0.0
    assert e60.aftertax(5_000_000.0) == pytest.approx(4_000_000.0)


# —— 判决线（CI 下界>抽水线；恰落线上=不过） ——


def test_verdict_line() -> None:
    assert e60.verdict_line(-0.3599, -0.36) is True
    assert e60.verdict_line(-0.36, -0.36) is False
    assert e60.verdict_line(-0.40, -0.36) is False


# —— 到账口径滚存构造（sfc；合成钉值） ——


def _sfc_row(**kw: float | str) -> dict:
    """合成 sfc 期行（字段缺省=正常无滚存期：p1=0.448×S、rec=0）。"""

    def num(key: str, default: float) -> float:
        return float(kw.get(key, default))

    sale = num("sale", 100_000_000.0)
    row = {
        "no": kw.get("no", "99001"),
        "deadline": "2099-01-01",
        "sale": sale,
        "rec": num("rec", 0.0),
        "w1": num("w1", 1.0),
        "d1": num("d1", e60.T1_RATE * sale),
        "p1": num("p1", e60.T1_RATE * sale),
        "w2": num("w2", 10.0),
        "d2": num("d2", 100.0),
        "p2": num("p2", e60.T2_RATE * sale),
        "wb": num("wb", 0.0),
        "db": num("db", 0.0),
        "pb": num("pb", 0.0),
        "has_bon": num("pb", 0.0) > 0,
    }
    e60.attach_sfc([row])
    return row


def test_sfc_arrival_basic_and_crumb() -> None:
    """正常期零到账；取整补足型残渣（p1 微超基金、<阈值）不算滚存轮。"""
    row = _sfc_row()
    assert row["R_in"] == pytest.approx(0.0)
    assert row["is_ro"] is False
    crumb = _sfc_row(p1=e60.T1_RATE * 100_000_000.0 + 5_000.0)  # 补足残渣 ¥5,000
    assert crumb["R_in"] == pytest.approx(5_000.0)
    assert crumb["is_ro"] is False


def test_sfc_arrival_rollover() -> None:
    """W1=0 全滚期：R_in=滚存注入（pool_after−0.448S）。"""
    row = _sfc_row(w1=0.0, d1=0.0, p1=0.0, rec=50_000_000.0)
    assert row["R_in"] == pytest.approx(50_000_000.0 - 0.448 * 100_000_000.0)
    assert row["is_ro"] is True


def test_sfc_cap_overflow_precedent() -> None:
    """封顶溢出先例（18121→18122 型）：前驱档案 rec=0（端点不含溢出），
    到账在 18122 的 p1（大奖池派发）里显现——R_in=p1−0.448S=¥9.65M。"""
    sale = 55_314_582.0  # 18122 实销
    row = _sfc_row(sale=sale, w1=29.0, d1=1_187_430.0, p1=34_435_470.0, rec=0.0)
    assert row["R_in"] == pytest.approx(9_654_537.26, rel=1e-6)
    assert row["is_ro"] is True  # 前驱封顶溢出实滚入本期一等奖（E-39 ¥966 万先例）


def test_sfc_w2roll_split() -> None:
    """W2=0 双滚期（17087 型）：rec=0.64S+R 到账——剥离 0.192S 自有二等奖
    份后 R_in=R（不剥离则高估 0.192S）。"""
    sale = 14_000_000.0
    r_arrival = 3_000_000.0
    row = _sfc_row(
        sale=sale,
        w1=0.0,
        d1=0.0,
        p1=0.0,
        w2=0.0,
        d2=0.0,
        p2=0.0,
        rec=e60.POOL_RATE * sale + r_arrival,
    )
    assert row["R_in"] == pytest.approx(r_arrival)
    assert row["is_ro"] is True
    # 对照：W2>0（二等奖已派）时 rec=0.448S+R，无剥离项
    row2 = _sfc_row(
        sale=sale, w1=0.0, d1=0.0, p1=0.0, rec=e60.T1_RATE * sale + r_arrival
    )
    assert row2["R_in"] == pytest.approx(r_arrival)


def test_sfc_year_break_and_anomaly() -> None:
    """年缝断链：档案 rec>0 但 p1 显示奖池无注入 ⇒ 到账 0（20001 型）。"""
    sale = 27_082_152.0
    row = _sfc_row(sale=sale, w1=0.0, d1=0.0, p1=0.0, rec=e60.T1_RATE * sale)
    assert row["R_in"] == pytest.approx(0.0)
    assert row["is_ro"] is False
    # W1=0∧rec=0 档案孤例：保守按无到账
    anom = _sfc_row(w1=0.0, d1=0.0, p1=0.0, rec=0.0)
    assert anom["R_in"] == 0.0
    assert anom["anomaly_w0_rec0"] is True


def test_bqc_arrival() -> None:
    """htft6 单奖级到账：p1+rec−0.64S（档案 rec 含封顶溢出，20080 语义）。"""
    sale = 4_636_470.0
    rec = 2_154_338.56 - 5_000_000.0 + e60.POOL_RATE * sale  # 20080 钉值链
    row = {
        "no": "20080",
        "deadline": "2020-01-01",
        "sale": sale,
        "rec": rec,
        "w1": 1.0,
        "d1": 5_000_000.0,
        "p1": 5_000_000.0,
        "w2": 0.0,
        "d2": 0.0,
        "p2": 0.0,
        "wb": 0.0,
        "db": 0.0,
        "pb": 0.0,
        "has_bon": False,
    }
    e60.attach_bqc([row])
    # 到账=¥2,154,338.56（2013 长空窗滚存注入）；封顶付出与溢出留在 pool_after
    assert row["R_in"] == pytest.approx(2_154_338.56)
    assert row["is_ro"] is True
    # W=0 全滚期：R_in=rec−0.64S
    row2 = dict(row, no="20081", w1=0.0, d1=0.0, p1=0.0, rec=5_000_000.0)
    e60.attach_bqc([row2])
    assert row2["R_in"] == pytest.approx(5_000_000.0 - 0.64 * sale)
    assert row2["is_ro"] is True


# —— 逐轮平均注 ROI 数学（奖级合并计税；W=0 全滚 ROI=−1） ——


def test_roi_metrics_two_tier() -> None:
    sale = 100_000_000.0
    row = _sfc_row(
        sale=sale,
        w1=1.0,
        d1=6_000_000.0,
        p1=6_000_000.0,
        w2=100.0,
        d2=8_000.0,
        p2=800_000.0,
        wb=1.0,
        db=500_000.0,
        pb=500_000.0,
    )
    row["has_bon"] = True
    e60.roi_metrics(row, single_tier=False)
    # 税后：T1 单注合并 6.5M→80%；T2 8k<1 万不计税
    want_at = (1 * 0.8 * 6_500_000.0 + 100 * 8_000.0) / sale - 1.0
    assert row["roi_at"] == pytest.approx(want_at)
    assert row["roi_nom"] == pytest.approx((6_000_000 + 800_000 + 500_000) / sale - 1.0)


def test_roi_metrics_single_tier_w0() -> None:
    sale = 10_000_000.0
    row = _sfc_row(
        sale=sale, w1=0.0, d1=0.0, p1=0.0, w2=0.0, d2=0.0, p2=0.0, rec=6_400_000.0
    )
    e60.roi_metrics(row, single_tier=True)
    assert row["payout_nom"] == 0.0
    assert row["roi_at"] == pytest.approx(-1.0)  # W=0 全滚：本期派彩 0
    assert row["roi_nom"] == pytest.approx(-1.0)


# —— Bootstrap 固定种子确定性 + 已知小样本行为 ——


def test_boot_ci_deterministic() -> None:
    vals = np.array([0.1, -0.2, 0.3, -0.4, 0.05, -0.15, 0.25, -0.35, 0.0, 0.2])
    m1, lo1, hi1 = e60.boot_ci(vals)
    m2, lo2, hi2 = e60.boot_ci(vals)
    assert (m1, lo1, hi1) == (m2, lo2, hi2)
    assert m1 == pytest.approx(vals.mean())
    assert lo1 <= m1 <= hi1
    single = e60.boot_ci(np.array([-0.3]))
    assert single == (-0.3, -0.3, -0.3)


def test_boot_ci_weighted() -> None:
    """按注加权伴随臂（F1 批修）：均值=Σ派彩/Σ销量−1，非逐轮比值均值；
    大销量轮主导加权读法（两读分叉的机器形态）；同种子确定性。"""
    sales = np.array([1.0, 1.0, 1.0, 100.0])  # 第 4 轮体量 100×
    payouts = np.array([0.64, 0.0, 0.64, 50.0])  # 第 4 轮 ROI=-0.50
    roi = payouts / sales - 1.0
    m, lo, hi = e60.boot_ci_weighted(payouts, sales)
    assert m == pytest.approx(payouts.sum() / sales.sum() - 1.0)
    # 未加权均值=(-0.36-1-0.36-0.50)/4=-0.555；加权=51.28/103-1≈-0.5021
    assert m != pytest.approx(roi.mean())
    assert m == pytest.approx(51.28 / 103.0 - 1.0)
    assert lo <= m <= hi
    m2, lo2, hi2 = e60.boot_ci_weighted(payouts, sales)
    assert (m, lo, hi) == (m2, lo2, hi2)
    single = e60.boot_ci_weighted(np.array([3.2]), np.array([5.0]))
    assert single[0] == pytest.approx(3.2 / 5.0 - 1.0)
    assert single == (single[0], single[0], single[0])


# —— GOLD 首读值完整性（占位哨兵必须已回填） ——


def test_gold_backfilled() -> None:
    for key in (
        "sfc_mean_roi_at",
        "sfc_ci_lo_roi_at",
        "htft6_mean_roi_at",
        "htft6_ci_lo_roi_at",
    ):
        assert e60.GOLD[key] != -1.0  # 占位哨兵必须已回填（首读值）
    assert e60.GOLD["rollover_n_sfc"] == 362
    assert e60.GOLD["rollover_n_bqc"] == 693
    assert e60.GOLD["e66_arrival_18122"] == pytest.approx(9_654_537.26, rel=1e-6)
    # 判决一致性钉：税后双面 CI 下界均在抽水线下（首读判决=否定支）
    assert e60.GOLD["sfc_ci_lo_roi_at"] < -e60.RAKE
    assert e60.GOLD["htft6_ci_lo_roi_at"] < -e60.RAKE
