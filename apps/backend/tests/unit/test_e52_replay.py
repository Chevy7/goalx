"""票 17 E-52 历史回放脚本（docs/plans 研究件）的单元测试。

覆盖任务书要求的测试面：冻结金值钉死（复现门常量=prereg §0.3 逐字）、
恒等式内检（two-way 分解可逆/对照权和为零/Σd≡0 构造）、判据常量逐字
（|t|>3、4/5 同号、BH 0.05、z>2、EM-1 地板 200/200/100、共识 ≥5）、
Shin 式与 E-40 标量实现逐位一致（首跑笔误的防回归）、合成面板端到端
（注入交互→发现；无信号→零候选）。
"""

import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "docs/plans/feature-mining-20261115/research/17-e52-replay/replay.py"


def _load_replay():
    spec = importlib.util.spec_from_file_location("fm17_replay", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def replay():
    return _load_replay()


# --- 冻结常量逐字（prereg §0.3/§1.3/§3.1/§3.2/§9） ---------------------------


def test_gold_pins_reproduce_ticket05_face(replay) -> None:
    # 复现门金值（prereg §0.3）：票 05 面金值逐位
    assert replay.GOLD_INVALID_ODDS_ROWS == 64
    assert replay.GOLD_BOUNDARY_ROWS == 20_941
    assert replay.GOLD_FACE_ROWS == 8_470_926  # 8.47M 级钉值
    assert replay.GOLD_MIN_CELL_COVERAGE == 0.987
    assert replay.GOLD_N_LEAGUES == 14


def test_frozen_gates_literal(replay) -> None:
    # §9-⑨ 门槛冻结逐字：发现 |t|>3+4/5 同号/验证 BH 0.05/确认 z>2/地板 200/200/100
    assert replay.DISCOVERY_T_GATE == 3.0
    assert (replay.PERSIST_MIN, replay.PERSIST_OF) == (4, 5)
    assert replay.BH_ALPHA == 0.05
    assert replay.CONFIRM_Z_GATE == 2.0
    assert replay.SUPPLY_FLOOR == {
        "search": 200,
        "validation": 200,
        "confirmation": 100,
    }
    assert replay.CONSENSUS_MIN_BOOKS == 5
    assert replay.MDE80_K == 2.802
    assert replay.E05_REFERENCE_NATS == 0.0087
    assert replay.TAU_GRID == (0.05, 0.10, 0.20)


def test_window_partition_522_and_exclusions(replay) -> None:
    # §3.1 三窗 5/2/2；1617/2627 排除
    assert tuple(replay.SEARCH_SEASONS) == (
        "2017-18",
        "2018-19",
        "2019-20",
        "2020-21",
        "2021-22",
    )
    assert tuple(replay.VAL_SEASONS) == ("2022-23", "2023-24")
    assert tuple(replay.CONF_SEASONS) == ("2024-25", "2025-26")
    assert set(replay.ALL_SEASONS) == set(
        replay.SEARCH_SEASONS + replay.VAL_SEASONS + replay.CONF_SEASONS
    )
    assert "2016-17" not in replay.ALL_SEASONS
    assert replay.SEASON_2627 not in replay.ALL_SEASONS
    assert replay.SEASON_2627 == "2026-27"


# --- 恒等式内检（§1.2/§1.5） ---------------------------------------------------


def test_two_way_interaction_row_col_sums_zero_and_invertible(replay) -> None:
    rng = np.random.default_rng(11)
    means = rng.normal(0, 0.01, size=(8, 14))
    eps = replay.two_way_interaction(means)
    assert np.allclose(eps.sum(axis=1), 0.0, atol=1e-14)
    assert np.allclose(eps.sum(axis=0), 0.0, atol=1e-14)
    # 可逆：d̄ = μ̂ + ν̂ + ε̂
    recon = (
        eps
        + means.mean(axis=1, keepdims=True)
        + means.mean(axis=0, keepdims=True)
        - means.mean()
    )
    assert np.allclose(recon, means, atol=1e-14)


def test_contrast_weights_sum_zero_and_match_decomposition(replay) -> None:
    # 对照权和≡0（grand mean 不泄漏）且 W@means ≡ two_way(means)
    w = replay.contrast_weights(3, 5, 8, 14)
    assert math.isclose(float(w.sum()), 0.0, abs_tol=1e-15)
    rng = np.random.default_rng(12)
    means = rng.normal(0, 0.02, size=(8, 14))
    eps = replay.two_way_interaction(means)
    for b in range(8):
        for lg in range(14):
            w = replay.contrast_weights(b, lg, 8, 14)
            assert math.isclose(
                float((w * means).sum()), float(eps[b, lg]), abs_tol=1e-15
            )


def test_eps_stats_dual_path_and_positive_se(replay) -> None:
    rng = np.random.default_rng(13)
    n_per_cell = 40
    cells = np.repeat(np.arange(112), n_per_cell)
    rng.shuffle(cells)
    vals = rng.normal(0.001, 0.02, size=cells.size)
    clusters = rng.integers(0, 5, size=cells.size)  # 5 季
    eps, se, stat = replay.eps_stats(vals, cells, clusters)
    assert np.all(se > 0)
    assert np.all(np.isfinite(stat))
    means = np.bincount(cells, weights=vals, minlength=112) / np.bincount(
        cells, minlength=112
    )
    assert np.allclose(
        eps, replay.two_way_interaction(means.reshape(8, 14)).ravel(), atol=1e-14
    )


def test_eps_stats_empty_cell_fails_loud(replay) -> None:
    cells = np.zeros(10, dtype=int)
    vals = np.ones(10)
    clusters = np.array([0, 0, 1, 1, 2, 2, 3, 3, 4, 4])
    with pytest.raises(SystemExit, match="空格"):
        replay.eps_stats(vals, cells, clusters)


def test_shin_probs_match_e40_scalar_formula(replay) -> None:
    """Shin 式与 E-40 run_route_a.shin_probs 标量实现逐位一致（首跑笔误防回归：
    平方项必须在原始隐含概率 r²/Σr 上，非归一 π）。"""
    import math as _math

    def e40_shin(h: float, d: float, a: float) -> tuple[float, float, float]:
        raw = [1.0 / h, 1.0 / d, 1.0 / a]
        total = sum(raw)
        if total <= 1.0 + 1e-12:
            return (raw[0] / total, raw[1] / total, raw[2] / total)

        def probs_at(z: float) -> list[float]:
            return [
                (_math.sqrt(z * z + 4.0 * (1.0 - z) * r * r / total) - z)
                / (2.0 * (1.0 - z))
                for r in raw
            ]

        lo, hi = 0.0, 0.9999
        for _ in range(200):
            mid = (lo + hi) / 2
            if sum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        probs = probs_at((lo + hi) / 2)
        s = sum(probs)
        return (probs[0] / s, probs[1] / s, probs[2] / s)

    for triple in (
        (2.0, 3.4, 3.6),
        (1.25, 5.0, 12.0),
        (2.5, 3.1, 2.8),
        (1.01, 1.01, 25.0),
    ):
        got = replay.shin_probs(
            np.array([triple[0]]), np.array([triple[1]]), np.array([triple[2]])
        )[0]
        want = e40_shin(*triple)
        assert np.allclose(got, want, atol=1e-9), (triple, got, want)
        assert math.isclose(float(got.sum()), 1.0, abs_tol=1e-12)


def test_shin_direction_favourite_up_longshot_down(replay) -> None:
    ps = replay.shin_probs(np.array([1.25]), np.array([5.0]), np.array([12.0]))[0]
    raw = np.array([1 / 1.25, 1 / 5.0, 1 / 12.0])
    simple = raw / raw.sum()
    assert ps[0] > simple[0]  # FLB 反向装载：热门升
    assert ps[2] < simple[2]  # 冷门降


def test_shin_no_overround_degenerates_to_simple(replay) -> None:
    ps = replay.shin_probs(np.array([4.0]), np.array([4.0]), np.array([4.0]))[0]
    assert np.allclose(ps, [1 / 3, 1 / 3, 1 / 3], atol=1e-12)


# --- 单侧/条件化/聚类读数纯函数 ------------------------------------------------


def test_one_sided_p_direction(replay) -> None:
    assert replay.one_sided_p(2.0, 1) == pytest.approx(0.02275, abs=1e-5)
    assert replay.one_sided_p(2.0, -1) == pytest.approx(0.97725, abs=1e-5)
    assert replay.one_sided_p(-2.0, -1) == pytest.approx(0.02275, abs=1e-5)


def test_cond_probs_lambda_zero_is_baseline_and_normalized(replay) -> None:
    rng = np.random.default_rng(21)
    base = rng.dirichlet([3, 3, 3], size=100)
    zf = rng.normal(0, 1, size=(100, 3))
    q0 = replay.cond_probs(np.log(base), zf, 0.0)
    assert np.allclose(q0, base, atol=1e-12)
    q1 = replay.cond_probs(np.log(base), zf, 0.2)
    assert np.allclose(q1.sum(axis=1), 1.0, atol=1e-12)
    assert q1[0, np.argmax(zf[0])] > base[0, np.argmax(zf[0])]  # 偏差向拉动


def test_clustered_mean_reading_se_at_least_plain_iid(replay) -> None:
    # 正相关簇（每簇同值重复）→ 聚类 SE 显著大于 iid SE
    rng = np.random.default_rng(22)
    delta = np.repeat(rng.normal(0.001, 0.01, size=500), 8)
    clusters = np.repeat(np.arange(500), 8)
    reading = replay.clustered_mean_reading(delta, clusters)
    se_iid = float(np.std(delta, ddof=1) / math.sqrt(delta.size))
    assert reading["se_cl"] > 2 * se_iid
    # 单点每簇（iid 形态）→ 聚类 SE ≈ iid SE；p=正态单侧
    delta2 = rng.normal(0.001, 0.01, size=2000)
    reading2 = replay.clustered_mean_reading(delta2, np.arange(2000))
    se_iid2 = float(np.std(delta2, ddof=1) / math.sqrt(2000))
    assert reading2["se_cl"] == pytest.approx(se_iid2, rel=0.01)
    assert reading2["p_cl"] == pytest.approx(
        float(stats.norm.sf(reading2["z"])), rel=1e-12
    )


def test_dm1_and_plain_t_directions(replay) -> None:
    rng = np.random.default_rng(23)
    delta = rng.normal(0.002, 0.01, size=5000)
    dm = replay.dm1_reading(delta)
    pt = replay.plain_t_reading(delta)
    assert pt["mean"] > 0  # 正改善方向
    assert pt["p_t"] < 0.5
    assert dm["p_dm"] < 0.5


def test_cell_ll_stats_known_case(replay) -> None:
    # 全 112 格面：格 0 = [1, 2, 3]（mean 2, sd 1, se=1/√3）；格 1 = 常数 5；
    # 其余格填 0（格统计遍历全部 112 格——空格 fail-loud 属生产面行为）
    cells = np.concatenate([np.repeat(np.arange(112), 3)])
    vals = np.zeros(112 * 3)
    vals[:3] = [1.0, 2.0, 3.0]
    vals[3:6] = 5.0
    cnts, means, se, t = replay.cell_ll_stats(vals, cells)
    assert cnts[0] == 3
    assert math.isclose(means[0], 2.0)
    assert math.isclose(se[0], 1.0 / math.sqrt(3.0), rel_tol=1e-12)
    assert math.isclose(t[0], 2.0 * math.sqrt(3.0), rel_tol=1e-12)
    assert math.isclose(se[1], 0.0, abs_tol=1e-15)  # sd=0 → t 折 0
    assert t[1] == 0.0
    assert cnts.min() == 3  # 无空格（空格走 fail-loud 分支）


def test_season_icc_extremes(replay) -> None:
    rng = np.random.default_rng(24)
    # 全 112 格面（函数逐格遍历）；每格每季 12 行
    cells = np.repeat(np.arange(112), 60)
    seasons = np.tile(np.repeat(np.arange(5), 12), 112)
    # 季间完全分离 → 高 ICC
    vals_sep = (seasons % 5) * 10.0 + rng.normal(0, 0.01, size=cells.size)
    icc_hi = replay.season_icc(vals_sep, cells, seasons)
    # 无季间结构 → 低 ICC
    vals_flat = rng.normal(0, 1, size=cells.size)
    icc_lo = replay.season_icc(vals_flat, cells, seasons)
    assert float(np.median(icc_hi)) > 0.9
    assert float(np.median(icc_lo)) < 0.1


# --- BH 双分母接线（multiple_testing.py 消费面） -------------------------------


def test_bh_report_no_show_removed_and_survivor_by_supply(replay) -> None:
    rows = [
        {"key": "a", "p": 1.0, "n": 0},  # no-show：供给 0 → 剔除留痕
        {"key": "b", "p": 0.001, "n": 500},  # 供给达标 → 幸存
        {"key": "c", "p": 0.9, "n": 500},
    ]
    out = replay.bh_report(rows)
    assert out["m_full"] == 3
    assert out["m_filtered"] == 2
    assert out["survivors"] == ["b"]
    assert [r[0] for r in out["removed"]] == ["a"]


# --- 合成面板端到端：注入交互→发现；零信号→零候选 ------------------------------


def _synth_panel(replay, *, inject: tuple[int, int, int] | None, eps_pp: float = 0.3):
    """合成面板：8 书×14 联赛×9 季×每格每季 260 场；可注入一格交互偏移。

    构造：共识=均匀 1/3，d=书−共识（Σ_o d≡0 保持）；注入格在搜索窗 5 季
    方向 direction 加 eps、另两向各减 eps/2。
    """
    rng = np.random.default_rng(20261115)
    per_cell_season = 260
    n_rows = 8 * 14 * 9 * per_cell_season
    book = np.repeat(np.tile(np.arange(8), 14 * 9), per_cell_season)
    league = np.repeat(np.tile(np.repeat(np.arange(14), 8), 9), per_cell_season)
    season = np.repeat(np.arange(9), 8 * 14 * per_cell_season)
    cell = book * 14 + league
    match = np.arange(n_rows)  # 每行独立场（合成面无需复用场）
    d = rng.normal(0, 0.02, size=(n_rows, 3))
    d[:, 2] = -d[:, 0] - d[:, 1]  # Σ_o d ≡ 0 构造
    if inject is not None:
        b, lg, direction = inject
        sel = (book == b) & (league == lg) & (season < 5)
        others = [o for o in range(3) if o != direction]
        d[sel, direction] += eps_pp / 100.0
        for o in others:
            d[sel, o] -= eps_pp / 200.0
    cons = np.full_like(d, 1.0 / 3.0)
    return replay.Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=np.zeros(n_rows, dtype=np.int64),
        outcome=rng.integers(0, 3, size=n_rows),
        boundary=np.zeros(n_rows, dtype=bool),
        p=cons + d,
        loo=cons,
        league_names=tuple(f"L{i}" for i in range(14)),
        label="synthetic",
    )


