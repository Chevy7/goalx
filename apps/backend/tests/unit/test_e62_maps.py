"""票 29 · E-62 双地图——格构造/口径金值单测（研究库 e62_lib/step2 读侧）。

研究脚本按板惯例住 ``docs/plans/feature-mining-20261115/research/29-e62-maps/``
（tracked、非包内），测试以 importlib 按路径装载——金值全部手算独立嵌入，
不回读实现（防同源复制冒充金值）。
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import pytest

_RESEARCH = (
    Path(__file__).resolve().parents[4]
    / "docs/plans/feature-mining-20261115/research/29-e62-maps"
)


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _RESEARCH / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"研究模块装载失败：{name}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _load("e62_lib")
S2 = _load("step2_maps")


def test_devig_simple_golden() -> None:
    # 两向：1/2 : 1/4 → 归一 (2/3, 1/3)
    assert L.devig_simple([2.0, 4.0]) == pytest.approx([2 / 3, 1 / 3])
    # 三向：0.5 : 1/3 : 4/15 → 和 1.1 → (5/11, 10/33, 4/16.5)
    assert L.devig_simple([2.0, 3.0, 3.75]) == pytest.approx(
        [0.45454545454545453, 0.303030303030303, 0.2424242424242424]
    )
    # 哨兵价（≤1.0）/缺腿 → None（读侧过滤红线）
    assert L.devig_simple([1.0, 4.0]) is None
    assert L.devig_simple([2.0, float("nan")]) is None


def test_devig_equal_margin_and_vig_band_golden() -> None:
    odds = [1.9, 3.25, 3.4]
    # raw = (10/19, 4/13, 5/17)，over=1.1281…；等额减 (over−1)/3 后归一
    assert L.devig_equal_margin(odds) == pytest.approx(
        [0.4836072080654124, 0.26498372628403594, 0.25140906565055177]
    )
    # 抽水带=双法差（实现层约定 #8）：主向 1.71pp 量级；两法各自 Σ≡1
    band = L.vig_shape_band(odds)
    assert band is not None
    assert band == pytest.approx(
        [0.017067203843330936, 0.007762737722719404, 0.009304466120611421]
    )
    assert sum(L.devig_simple(odds)) == pytest.approx(1.0)
    assert sum(L.devig_equal_margin(odds)) == pytest.approx(1.0)


def test_odds_band_edges() -> None:
    assert L.odds_band(1.01) == 0
    assert L.odds_band(1.49) == 0
    assert L.odds_band(1.5) == 1
    assert L.odds_band(2.499) == 2
    assert L.odds_band(2.5) == 3
    assert L.odds_band(4.99) == 4
    assert L.odds_band(5.0) == 5
    assert L.odds_band(7.99) == 5
    assert L.odds_band(8.0) == 6
    assert L.odds_band(51.0) == 6
    # 带外（≤1.0 哨兵价/非有限）→ None（close_alignment 哨兵红线同线）
    assert L.odds_band(1.0) is None
    assert L.odds_band(0.99) is None
    assert L.odds_band(float("inf")) is None


def test_window_mapping() -> None:
    # 三年滑窗：Y..Y+2（实现层约定 #5）
    assert tuple(range(2016, 2024)) == L.WINDOW_START_YEARS
    assert L.window_of(2016) == 0
    assert L.window_of(2018) == 0
    assert L.window_of(2019) == 1
    assert L.window_of(2025) == 7
    assert L.window_of(2015) is None
    assert L.window_of(2026) is None
    assert L.window_center(0) == 2017
    assert L.window_center(7) == 2024


def test_weighted_ls_exact_recovery() -> None:
    # 两方程两未知精确回收：a=0.55, b=0.35
    eqs = [
        ((1.0, 0.0), 0.55, 3.0),
        ((0.75, 0.25), 0.5, 5.0),
    ]
    assert L.weighted_ls(eqs) == pytest.approx((0.55, 0.35))
    # 系数同向量（秩亏）→ None
    assert L.weighted_ls([((1.0, 0.0), 0.55, 3.0), ((1.0, 0.0), 0.6, 5.0)]) is None
    assert L.weighted_ls([((1.0, 0.0), 0.55, 3.0)]) is None


def test_sharp_hhad_ladder() -> None:
    # 真值 a=P(m≥L)=0.55, b=P(m≥L+1)=0.35 → π(L−0.5)=0.55 / π(L−0.25)=0.5 /
    # π(L)=0.45；g=−1 ⇒ L=+1（线 0.5/0.75/1.0）
    panel = {0.5: (0.55, 4), 0.75: (0.5, 6), 1.0: (0.45, 5)}
    out = L.sharp_hhad_from_ah(panel, -1.0)
    assert out is not None
    way, resid = out
    assert way == pytest.approx([0.35, 0.2, 0.45])
    assert sum(way) == pytest.approx(1.0)
    assert resid == pytest.approx(0.0)  # 自洽面板零残差
    # 单线（秩亏）→ None
    assert L.sharp_hhad_from_ah({0.5: (0.55, 4)}, -1.0) is None
    # 护栏：LS 解出 b>a（面板自相矛盾）→ None
    bad = {0.5: (0.2, 4), 0.75: (0.9, 6)}
    assert L.sharp_hhad_from_ah(bad, -1.0) is None
    # g=+1 ⇒ L=−1（线 −1.5/−1.25/−1.0）
    panel2 = {-1.5: (0.62, 4), -1.25: (0.6, 6), -1.0: (0.58, 5)}
    # a=0.62, b=0.54：胜=P(m>−1)=0.54 平=0.08 负=0.38
    out2 = L.sharp_hhad_from_ah(panel2, 1.0)
    assert out2 is not None
    assert out2[0][1] == pytest.approx(0.08)
    assert sum(out2[0]) == pytest.approx(1.0)
    # 非自洽面板（≥3 线过定）：残差>0 如实返回（诊断非门）
    # a=0.55、b=0.35 时前两式成立（0.75·0.55+0.25·0.35=0.50），第三式
    # 0.5·0.55+0.5·0.35=0.45≠0.40 → LS 残差≈5pp，护栏仍过
    panel3 = {0.5: (0.55, 4), 0.75: (0.5, 4), 1.0: (0.4, 4)}
    out3 = L.sharp_hhad_from_ah(panel3, -1.0)
    assert out3 is not None
    assert out3[1] > 0.01
    # 恰定但护栏炸（b<0）→ None
    panel4 = {0.5: (0.55, 4), 0.75: (0.4, 4)}
    assert L.sharp_hhad_from_ah(panel4, -1.0) is None


def test_sharp_ttg_ladder() -> None:
    # 真值 u=P(T≥3)=0.75, v=P(T≥4)=0.45：线 2.5→0.75 / 2.75→0.675 / 3.0→0.6
    # （0.75·u+0.25·v=0.675；0.5·u+0.5·v=0.6）→ P(T=3)=u−v=0.30
    panel = {2.5: (0.75, 4), 2.75: (0.675, 6), 3.0: (0.6, 5)}
    assert L.sharp_ttg_bracket(3, panel) == pytest.approx(0.30)
    # 档 0 / 档 7 单线：P(T=0)=1−π_ou(0.5)；P(T≥7)=π_ou(6.5)
    assert L.sharp_ttg_bracket(0, {0.5: (0.92, 4)}) == pytest.approx(0.08)
    assert L.sharp_ttg_bracket(7, {6.5: (0.05, 3)}) == pytest.approx(0.05)
    # 窗内仅一条线（列剪枝后秩亏）→ None
    assert L.sharp_ttg_bracket(4, {3.5: (0.6, 4)}) is None
    # 护栏：u<v → None
    assert L.sharp_ttg_bracket(5, {4.5: (0.3, 4), 5.0: (0.6, 4)}) is None


def test_ols_slope_and_series() -> None:
    assert L.ols_slope([1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 3.0, 4.0]) == pytest.approx(1.0)
    assert L.ols_slope([1.0, 2.0], [1.0, 1.0]) == pytest.approx(0.0)
    assert L.ols_slope([1.0], [1.0]) is None
    out = L.series_slope({0: 5.0, 1: 4.0, 2: 4.5, 3: 3.0, 4: 3.5})
    assert out is not None
    assert out["slope"] == pytest.approx(-0.4)
    assert out["n_windows"] == 5
    assert out["delta"] == pytest.approx(-1.5)
    # 有效窗 <4 → 无斜率（实现层约定 #6）
    assert L.series_slope({0: 5.0, 1: 4.0, 2: 4.5}) is None


def test_sign_guard() -> None:
    assert L.sign(1e-9) == 1
    assert L.sign(-0.5) == -1
    assert L.sign(0.0) == 0
    assert L.sign(1e-13) == 0


def test_explode_triple_cell_construction() -> None:
    # 格构造金值：一场 had（票面 close 1.9/3.25/3.4）→ 三观测、带 [1,3,3]
    # （1.9∈[1.5,2.0)=带1；3.25/3.4∈[2.5,3.5)=带3）
    row = {
        "league": "英超",
        "year": 2023,
        "odds": [1.9, 3.25, 3.4],
        "pi_jc": L.devig_simple([1.9, 3.25, 3.4]),
        "pi_sharp": [0.5, 0.25, 0.25],
        "vig_band": L.vig_shape_band([1.9, 3.25, 3.4]),
        "pool": 1,
    }
    obs = S2.explode_triple([row], "had")
    assert len(obs) == 3
    assert [o["band"] for o in obs] == [1, 3, 3]
    assert [o["year"] for o in obs] == [2023, 2023, 2023]
    # 主向：π_JC≈0.46654 vs sharp 0.5 → tilt≈−3.35pp / |gap| 同幅
    assert obs[0]["tilt"] == pytest.approx((0.4665400042220815 - 0.5) * 100)
    assert obs[0]["abs_gap"] == pytest.approx(abs(0.4665400042220815 - 0.5) * 100)
    assert obs[0]["pool"] == 1
    # 三向 tilt 和 ≡ 0（Σπ_JC≡Σπ_sharp≡1 恒等式推论）
    assert sum(o["tilt"] for o in obs) == pytest.approx(0.0, abs=1e-9)
    # 哨兵价向（1.0）→ 带外剔除留痕
    row_bad = dict(row, odds=[1.0, 3.25, 3.4])
    obs_bad = S2.explode_triple([row_bad], "had")
    assert len(obs_bad) == 2


def test_explode_ttg_bracket_gate() -> None:
    # ttg：仅识别档产观测（该档两条 OU 界线在）
    row = {
        "league": "英超",
        "year": 2023,
        "sp": [8.5, 4.0, 3.15, 3.65, 4.2, 6.0, 9.5, 15.0],
        "pi_jc": [0.1] * 8,
        "sharp_sp": [None, 0.11, 0.12, None, None, None, None, None],
        "pool": 0,
    }
    obs = S2.explode_ttg([row])
    assert len(obs) == 2
    assert all(o["playtype"] == "ttg" for o in obs)
    assert obs[0]["tilt"] == pytest.approx((0.1 - 0.11) * 100)


def test_map1_slope_and_no_narrowing_flag() -> None:
    # 构造单格两窗序列：窗 0..4 观测递减 → 斜率<0（收窄）；递增格 → 无收窄旗
    def obs_for(year: int, gap: float) -> dict:
        return {
            "league": "英超",
            "band": 0,
            "playtype": "had",
            "year": year,
            "abs_gap": gap,
            "tilt": -gap,
            "vig": 1.0,
            "pool": 0,
            "pool_tilt": None,
        }

    obs = []
    for i, y in enumerate((2016, 2017, 2018, 2020, 2021, 2022, 2023, 2024, 2025)):
        for _ in range(L.N_FLOOR_CELL_WINDOW):
            obs.append(obs_for(y, 5.0 - 0.5 * i if i < 4 else 3.0 + 0.25 * (i - 4)))
    m1 = S2.build_map1(obs)
    cell = m1["cells"][("英超", 0, "had")]
    assert cell["slope"] is not None
    assert cell["slope"]["slope"] < 0.0
    assert cell["no_narrowing"] is False
    obs_up = []
    for i, y in enumerate((2016, 2017, 2018, 2020, 2021, 2022, 2023, 2024, 2025)):
        for _ in range(L.N_FLOOR_CELL_WINDOW):
            obs_up.append(obs_for(y, 3.0 + 0.25 * i))
    cell_up = S2.build_map1(obs_up)["cells"][("英超", 0, "had")]
    assert cell_up["slope"] is not None
    assert cell_up["slope"]["slope"] > 0.0
    assert cell_up["no_narrowing"] is True


def test_map2_excess_shading_criterion() -> None:
    # 超额遮蔽判准（实现层约定 #10）：同向且 mean|tilt| > 抽水带
    def make(pool: int, tilt: float) -> dict:
        return {
            "league": "英超",
            "band": 0,
            "playtype": "had",
            "year": 2023,
            "abs_gap": abs(tilt),
            "tilt": tilt,
            "vig": 1.0,  # 抽水带 1pp
            "pool": pool,
            "pool_tilt": tilt if pool else None,
        }

    obs = [make(1, -3.0) for _ in range(40)]
    cells = S2.build_map2(obs)["cells"]
    c = cells[0]
    assert c["mean_tilt_pp"] == pytest.approx(-3.0)
    assert c["mean_abs_gap_pp"] == pytest.approx(3.0)
    assert c["mean_vig_band_pp"] == pytest.approx(1.0)
    assert c["shade_dir"] == -1
    assert c["pub_dir"] == -1  # P0 代理偏差同向（半机械红线在案）
    assert c["excess_shading"] is True
    # 幅度未越带 → 非超额
    obs2 = [make(1, -0.8) for _ in range(40)]
    assert S2.build_map2(obs2)["cells"][0]["excess_shading"] is False
    # 池子面样本 <30 → 公众方向缺（0）→ 非同向 → 非超额
    obs3 = [make(1, -3.0) for _ in range(29)] + [make(0, -3.0) for _ in range(11)]
    c3 = S2.build_map2(obs3)["cells"][0]
    assert c3["pub_dir"] == 0
    assert c3["excess_shading"] is False


def test_constants_frozen() -> None:
    # 冻结常量防漂移：七带/八窗/地板
    assert len(L.ODDS_BANDS) == 7
    assert L.ODDS_BANDS[0] == (1.0, 1.5)
    assert math.isinf(L.ODDS_BANDS[-1][1])
    assert len(L.WINDOW_START_YEARS) == 8
    assert L.N_FLOOR_CELL_WINDOW == 30
    assert L.N_FLOOR_POOL_CELL == 30
    assert L.MIN_WINDOWS_FOR_SLOPE == 4
    assert L.MIN_CONSENSUS_BOOKS == 3
    assert L.TTG_BRACKETS == (0, 1, 2, 3, 4, 5, 6, 7)
    assert L.OU_HALF_LINES == (0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5)
