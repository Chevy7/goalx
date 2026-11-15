"""票 24（E-57 球员画像族回放）研究脚本的单元测试。

覆盖四面：①冻结协议金值钉死（快照四数/桥账/XI 计数/常数网格——防脚本
漂移即防协议漂移）；②as-of 折叠语义（D=kickoff−12h、身价 ≤D 末值、产出
<D 严格、季内 7 月 1 日起、90 日窗）；③仪器移植正确性（softmax 约束
参数化、MAP 收敛、配对读数、BH m_full=2、τ 并列取更小）；④判据面装配
（合成单场：链接/队列分叉、450 分钟门槛、中位共识 ≥5 书、log-sum 聚合）。
"""

import importlib.util
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "docs/plans/feature-mining-20261115/research/24-e57-replay/replay.py"


def _load_replay():
    spec = importlib.util.spec_from_file_location("fm24_e57_replay", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 装饰器需要模块已注册
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def replay():
    return _load_replay()


# --- ① 冻结协议金值钉死（prereg §6/§8——改动即协议漂移，测试红） ------------


def test_golden_snapshot_counts_frozen(replay) -> None:
    assert replay.GOLD_SNAPSHOT_COUNTS == {
        "player_valuations": 656_301,
        "appearances": 1_894_350,
        "games": 88_958,
        "game_lineups": 3_179_016,
    }


def test_golden_bridge_ledger_frozen(replay) -> None:
    assert replay.GOLD_BRIDGE_LINKS == 12_343
    assert replay.GOLD_BRIDGE_QUEUE == 5_423
    assert replay.GOLD_BRIDGE_WEAK == 918
    assert replay.GOLD_BRIDGE_WEAK_BY_TIER == {
        "tier1": 305,
        "tier3": 337,
        "cups": 252,
        "tier2": 24,
    }
    assert replay.GOLD_BRIDGE_DOB_VERIFIED == 4_142


def test_golden_xi_counts_frozen(replay) -> None:
    assert replay.GOLD_XI_ALL == 38_765  # 行级（sid×fetch）==11 计数（本档逐位）
    assert replay.GOLD_XI_CORPUS == 19_044  # 审计总（含审计期 2627=803）
    assert replay.GOLD_XI_2627_AUDIT == 803
    assert replay.GOLD_XI_CORPUS_NON2627 == 18_241


def test_frozen_protocol_constants(replay) -> None:
    assert replay.LEFT_SEASONS == ("2017-18", "2018-19")
    assert replay.RIGHT_SEASONS == ("2024-25", "2025-26")
    assert replay.TIER2_LEAGUE == "英冠"
    assert replay.TAU_GRID == (0.05, 0.10, 0.20)
    assert replay.MINUTES_GATE == 450.0
    assert replay.CONSENSUS_MIN_BOOKS == 5
    assert replay.WINDOW_90D_DAYS == 90
    assert replay.M_FULL == 2
    assert replay.MDE80_K == 2.802
    assert replay.E05_REFERENCE_NATS == 0.0087
    assert replay.REFIT_DAYS == 28
    assert math.isclose(
        replay.MDE80_K, 1.96 + 0.84, abs_tol=5e-3
    )  # Φ⁻¹(0.975)+0.84≈2.796 vs E-40 钉值 2.802
    assert replay.BLOCK_FEATURES["H-P1"] == ("mv_home", "mv_away", "mv_diff")
    assert len(replay.BLOCK_FEATURES["H-P2"]) == 6


# --- ② as-of 折叠语义（§1 口径红线） ----------------------------------------


def test_asof_cutoff_date_minus_12h(replay) -> None:
    # 晚场 19:30 北京 → −12h=07:30 同日 → D=同日
    assert (
        replay.asof_cutoff_date(datetime(2024, 8, 17, 19, 30)).isoformat()
        == "2024-08-17"
    )
    # 凌晨 03:00 北京 → −12h=前日 15:00 → D=前日
    assert (
        replay.asof_cutoff_date(datetime(2024, 8, 17, 3, 0)).isoformat() == "2024-08-16"
    )
    # 恰 12:00 → −12h=00:00 同日边界（午夜仍属同日）
    assert (
        replay.asof_cutoff_date(datetime(2024, 8, 17, 12, 0)).isoformat()
        == "2024-08-17"
    )


def test_season_start_july_1(replay) -> None:
    assert replay.season_start("2017-18").isoformat() == "2017-07-01"
    assert replay.season_start("2024-25").isoformat() == "2024-07-01"


def test_player_rate_minutes_gate(replay) -> None:
    assert replay.player_rate(449.0, 10.0) is None  # 门槛外不入产率
    assert replay.player_rate(450.0, 5.0) == pytest.approx(1.0)  # 5 GA/450min=1.0/90
    assert replay.player_rate(900.0, 4.0) == pytest.approx(0.4)
    assert replay.player_rate(450.0, 0.0) == 0.0


def _make_store(replay):
    """合成 AsofStore：pid 100（身价/appearances 全在）+pid 200（无数据）。"""
    return replay.AsofStore(
        player_ids=np.array([100, 200], dtype=np.int64),
        val_dates=np.array([20240801, 20240901, 20241001], dtype=np.int32),
        val_values=np.array([1.0e6, 2.0e6, 3.0e6], dtype=np.float64),
        app_pid=np.array([100, 100, 100], dtype=np.int64),
        app_date=np.array([20240810, 20240910, 20241010], dtype=np.int32),
        app_minutes=np.array([90.0, 90.0, 90.0], dtype=np.float64),
        app_ga=np.array([1.0, 0.0, 2.0], dtype=np.float64),
        app_csum_m=np.array([0.0, 90.0, 180.0, 270.0]),
        app_csum_ga=np.array([0.0, 1.0, 1.0, 3.0]),
        val_lo=np.array([0], dtype=np.int64),
        val_hi=np.array([3], dtype=np.int64),
        app_lo=np.array([0], dtype=np.int64),
        app_hi=np.array([3], dtype=np.int64),
        dob={100: "1995-06-15"},
        position={100: "attack"},
    )


def test_valuation_asof_last_leq_d(replay) -> None:
    store = _make_store(replay)
    assert store.valuation_asof(100, 20240901) == 2.0e6  # 恰 D 日含（≤）
    assert store.valuation_asof(100, 20240831) == 1.0e6
    assert store.valuation_asof(100, 20240731) is None  # 早于首条=诚实缺
    assert store.valuation_asof(999, 20241231) is None  # 未链球员


def test_window_sums_strict_hi(replay) -> None:
    store = _make_store(replay)
    # 窗 [20240901, 20241010)：含 0910 不含 1010（产出 <D 严格）
    m, ga = store.window_sums(100, 20240901, 20241010)
    assert (m, ga) == (90.0, 0.0)
    m, ga = store.window_sums(100, 20240801, 20241101)
    assert (m, ga) == (270.0, 3.0)
    m, ga = store.window_sums(100, 20241011, 20241201)
    assert (m, ga) == (0.0, 0.0)


# --- ③ 仪器移植（E-40 fit_route_a/run_route_a 同式） -------------------------


def test_devig_simple_normalizes(replay) -> None:
    q = replay.devig_simple(2.0, 3.5, 4.0)
    assert sum(q) == pytest.approx(1.0, abs=1e-12)
    raw = (0.5, 1 / 3.5, 0.25)
    total = sum(raw)
    assert q[0] == pytest.approx(raw[0] / total)


def test_shin_probs_flat_fallback_and_sum(replay) -> None:
    flat = replay.shin_probs_scalar(3.0, 3.0, 3.0)  # Σ1/o=1 无 overround
    assert sum(flat) == pytest.approx(1.0)
    assert flat[0] == pytest.approx(1 / 3)
    shin = replay.shin_probs_scalar(2.0, 3.5, 4.0)
    assert sum(shin) == pytest.approx(1.0, abs=1e-9)
    assert shin[0] > replay.devig_simple(2.0, 3.5, 4.0)[0]  # Shin 还热门


def test_instrument_probs_zero_theta_equals_q(replay) -> None:
    q = np.array([[0.5, 0.3, 0.2], [0.1, 0.2, 0.7]])
    z = np.array([[1.0, -2.0], [0.5, 0.5]])
    p = replay.instrument_probs(q, z, np.zeros(4))
    assert np.allclose(p, q)
    theta = np.array([0.1, -0.05, 0.2, 0.1])
    p2 = replay.instrument_probs(q, z, theta)
    assert np.allclose(p2.sum(axis=1), 1.0)
    # 约束参数化：三向 g 之和恒 0（softmax 平移不变 → Σ_k β=0 识别约束）
    beta = theta.reshape(2, 2)
    g = np.stack(
        [z @ beta[:, 0], z @ beta[:, 1], -(z @ beta[:, 0]) - (z @ beta[:, 1])], axis=1
    )
    assert np.allclose(g.sum(axis=1), 0.0)


def test_fit_map_converges_and_shrinks(replay) -> None:
    rng = np.random.default_rng(7)
    n = 400
    q = np.array([replay.devig_simple(2.1, 3.4, 3.6) for _ in range(n)])
    z = rng.normal(size=(n, 2))
    y = rng.choice(3, size=n, p=[0.45, 0.3, 0.25])
    theta_strong, ok_s = replay.fit_map(q, z, y, 0.20)
    theta_weak, ok_w = replay.fit_map(q, z, y, 0.05)
    assert ok_s
    assert ok_w
    assert np.all(np.isfinite(theta_strong))
    # 强收缩（小 τ）参数范数 ≤ 弱收缩（大 τ）
    assert np.linalg.norm(theta_weak) <= np.linalg.norm(theta_strong)


def test_paired_reading_known_values(replay) -> None:
    d = np.array([0.01, 0.02, 0.015, 0.005, -0.01, 0.02, 0.01, 0.025])
    prev = d + 1.0
    new = np.full_like(d, 1.0)
    r = replay.paired_reading(prev, new)
    assert r["n"] == 8
    assert r["mean"] == pytest.approx(d.mean())
    assert r["se"] == pytest.approx(d.std(ddof=1) / math.sqrt(8))
    assert r["mde80"] == pytest.approx(2.802 * r["se"])
    assert 0.0 < r["p_t"] < 0.5  # 改善方向单侧
    assert r["ci95"][0] < r["mean"] < r["ci95"][1]


def test_paired_reading_se_zero_p_one(replay) -> None:
    r = replay.paired_reading(np.ones(5), np.ones(5))
    assert r["p_t"] == 1.0  # d 恒同 SE=0——E-32 修订 C 形态


def test_bh_adjust_m_full_two(replay) -> None:
    adj = replay.bh_adjust({"H-P1": 0.01, "H-P2": 0.04}, m=2)
    assert adj["H-P1"] == pytest.approx(0.02)
    assert adj["H-P2"] == pytest.approx(0.04)


def test_choose_tau_tie_breaks_smaller(replay) -> None:
    # 全缺失特征 → 各 τ 预测恒=q → CV 损失并列 → 取更小 τ（E-40 备案同款）
    rows = [
        {
            "sid": f"s{i}",
            "q": (0.4, 0.3, 0.3),
            "outcome": i % 3,
            "z": {"mv_home": None, "mv_away": None, "mv_diff": None},
            "kickoff_ms": 1_500_000_000_000 + i * 86_400_000,
        }
        for i in range(60)
    ]
    means, best, passes = replay.choose_tau(
        rows, ("mv_home", "mv_away", "mv_diff"), rows[0]["kickoff_ms"]
    )
    assert set(means) == {0.05, 0.10, 0.20}
    assert all(m == pytest.approx(means[0.05]) for m in means.values())
    assert best == 0.05
    assert best in passes


def test_pearson_ci_monotone(replay) -> None:
    x = np.linspace(-1, 1, 101)
    r, _ci = replay.pearson_ci(x, 2.0 * x + 0.1)
    assert r == pytest.approx(1.0, abs=1e-9)
    rng = np.random.default_rng(11)
    r0, _ = replay.pearson_ci(x, rng.normal(size=x.size))  # 独立噪声≈零相关
    assert abs(r0) < 0.3


# --- ④ 判据面装配（合成单场：链接/门槛/共识/聚合） ---------------------------


def _synthetic_assemble(replay):
    store = _make_store(replay)  # pid 100：身价 20241001=3e6；appearances 至 20241010
    face = [
        {
            "sid": "S1",
            "league": "英超",
            "season": "2024-25",
            "wing": "right",
            "kickoff": datetime(2024, 10, 20, 19, 30),
            "kickoff_ms": int(
                datetime(2024, 10, 20, 19, 30, tzinfo=replay._BEIJING).timestamp()
                * 1000
            ),
            "home_goals": 2,
            "away_goals": 1,
        }
    ]
    starters = {
        "S1": {
            "home_pids": ["p100"] + [f"hx{i}" for i in range(10)],  # 仅 p100 链接
            "away_pids": [f"ax{i}" for i in range(11)],  # 全未链
        }
    }
    odds = {"S1": [(2.0, 3.4, 3.8) for _ in range(5)]}
    link_of_pid = {"p100": 100}
    rows, coverage = replay.assemble_features(face, starters, odds, link_of_pid, store)
    return rows, coverage


def test_assemble_features_single_linked_player(replay) -> None:
    rows, coverage = _synthetic_assemble(replay)
    assert coverage["face_rows"] == 1  # ≥1 链接行=入面（§4 最小机械读法）
    assert coverage["player_slots"] == 22
    assert coverage["player_slots_linked"] == 1
    row = rows[0]
    # 身价：D=2024-10-20（19:30−12h=同日 07:30）→ 末条 ≤D=20241001 → ln(3e6)
    assert row["z"]["mv_home"] == pytest.approx(math.log(3.0e6))
    assert row["z"]["mv_away"] is None  # 客侧零链接=特征缺失（→标准化 0）
    assert row["z"]["mv_diff"] is None
    # 产率：季内窗 [2024-07-01, 2024-10-20) 3 场 270min<450 → 不入产率（门槛）
    assert row["z"]["ga90s_home"] is None
    assert coverage["player_slots_rate_season"] == 0
    assert row["outcome"] == 0  # 主胜
    assert sum(row["q"]) == pytest.approx(1.0, abs=1e-12)
    assert row["q"][0] == pytest.approx((0.5) / (0.5 + 1 / 3.4 + 1 / 3.8))


def test_median_consensus_min_books(replay) -> None:
    four = [(2.0, 3.4, 3.8)] * 4
    assert replay.median_consensus(four) == (None, 4)  # <5 书=共识缺席
    five = [*four, (2.2, 3.2, 4.0)]
    med, n = replay.median_consensus(five)
    assert n == 5
    assert med == (2.0, 3.4, 3.8)  # 5 书中位=第 3 小
    even = [
        (1.9, 3.0, 4.0),
        (2.0, 3.1, 4.1),
        (2.1, 3.2, 4.2),
        (2.2, 3.3, 4.3),
        (2.3, 3.4, 4.4),
        (2.4, 3.5, 4.5),
    ]
    med6, _ = replay.median_consensus(even)
    assert med6 == pytest.approx((2.15, 3.25, 4.25))  # 6 书中位=中间两均值
    bad = [(0.9, 3.0, 4.0)] * 3 + [(2.0, 3.4, 3.8)] * 2
    assert replay.median_consensus(bad) == (
        None,
        5,
    )  # 中位价 ≤1 拒绝（ belts-and-suspenders：读侧已滤 odds>1.0）


def test_identity_checks_rejects_unnormalized(replay) -> None:
    rows = [{"q": (0.5, 0.3, 0.2), "q_shin": (0.5, 0.35, 0.15), "z": {}, "sid": "s"}]
    replay.identity_checks(rows)  # Σπ=1 过
    rows[0]["q_shin"] = (0.5, 0.5, 0.2)  # Σ=1.2 违例
    with pytest.raises(SystemExit):
        replay.identity_checks(rows)
