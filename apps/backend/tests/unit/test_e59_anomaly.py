"""票 26 E-59 风格残差异常脚本（docs/plans 研究件）的单元测试。

覆盖任务书要求的测试面：冻结金值钉死（复现门四道金值=prereg §4「同
E-52 执行」逐字）、**μ̂ PIT 断言**（红线：μ̂ 只用过去季——未来突变不变
早期残差、expanding 均值逐位、≥2 有数据过去季、首两季只建基线）、
恒等式（Σ_o a≡0 继承）、仪器纯函数（截尾均值/中位共识/条件化/分层 z/
两样本 z/符号检验）、BH 双分母接线（no-show 剔除留痕）、合成面板端到端
（注入异常方向信号→H-A2 检出；零信号→零幸存）与判决词两向。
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
    _REPO / "docs/plans/feature-mining-20261115/research/26-e59-anomaly/anomaly.py"
)


def _load_anomaly():
    spec = importlib.util.spec_from_file_location("fm26_anomaly", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def anomaly_mod():
    return _load_anomaly()


# --- 冻结常量逐字（prereg §4 + E-52 面金值） -----------------------------------


def test_gold_pins_reproduce_ticket05_face(anomaly_mod) -> None:
    # 复现门四道金值（任务书：8,470,926/64/20,941/最小格 0.9874 线）
    assert anomaly_mod.GOLD_FACE_ROWS == 8_470_926  # 8.47M 级钉值
    assert anomaly_mod.GOLD_INVALID_ODDS_ROWS == 64
    assert anomaly_mod.GOLD_BOUNDARY_ROWS == 20_941
    assert anomaly_mod.GOLD_MIN_CELL_COVERAGE == 0.987
    assert anomaly_mod.GOLD_N_LEAGUES == 14


def test_frozen_gates_literal(anomaly_mod) -> None:
    # prereg §1/§2/§4 门槛逐字：PIT ≥2 过去季/K≥3/BH 0.05/m_full=4/地板 200
    assert anomaly_mod.PIT_MIN_PAST_SEASONS == 2
    assert anomaly_mod.RESIDUAL_START_IDX == 2
    assert anomaly_mod.K_MIN_BOOKS == 3
    assert anomaly_mod.BH_ALPHA == 0.05
    assert anomaly_mod.SUPPLY_FLOOR == 200
    assert anomaly_mod.CONSENSUS_MIN_BOOKS == 5
    assert anomaly_mod.TAU_GRID == (0.05, 0.10, 0.20)
    assert anomaly_mod.CONFIRM_Z_GATE == 2.0
    assert anomaly_mod.MDE80_K == 2.802
    assert anomaly_mod.E05_REFERENCE_NATS == 0.0087
    assert anomaly_mod.TRIM_FRACTION == 0.20


def test_windows_e52_boundaries_with_pit_residual_start(anomaly_mod) -> None:
    # 窗边界=E-52 逐位（验证/确认窗对账）；搜索窗=残差季 ∩ E-52 搜索窗
    assert anomaly_mod.RESIDUAL_SEASONS == ("2019-20", "2020-21", "2021-22")
    assert anomaly_mod.VAL_SEASONS == ("2022-23", "2023-24")
    assert anomaly_mod.CONF_SEASONS == ("2024-25", "2025-26")
    assert set(anomaly_mod.ALL_SEASONS) == set(
        anomaly_mod.SEARCH_SEASONS + anomaly_mod.VAL_SEASONS + anomaly_mod.CONF_SEASONS
    )
    assert "2016-17" not in anomaly_mod.ALL_SEASONS
    assert anomaly_mod.SEASON_2627 not in anomaly_mod.ALL_SEASONS


# --- μ̂ PIT 断言（红线钉死面） ---------------------------------------------------


def _pit_synth(
    anomaly_mod, n_cells: int = 4, n_seasons: int = 6, per: int = 30, seed: int = 1
):
    rng = np.random.default_rng(seed)
    cells = np.repeat(np.tile(np.arange(n_cells), n_seasons), per)
    seasons = np.repeat(np.arange(n_seasons), n_cells * per)
    d = rng.normal(0.0, 0.02, size=(cells.size, 3))
    d[:, 2] = -d[:, 0] - d[:, 1]  # Σ_o d≡0 构造
    return d, cells, seasons


def test_pit_mu_is_expanding_mean_of_past_seasons_only(anomaly_mod) -> None:
    # expanding 逐位：μ̂(s) = 该格 s 之前全部季 d 的均值（暴力对照）
    d, cells, seasons = _pit_synth(anomaly_mod, n_cells=3, n_seasons=6, per=12, seed=2)
    mu, ok = anomaly_mod.pit_baselines(d, cells, seasons, 6)
    for s in range(2, 6):
        sel = seasons == s
        for c in range(3):
            i = np.flatnonzero(sel & (cells == c))[0]
            past = (cells == c) & (seasons < s)
            assert np.allclose(mu[i], d[past].mean(axis=0), atol=1e-15)
            assert ok[i]


def test_pit_future_mutation_leaves_earlier_residuals_unchanged(anomaly_mod) -> None:
    # 红线断言：突变未来季数据 → 早期 μ̂/残差逐位不变（PIT 铁律）
    d, cells, seasons = _pit_synth(anomaly_mod, n_cells=3, n_seasons=6, per=10, seed=3)
    mu0, ok0 = anomaly_mod.pit_baselines(d, cells, seasons, 6)
    d2 = d.copy()
    d2[seasons >= 4] += np.array([0.05, -0.02, -0.03])  # 突变未来两季
    mu1, ok1 = anomaly_mod.pit_baselines(d2, cells, seasons, 6)
    early = seasons <= 3
    # 逐位不变（NaN=无基线行，位形也不得变）
    assert np.array_equal(mu0[early], mu1[early], equal_nan=True)
    assert np.array_equal(ok0[early], ok1[early])


def test_pit_first_two_seasons_never_residuals(anomaly_mod) -> None:
    # §1 铁律字面：首两季（1718/1819）只建基线不判读——恒无残差
    d, cells, seasons = _pit_synth(anomaly_mod, n_cells=2, n_seasons=6, per=8, seed=4)
    _, ok = anomaly_mod.pit_baselines(d, cells, seasons, 6)
    assert not ok[seasons == 0].any()
    assert not ok[seasons == 1].any()
    assert ok[seasons >= 2].all()  # 合成面每格每季皆有数据


def test_pit_requires_two_past_seasons_with_data(anomaly_mod) -> None:
    # 「≥2 个有数据过去季」：格只在 1819 起有数据 → 1920 无残差、2021 起
    d, cells, seasons = _pit_synth(anomaly_mod, n_cells=2, n_seasons=5, per=6, seed=5)
    late = (cells == 1) & (seasons == 0)  # 格 1 的 1718 行改为他格
    cells[late] = 0
    _, ok = anomaly_mod.pit_baselines(d, cells, seasons, 5)
    assert not ok[(cells == 1) & (seasons == 2)].any()  # 只有 1819 一个过去季
    assert ok[(cells == 1) & (seasons == 3)].any()  # 1819+1920 两个过去季


def test_pit_residual_sums_zero_by_construction(anomaly_mod) -> None:
    # 恒等式继承：Σ_o d≡0 ⇒ Σ_o μ̂≡0 ⇒ Σ_o a≡0
    d, cells, seasons = _pit_synth(anomaly_mod, n_cells=3, n_seasons=6, per=9, seed=6)
    mu, ok = anomaly_mod.pit_baselines(d, cells, seasons, 6)
    a = d[ok] - mu[ok]
    assert float(np.max(np.abs(a.sum(axis=1)))) < 1e-15


# --- 仪器纯函数 -----------------------------------------------------------------


def test_trimmed_mean_semantics(anomaly_mod) -> None:
    vals = np.array([1.0, 2.0, 3.0, 100.0, -100.0, 4.0, 5.0, 6.0])
    # 20% 截尾：每侧 ⌊0.2·8⌋=1 本 → 去掉 -100/100
    assert anomaly_mod.trimmed_mean(vals, 0.20) == pytest.approx(3.5)
    # K=3 退化普通均值
    assert anomaly_mod.trimmed_mean(np.array([1.0, 2.0, 6.0]), 0.20) == pytest.approx(
        3.0
    )


def test_median_and_consensus_from_odds(anomaly_mod) -> None:
    assert anomaly_mod.median_of([3.0, 1.0, 2.0]) == 2.0
    assert anomaly_mod.median_of([4.0, 1.0, 2.0, 3.0]) == 2.5
    # <5 书 → None（供给机械剔除）
    assert anomaly_mod.consensus_from_odds([(2.0, 3.4, 3.6)] * 4) is None
    cons = anomaly_mod.consensus_from_odds([(2.0, 3.4, 3.6)] * 5)
    inv = np.array([1 / 2.0, 1 / 3.4, 1 / 3.6])
    assert np.allclose(cons, inv / inv.sum(), atol=1e-15)
    # 中位→归一：赔率偏移被中位吸收（非均值）
    triples = [
        (2.0, 3.4, 3.6),
        (2.0, 3.4, 3.6),
        (2.0, 3.4, 3.6),
        (2.0, 3.4, 3.6),
        (9.9, 3.4, 3.6),
    ]
    assert np.allclose(
        anomaly_mod.consensus_from_odds(triples), inv / inv.sum(), atol=1e-15
    )


def test_cond_probs_lambda_zero_is_baseline(anomaly_mod) -> None:
    rng = np.random.default_rng(21)
    base = rng.dirichlet([3, 3, 3], size=50)
    zf = rng.normal(0, 1, size=(50, 3))
    q0 = anomaly_mod.cond_probs(np.log(base), zf, 0.0)
    assert np.allclose(q0, base, atol=1e-12)
    q1 = anomaly_mod.cond_probs(np.log(base), zf, 0.2)
    assert np.allclose(q1.sum(axis=1), 1.0, atol=1e-12)


def test_stratified_z_hand_case(anomaly_mod) -> None:
    # 手算：两联赛各 100 行、p̄=0.5；联赛 1 全主胜、联赛 2 半主胜
    y = np.array([1] * 100 + [1] * 50 + [0] * 50)
    probs = np.full(200, 0.5)
    strata = np.array(["L1"] * 100 + ["L2"] * 100)
    out = anomaly_mod.stratified_z(y, probs, strata)
    assert out["o"] == 150.0
    assert out["e"] == 100.0
    assert out["v"] == pytest.approx(200 * 0.25)
    assert out["z"] == pytest.approx(50.0 / math.sqrt(50.0))
    assert out["p"] == pytest.approx(float(stats.norm.sf(out["z"])), rel=1e-12)


def test_calibrated_binomial_and_sign_test(anomaly_mod) -> None:
    y = np.array([1] * 62 + [0] * 38)
    probs = np.full(100, 0.5)
    cb = anomaly_mod.calibrated_binomial(y, probs)
    assert cb["expected_w"] == 50.0
    assert cb["p"] == pytest.approx(float(stats.binom.sf(61, 100, 0.5)), rel=1e-12)
    # H-A4 符号检验：全胜 → p=0.5^n；半胜 → p≈0.5+
    assert anomaly_mod.sign_test_p(20, 20) == pytest.approx(0.5**20, rel=1e-12)
    assert anomaly_mod.sign_test_p(10, 20) == pytest.approx(
        float(stats.binom.sf(9, 20, 0.5))
    )


def test_two_sample_z_hand_case(anomaly_mod) -> None:
    r1 = np.full(50, 0.04)
    # 合并方差=0（两组各自常数）→ fail-loud（退化面）
    with pytest.raises(SystemExit, match="合并方差为零"):
        anomaly_mod.two_sample_z(r1, np.full(200, 0.0))
    r0 = np.full(200, 0.001)
    out = anomaly_mod.two_sample_z(r1, r0)
    assert out["diff"] == pytest.approx(0.039)
    assert out["p_two_sided"] < 0.001


def test_clustered_se_absorbs_within_match_replication(anomaly_mod) -> None:
    # H-A1 单元形态：场内复制行 → 聚类 SE=场级 SE（等 K 时逐位一致）
    rng = np.random.default_rng(22)
    delta_m = rng.normal(0.001, 0.01, size=400)
    k = 5
    delta = np.repeat(delta_m, k)
    clusters = np.repeat(np.arange(400), k)
    reading = anomaly_mod.clustered_mean_reading(delta, clusters)
    se_m = float(np.std(delta_m, ddof=1) / math.sqrt(400))
    assert reading["se_cl"] == pytest.approx(se_m, rel=1e-9)
    assert reading["mean"] == pytest.approx(float(delta_m.mean()), rel=1e-12)
    # 变 K：均值=按 K 加权的场级均值（聚类 SE 吸收场内复制）
    ks = rng.integers(3, 9, size=400)
    delta2 = np.repeat(delta_m, ks)
    clusters2 = np.repeat(np.arange(400), ks)
    reading2 = anomaly_mod.clustered_mean_reading(delta2, clusters2)
    assert reading2["mean"] == pytest.approx(
        float(np.average(delta_m, weights=ks)), rel=1e-12
    )
    assert reading2["se_cl"] == pytest.approx(se_m, rel=0.1)


# --- BH 双分母接线 + 判决词两向 ---------------------------------------------------


def test_family_bh_no_show_and_survivor(anomaly_mod) -> None:
    rows = [
        {"key": "H-A1", "p": 0.9, "n": 5000},
        {"key": "H-A2", "p": 0.001, "n": 5000},
        {"key": "H-A3", "p": 0.003, "n": 150},  # 供给未达 200 → no-show
        {"key": "H-A4", "p": 0.9, "n": 3000},
    ]
    out = anomaly_mod.family_bh(rows)
    assert out["m_full"] == 4
    assert out["m_filtered"] == 3
    assert "H-A2" in out["survivors"]
    assert [r[0] for r in out["removed"]] == ["H-A3"]
    v = anomaly_mod.verdicts(out)
    assert v["direction"] == "A"
    assert "候选信号" in v["verdict"]
    # 全阴 → 方向 B 双层阴性词
    out2 = anomaly_mod.family_bh(
        [
            {"key": "H-A1", "p": 0.4, "n": 5000},
            {"key": "H-A2", "p": 0.4, "n": 5000},
            {"key": "H-A3", "p": 0.4, "n": 500},
            {"key": "H-A4", "p": 0.4, "n": 3000},
        ]
    )
    v2 = anomaly_mod.verdicts(out2)
    assert v2["direction"] == "B"
    assert "一阶+二阶双层阴性" in v2["verdict"]
    assert "L-30" in v2["verdict"]


# --- 合成面板端到端（注入异常方向信号→检出；零信号→零幸存） -----------------------


def _synth_panel(anomaly_mod, *, signal: bool, seed: int = 20261126):
    """合成面板：8 书×2 联赛×9 季×每格每季 120 场（每场全 8 书）。

    d ~ N(0,σ)（Σ_o d≡0）；μ̂ PIT 后 a=d−μ̂；signal=True 时验证窗 a_H>0 行
    主胜概率抬升（异常方向→赛果方向的注入信号）；baseline 供 p̄_H=0.44。
    """
    rng = np.random.default_rng(seed)
    n_books, n_leagues, n_seasons, per = 8, 2, 9, 120
    n_rows = n_books * n_leagues * n_seasons * per
    book = np.repeat(np.tile(np.arange(n_books), n_leagues * n_seasons), per)
    league = np.repeat(
        np.tile(np.repeat(np.arange(n_leagues), n_books), n_seasons), per
    )
    season = np.repeat(np.arange(n_seasons), n_books * n_leagues * per)
    cell = book * n_leagues + league
    # 场号：块内布局=书主序（每书 per 行），同 j 跨 8 书共场
    within_block = np.arange(n_rows) % (n_books * per)
    match = (season * n_leagues + league) * per + (within_block % per)
    d = rng.normal(0.0, 0.02, size=(n_rows, 3))
    d[:, 2] = -d[:, 0] - d[:, 1]
    mu, ok = anomaly_mod.pit_baselines(d, cell, season, n_seasons)
    a = d - mu
    # 赛果：验证窗（季 5/6）a_H>0 行主胜概率 0.44→0.56（信号注入）；其余 0.44
    p_home = np.full(n_rows, 0.44)
    if signal:
        sel = ok & np.isin(season, anomaly_mod.WINDOW_IDX["validation"]) & (a[:, 0] > 0)
        p_home[sel] = 0.56
    outcome = (rng.random(n_rows) > p_home).astype(np.int64) * 2  # 0=主胜 2=客胜
    loo = np.full_like(d, 1.0 / 3.0)
    panel = anomaly_mod.Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=np.zeros(n_rows, dtype=np.int64),
        outcome=outcome,
        boundary=np.zeros(n_rows, dtype=bool),
        pub_ms=np.zeros(n_rows, dtype=np.int64),
        p=loo + d,
        odds=np.full((n_rows, 3), 3.0),
        loo=loo,
        league_names=tuple(f"L{i}" for i in range(n_leagues)),
        label="synthetic",
    )
    return panel, ok


def test_build_anomaly_end_to_end_detects_injected_direction(anomaly_mod) -> None:
    panel, ok = _synth_panel(anomaly_mod, signal=True)
    face = anomaly_mod.build_anomaly(panel)
    # 残差行=季 ≥2 全部行；场级聚合 K=8；恒等式 Σa≡0
    assert face.rows.size == int(ok.sum())
    assert float(np.max(np.abs(face.a.sum(axis=1)))) < 1e-12
    assert set(face.k_res.values()) == {8}
    assert all(face.rev[m] <= 8 for m in face.a_bar)
    baseline = {m: np.array([0.44, 0.28, 0.28]) for m in face.a_bar}
    ha2 = anomaly_mod.ha2_reading(panel, face, baseline, "validation")
    assert ha2["n"] > 1000
    assert ha2["stratified_z"]["z"] > 8  # 注入 +12pp 方向信号应被强检出
    fam = anomaly_mod.family_bh(
        [
            {"key": "H-A1", "p": 0.5, "n": 5000},
            {"key": "H-A2", "p": ha2["stratified_z"]["p"], "n": ha2["n"]},
            {"key": "H-A3", "p": 0.5, "n": 500},
            {"key": "H-A4", "p": 0.5, "n": 3000},
        ]
    )
    assert "H-A2" in fam["survivors"]
    assert anomaly_mod.verdicts(fam)["direction"] == "A"


def test_null_panel_zero_survivors(anomaly_mod) -> None:
    panel, _ = _synth_panel(anomaly_mod, signal=False, seed=7)
    face = anomaly_mod.build_anomaly(panel)
    baseline = {m: np.array([0.44, 0.28, 0.28]) for m in face.a_bar}
    ha2 = anomaly_mod.ha2_reading(panel, face, baseline, "validation")
    assert abs(ha2["stratified_z"]["z"]) < 2.5  # 零信号（钉种子确定性）
    fam = anomaly_mod.family_bh(
        [
            {"key": "H-A1", "p": 0.6, "n": 5000},
            {"key": "H-A2", "p": ha2["stratified_z"]["p"], "n": ha2["n"]},
            {"key": "H-A3", "p": 0.6, "n": 500},
            {"key": "H-A4", "p": 0.6, "n": 3000},
        ]
    )
    assert fam["survivors"] == []
    assert anomaly_mod.verdicts(fam)["direction"] == "B"


def test_ha4_reading_synthetic_hand_case(anomaly_mod) -> None:
    # 手算 H-A4：d≡0 ⇒ a≡0（零异常=平局惯例剔）；唯一非零异常行=Pinnacle
    # （书序 1）a_H=+0.01；τ 前他书 5 本、漂移均值 +0.0048（同向=成功）
    rng = np.random.default_rng(31)
    n_seasons, per, n_books, n_leagues = 9, 60, 8, 2
    n_rows = n_books * n_leagues * n_seasons * per
    book = np.repeat(np.tile(np.arange(n_books), n_leagues * n_seasons), per)
    league = np.repeat(
        np.tile(np.repeat(np.arange(n_leagues), n_books), n_seasons), per
    )
    season = np.repeat(np.arange(n_seasons), n_books * n_leagues * per)
    cell = book * n_leagues + league
    within_block = np.arange(n_rows) % (n_books * per)
    match = (season * n_leagues + league) * per + (within_block % per)
    d = np.zeros((n_rows, 3))
    loo = np.full_like(d, 1.0 / 3.0)
    outcome = rng.integers(0, 3, size=n_rows)
    panel = anomaly_mod.Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=np.zeros(n_rows, dtype=np.int64),
        outcome=outcome,
        boundary=np.zeros(n_rows, dtype=bool),
        pub_ms=np.full(n_rows, 2000, dtype=np.int64),
        p=loo + d,
        odds=np.full((n_rows, 3), 3.0),
        loo=loo,
        league_names=("L0", "L1"),
        label="synthetic-ha4",
    )
    face = anomaly_mod.build_anomaly(panel)
    val_match = next(
        m
        for m, rows in face.res_rows_by_match.items()
        if panel.season_idx[rows[0]] == 5
    )
    q_pin = next(
        q
        for q, r in enumerate(face.rows)
        if panel.match_code[r] == val_match and panel.book_idx[r] == 1
    )
    face.a[q_pin, 0] = 0.01  # Pinnacle（TOP8_BOOK_NAMES[1]）异常 +0.01（H 向）
    sid = f"SID{val_match}"
    n_matches = n_leagues * n_seasons * per
    sid_of_match = [f"SID{m}" for m in range(n_matches)]
    # 他书 5 本（书序 0/2/3/4/5）：τ=2000 前价位 0.40−delta，收盘 0.40
    deltas = [0.008, 0.008, 0.008, 0.008, -0.008]  # 均值漂移 +0.0048
    others = [0, 2, 3, 4, 5]
    close = {sid: {anomaly_mod.ca.TOP8_BOOK_NAMES[i]: 0.40 for i in [1, *others]}}
    step = {
        sid: {
            anomaly_mod.ca.TOP8_BOOK_NAMES[i]: (
                np.array([1000, 2000], dtype=np.int64),
                np.array([0.40 - dl, 0.40 - dl]),
            )
            for i, dl in zip([1, *others], [0.0, *deltas], strict=True)
        }
    }
    face4 = anomaly_mod.HA4Face(step=step, close=close)
    reading = anomaly_mod.ha4_reading(panel, face, face4, sid_of_match, "validation")
    # 唯一非零异常行=Pinnacle：S=5 本他书、漂移 +0.0048>0 与 a_H 同向 → 胜
    assert reading["n"] == 1
    assert reading["wins"] == 1
    assert reading["rate"] == 1.0
    assert reading["p_sign"] == pytest.approx(0.5)
    # 其余行 a≡0 → 平局惯例剔除（计数大）；其余场无步进面 → 供给剔
    assert reading["ties_dropped"] >= 1
    assert reading["dropped_supply"] >= 1
