"""票 35 · E-66 欧罗巴超额遮蔽格——格构造/口径金值单测（研究库 e66_lib 读侧）。

研究脚本按板惯例住 ``docs/plans/feature-mining-20261115/research/35-e66-europa/``
（tracked、非包内），测试以 importlib 按路径装载——金值手算独立嵌入/独立重实现
对照，不回读实现（防同源复制冒充金值；bootstrap/BH 用测试内独立重实现同种子
对照，E-64 同款）。e66_lib 头注的八条实现层约定各有对应用例钉死。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

_RESEARCH = (
    Path(__file__).resolve().parents[4]
    / "docs/plans/feature-mining-20261115/research/35-e66-europa"
)
_E62_RESEARCH = (
    Path(__file__).resolve().parents[4]
    / "docs/plans/feature-mining-20261115/research/29-e62-maps"
)


def _load(name: str, base: Path = _RESEARCH):
    spec = importlib.util.spec_from_file_location(name, base / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"研究模块装载失败：{name}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load("e66_lib")


# ------------------------------------------------ 备案 2/3：两腿与 fade 映射


def test_fade_leg_mapping() -> None:
    # 备案 3：带内主胜被遮 ⇒ fade 客胜；带内客胜被遮 ⇒ fade 主胜
    assert L.fade_leg("home") == "away"
    assert L.fade_leg("away") == "home"


def test_candidate_bands_cover_frozen_window() -> None:
    # prereg：[1.0,2.0) 两带=e62_lib 带序 0/1（左闭右开；边界 1.5 归带 1）
    e62 = _load("e62_lib", _E62_RESEARCH)
    assert L.CANDIDATE_BANDS == (0, 1)
    assert e62.odds_band(1.0) is None  # 1.0=哨兵线外（odds>1.0 准入红线）
    assert e62.odds_band(1.49) == 0
    assert e62.odds_band(1.5) == 1
    assert e62.odds_band(1.99) == 1
    assert e62.odds_band(2.0) == 2  # 带外（不属于候选两带）
    # E-62 冻结遮蔽方向：两带均 +1（带内腿隐含被 JC 抬高）
    assert L.E62_SHADE_DIR == {0: 1, 1: 1}


def test_cell_key_label_and_lexicographic_order() -> None:
    # 备案 5：sorted() 字典序=band 升序、腿名字母序（away<home）
    keys = sorted(
        [
            L.cell_key(1, "home"),
            L.cell_key(0, "away"),
            L.cell_key(0, "home"),
            L.cell_key(1, "away"),
        ]
    )
    assert keys == [(0, "away"), (0, "home"), (1, "away"), (1, "home")]
    assert L.cell_label(0, "home") == "[1.0,1.5)|主胜遮"
    assert L.cell_label(1, "away") == "[1.5,2.0)|客胜遮"


# ------------------------------------------------ 备案 4：赛果与逐注 EV


def test_outcome_index() -> None:
    assert L.outcome_index(2, 1) == 0  # 主胜
    assert L.outcome_index(1, 1) == 1  # 平
    assert L.outcome_index(0, 3) == 2  # 客胜


def test_realized_ev_golden() -> None:
    # 备案 4：单位注净值=o−1（中）/−1（不中）——13% 抽水含于 JC 实际赔率
    # （总账 2026-11-12 人裁；结算自动满足，不重复扣）
    assert L.realized_ev(3.2, "away", 0, 2) == pytest.approx(2.2)
    assert L.realized_ev(3.2, "away", 1, 1) == pytest.approx(-1.0)
    assert L.realized_ev(4.5, "home", 3, 0) == pytest.approx(3.5)
    assert L.realized_ev(4.5, "home", 0, 1) == pytest.approx(-1.0)
    assert L.realized_ev(2.82, "away", 2, 2) == pytest.approx(-1.0)  # 平局=fade 客胜输


# ------------------------------------------------ 冻结常数与 E-62 金值


def test_frozen_constants() -> None:
    assert L.BOOTSTRAP_B == 10_000
    assert L.BOOTSTRAP_SEED == 20261115
    assert L.M_FULL == 4
    assert L.ALPHA == 0.05
    assert L.LEAGUE == "欧罗巴杯"
    # E-62 金值（票 29 机器账）——复现门数据源
    assert L.E62_GOLD_EUROPA_CELLS[0]["n"] == 503
    assert L.E62_GOLD_EUROPA_CELLS[1]["n"] == 495
    assert L.E62_GOLD_FACE["had_rows"] == 23_768
    assert L.E62_GOLD_FACE["had_obs"] == 71_304
    assert L.GOLD_BOOK_CLOSE_ROWS == 8_470_926
    assert L.GOLD_EQUAL_KICKOFF_PAIRS == 20_941


# ------------------------------------------------ 备案 5：bootstrap（独立重实现对照）


def test_bootstrap_cell_matches_independent_reimplementation() -> None:
    # 测试内独立重实现（同种子同序）与库函数逐位对照
    evs = np.array([-1.0, 3.2, -1.0, -1.0, 7.5, -1.0, -1.0, 2.0])
    rng_lib = np.random.default_rng(20261115)
    got = L.bootstrap_cell(evs, rng=rng_lib, b=2_000)
    rng_ref = np.random.default_rng(20261115)
    draws = rng_ref.choice(evs, size=(2_000, evs.size), replace=True).mean(axis=1)
    lo95, hi95 = np.percentile(draws, [2.5, 97.5])
    p_one = (1 + int((draws <= 0.0).sum())) / (2_000 + 1)
    assert got["n"] == 8
    assert got["ev_mean"] == pytest.approx(float(evs.mean()))
    assert got["ci95_lo"] == pytest.approx(float(lo95))
    assert got["ci95_hi"] == pytest.approx(float(hi95))
    assert got["p_one_sided_boot"] == pytest.approx(p_one)
    # t 统计量手算：mean/(sd_ddof1/sqrt(n))
    se = float(evs.std(ddof=1)) / np.sqrt(8)
    assert got["t_stat"] == pytest.approx(float(evs.mean()) / se)


def test_bootstrap_add_one_p_floor_all_positive() -> None:
    # 全正 EV 面的重抽均值恒 >0 ⇒ add-one p=(1+0)/(B+1)（下限非零）
    evs = np.array([0.5] * 12)
    got = L.bootstrap_cell(evs, rng=np.random.default_rng(7), b=500)
    assert got["p_one_sided_boot"] == pytest.approx(1 / 501)


def test_cluster_bootstrap_matches_independent_reimplementation() -> None:
    evs = np.array([-1.0, -1.0, 5.0, -1.0, 2.0, -1.0])  # 3 场×2 注
    sids = np.array(["s1", "s1", "s2", "s2", "s3", "s3"])
    rng_lib = np.random.default_rng(42)
    got = L.cluster_bootstrap_cell(evs, sids, rng=rng_lib, b=1_500)
    rng_ref = np.random.default_rng(42)
    sums = {"s1": -2.0, "s2": 4.0, "s3": 1.0}
    uniq = np.array(["s1", "s2", "s3"])
    picks = rng_ref.integers(0, 3, size=(1_500, 3))
    means = np.array([sum(sums[u] for u in uniq[p]) / 6.0 for p in picks])
    lo, hi = np.percentile(means, [2.5, 97.5])
    assert got["n"] == 6
    assert got["n_matches"] == 3
    assert got["ev_mean"] == pytest.approx(float(evs.mean()))
    assert got["ci95_lo"] == pytest.approx(float(lo))
    assert got["ci95_hi"] == pytest.approx(float(hi))


# ------------------------------------------------ 备案 6：BH 与判决词两向


def test_bh_adjusted_p_hand_golden() -> None:
    # 手算：m=4，ps {a:0.01, b:0.04, c:0.03, d:1.0}
    # 排序 (0.01,0.03,0.04,1.0)：i=1: .04→.04；i=2: .06；i=3: .0533…；
    # i=4: 1.0；step-up 自大向小取 running min ⇒ {a:.04, c:.0533…, b:.0533…, d:1.0}
    adj = L.bh_adjusted_p([("a", 0.01), ("b", 0.04), ("c", 0.03), ("d", 1.0)])
    assert adj["a"] == pytest.approx(0.04)
    assert adj["c"] == pytest.approx(0.04 * 4 / 3)
    assert adj["b"] == pytest.approx(0.04 * 4 / 3)
    assert adj["d"] == pytest.approx(1.0)
    # 单调性：排序不变号
    assert adj["a"] <= adj["c"] <= adj["d"]


def test_verdict_all_negative_branch() -> None:
    # 备案 7 判决词逐字：全阴支
    cells = {}
    for band in (0, 1):
        for leg in ("home", "away"):
            cells[L.cell_key(band, leg)] = {
                "n": 100,
                "ev_mean": -0.05,
                "ci95_lo": -0.2,
                "ci95_hi": 0.1,
                "p_one_sided_boot": 0.7,
            }
    v = L.verdict_from_cells(cells)
    assert v["verdict"] == "超额遮蔽=定价风格非可剥削，归档留门（重开=遮蔽幅度变化）"
    assert v["winners"] == []
    assert all(a > 0.05 for a in v["adj_p"].values())


def test_verdict_winner_branch_and_placeholder() -> None:
    # 备案 6/7：空格 p=1.0 占位入族（m_full=4）；过双门格 ⇒ 候选判决词逐字
    cells = {
        L.cell_key(0, "home"): {
            "n": 200,
            "ev_mean": 0.12,
            "ci95_lo": 0.03,
            "ci95_hi": 0.25,
            "p_one_sided_boot": 0.001,
        },
        L.cell_key(0, "away"): {
            "n": 150,
            "ev_mean": -0.02,
            "ci95_lo": -0.2,
            "ci95_hi": 0.1,
            "p_one_sided_boot": 0.6,
        },
        L.cell_key(1, "home"): {"n": 0},  # 空格占位
        L.cell_key(1, "away"): {"n": 0},
    }
    v = L.verdict_from_cells(cells)
    # BH 族含空格占位：ps=(0.001,0.6,1.0,1.0)——0.001×4/1=0.004 过 α
    assert v["adj_p"]["[1.0,1.5)|主胜遮"] == pytest.approx(0.004)
    assert v["verdict"] == "遮蔽格剥削候选（转 CLV 验证票）"
    assert v["winners"] == ["[1.0,1.5)|主胜遮"]


def test_verdict_ci_lo_positive_but_adj_fails_is_not_winner() -> None:
    # 双门缺一不可：CI 下界>0 但 adj>0.05 ⇒ 非候选（全阴支）
    cells = {
        L.cell_key(0, "home"): {
            "n": 50,
            "ev_mean": 0.2,
            "ci95_lo": 0.01,
            "ci95_hi": 0.5,
            "p_one_sided_boot": 0.08,
        },
        L.cell_key(0, "away"): {"n": 0},
        L.cell_key(1, "home"): {"n": 0},
        L.cell_key(1, "away"): {"n": 0},
    }
    v = L.verdict_from_cells(cells)
    # ps=(0.08,1,1,1)：i=1: 0.32——不过 0.05
    assert v["adj_p"]["[1.0,1.5)|主胜遮"] == pytest.approx(0.32)
    assert v["winners"] == []
    assert "非可剥削" in v["verdict"]


# ------------------------------------- F1 批修：渲染产物引 02 号裁决须为真实方向


def test_report_cites_ledger_rule_02_in_true_direction() -> None:
    # correctness 批修 F1：曾把「几十注的切片禁止写成阴性结论」反向引成
    # 「禁写阳性」——渲染产物不得再出现反向引用；引 02 号裁决处必须带
    # 「阴性/无法识别」原方向（功效不足阴性=无法识别，总账 2026-11-12）
    report_path = (
        Path(__file__).resolve().parents[4]
        / "docs/plans/feature-mining-20261115/reports/35-e66-europa.md"
    )
    report = report_path.read_text(encoding="utf-8")
    assert "禁写阳性" not in report
    lines_02 = [line for line in report.splitlines() if "02 号裁决" in line]
    assert lines_02, "渲染产物应至少一处按真实方向引用 02 号裁决"
    for line in lines_02:
        assert "阴性" in line or "无法识别" in line, line