def test_discovery_finds_injected_interaction(replay) -> None:
    panel = _synth_panel(replay, inject=(3, 5, 0))
    out = replay.run_hd1_discovery(panel)
    keys = [c["key"] for c in out["candidates"]]
    assert f"F1|{replay.ca.TOP8_BOOK_NAMES[3]}|L5|H" in keys
    cand = next(c for c in out["candidates"] if c["key"].endswith("|L5|H"))
    # ε̂ 期望 = 0.3×(1−1/14−1/8+1/112)=0.244pp（分解减行/列/总均值）+ 格噪声
    assert cand["eps_search_pp"] == pytest.approx(0.244, abs=0.08)
    # 同号 ≥4/5（逐季 ε̂ 噪声 SE≈0.12pp vs 信号 0.24pp——钉种子确定性落 4/5 或 5/5）
    assert cand["seasons_same_sign"] in ("4/5", "5/5")


def test_discovery_null_panel_few_candidates_and_zero_bh_survivors(replay) -> None:
    panel = _synth_panel(replay, inject=None)
    out = replay.run_hd1_discovery(panel)
    # 发现门=名义 |t|>3（季聚类 4 df，p(|t|>3)≈0.04）+同号——零信号下允许零星
    # 假候选（EM-1 架构：发现松、验证 BH/确认收紧）
    assert out["n_candidates"] <= 15
    replay.run_hd1_validation(panel, out)
    rows = [
        {"key": c["key"], "p": c["p"], "n": c["n_validation"]}
        for c in out["candidates"]
    ]
    family = replay.bh_report(rows) if rows else {"survivors": [], "m_full": 0}
    # 零信号+验证窗独立噪声 → BH q=0.05 幸存应为空（钉种子确定性）
    assert family["survivors"] == []


def test_hd3_validation_detects_injected_book_edge(replay) -> None:
    rng = np.random.default_rng(31)
    # 全 112 格：格 0 注入 −0.01 nats 优势（其余格零均值噪声）
    per_cell = 800
    cells = np.repeat(np.arange(112), per_cell)
    ll_diff = rng.normal(0, 0.05, size=cells.size)
    ll_diff[cells == 0] -= 0.01
    cnts, _, _, t = replay.cell_ll_stats(ll_diff, cells)
    p = float(stats.t.cdf(t[0], cnts[0] - 1))
    assert p < 0.001  # 注入 −0.01 nats 优势应被检出（功效闭式内检）
    p_null = float(stats.t.cdf(t[1], cnts[1] - 1))
    assert p_null > 0.05  # 零格不误报（单点）


def test_verdicts_words_per_section6(replay) -> None:
    chain = {
        "hd1": {"candidates": []},
        "hd2": {
            "validation": {
                "mde80_nats": 0.0009,
                "p_clustered": 0.37,
                "n": 70205,
            }
        },
        "hd3": {
            "index": [
                {"key": f"F3|b{i}", "mde80_nats": 0.003, "p": 0.4} for i in range(6)
            ]
        },
        "hd3_confirmation": [],
        "hd2_confirmation": None,
        "family": {"survivors": []},
    }
    v = replay.verdicts(chain)
    assert v["F1"].startswith("方向B")
    assert v["F2"].startswith("无效")
    assert v["F3"].startswith("无效")
    assert "只测不押" in v
    # F2 功效不足 → 无法识别（判决词分立）
    chain["hd2"]["validation"]["mde80_nats"] = 0.02
    v2 = replay.verdicts(chain)
    assert v2["F2"].startswith("无法识别")
