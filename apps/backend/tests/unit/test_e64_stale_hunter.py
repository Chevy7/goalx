"""E-64 JC 陈盘猎手语义单测（feature-mining 票 31；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/31-e64-stale-hunter/ 的
纯函数接缝（e64_lib/e64_pipeline）——prereg-29 E-64 段冻结值的回归钉：
窗口/幅度档三界/信号带 13%×0.9/滞后桶含界/m_full=9/BH 与 bootstrap 常数；
PIT 断言（下注时点=移动后首个 JC 未变确认点）钉死；猎手发射器在手工
 fixture 上逐注金值钉死（含 JC 破盘/护栏/信号不过带三淘汰路）。
外部 DB/语料不在单测面（真库覆盖账=02_coverage.py 工作面）。
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "docs/plans/feature-mining-20261115/research/31-e64-stale-hunter"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


L = _load("e64_lib")
PP = _load("e64_pipeline")

MS = L.MS_MIN
H = L.MS_HOUR
DAY = L.MS_DAY


# —— 冻结常数钉值（prereg-29；改动即冻结面漂移，必须过人裁） ——


def test_frozen_constants() -> None:
    assert L.WINDOW_START_HOURS == 6.0
    assert L.WINDOW_END_MINUTES == 30.0
    assert L.MAG_BIN_EDGES == (1.0, 2.0, 5.0)
    assert L.EDGE_BAND == 0.13
    assert L.EDGE_BUFFER == 0.9
    assert pytest.approx(0.117) == L.EDGE_THRESHOLD
    assert L.LAG_BUCKET_EDGES_MIN == (15.0, 60.0)
    assert L.M_FULL == 9
    assert L.ALPHA == 0.05
    assert L.BOOTSTRAP_B == 10_000
    assert L.BOOTSTRAP_SEED == 20261115
    assert L.CONSENSUS_MIN_BOOKS == 5
    assert len(L.TOP8_BOOK_NAMES) == 8
    assert L.LOOKBACK_DAYS == 7
    assert L.MAG_BINS == ("1-2pp", "2-5pp", "5pp+")
    assert L.LAG_BINS == ("lag<15m", "15-60m", "lag>60m")
    assert len(L.LAG_BINS) * len(L.MAG_BINS) == L.M_FULL  # 九格=3×3（市场=had 单值）


def test_magnitude_bin_disjoint() -> None:
    assert L.magnitude_bin(0.99) is None
    assert L.magnitude_bin(1.0) == "1-2pp"
    assert L.magnitude_bin(1.999) == "1-2pp"
    assert L.magnitude_bin(2.0) == "2-5pp"
    assert L.magnitude_bin(4.999) == "2-5pp"
    assert L.magnitude_bin(5.0) == "5pp+"
    assert L.magnitude_bin(16.0) == "5pp+"


def test_lag_bucket_boundaries() -> None:
    assert L.lag_bucket(14 * MS) == "lag<15m"
    assert L.lag_bucket(15 * MS) == "15-60m"  # 含界
    assert L.lag_bucket(60 * MS) == "15-60m"  # 含界
    assert L.lag_bucket(60 * MS + 1) == "lag>60m"


def test_devig_simple_matches_e55() -> None:
    # E-55 e55_common.devig_simple 同式金值
    total = 0.5 + 1 / 3.5 + 0.25
    assert L.devig_simple(2.0, 3.5, 4.0) == pytest.approx(
        (0.5 / total, (1 / 3.5) / total, 0.25 / total)
    )
    assert sum(L.devig_simple(1.9, 3.4, 4.2)) == pytest.approx(1.0)


def test_realized_ev() -> None:
    assert L.realized_ev(3.0, "h", 2, 0) == pytest.approx(2.0)
    assert L.realized_ev(3.0, "h", 1, 1) == pytest.approx(-1.0)
    assert L.realized_ev(3.3, "a", 0, 3) == pytest.approx(2.3)
    assert L.realized_ev(3.3, "d", 0, 3) == pytest.approx(-1.0)


def test_bh_adjusted_p_matches_library() -> None:
    # 库内 evaluation.multiple_testing.bh_adjusted_p 同式（研究脚本独立可加载）
    sys.path.insert(0, str(_REPO / "apps/backend/src"))
    from goalx_backend.evaluation.multiple_testing import bh_adjusted_p as bh_lib

    pairs = [("a", 0.01), ("b", 0.04), ("c", 0.03), ("d", 0.005)]
    assert L.bh_adjusted_p(pairs) == bh_lib(pairs)


# —— 轨迹/发射器语义（手工 fixture 金值） ——


def _traj_events_moves_not_needed() -> None:
    pass


def test_build_trajectory_median_and_min_books() -> None:
    k = 10 * DAY
    books = [f"b{i}" for i in range(8)]
    events: list[tuple[int, str, float, float, float]] = []
    # 5 书同价 → 轨迹点；中位=共同价
    for i in range(5):
        events.append((k - 5 * H, books[i], 2.0, 3.5, 4.0))
    # 第 6 书更新 home 2.0→1.9：中位不变（第 6 值越过中位组边界情景）
    events.append((k - 4 * H, books[5], 1.9, 3.5, 4.0))
    # 无效行（odds≤1.0）不更新状态
    events.append((k - 3 * H, books[6], 1.0, 3.5, 4.0))
    traj = L.build_trajectory(events)
    assert [p.t for p in traj] == [k - 5 * H, k - 4 * H, k - 3 * H]
    # 6 书后中位 home：{1.9, 2.0×5} 排序 → 2.0（6 值上中位=第 4 位）
    assert traj[1].odds[0] == pytest.approx(2.0)
    assert traj[2].n_books == 6  # 无效行未入但已有 6 书
    assert traj[2].odds[0] == pytest.approx(2.0)


def test_build_trajectory_below_min_books_drops_point() -> None:
    k = 10 * DAY
    events = [(k - 5 * H, "b1", 2.0, 3.5, 4.0), (k - 4 * H, "b2", 2.1, 3.5, 4.0)]
    assert L.build_trajectory(events) == []


def test_jc_face_same_instant_takes_last_source_order() -> None:
    jc = L.build_jc_face(
        "m",
        [
            (1000, 1, 2.0, 3.4, 4.0),
            (1000, 2, 2.1, 3.3, 4.0),  # 同刻行序在后=该刻有效价
            (2000, 1, 2.2, 3.2, 4.0),
        ],
    )
    assert jc.times == [1000, 2000]
    assert jc.triples == [(2.1, 3.3, 4.0), (2.2, 3.2, 4.0)]


def _fixture_case() -> tuple[list[L.TrajPoint], L.JcFace, int]:
    """一场构造：T=k；t_prev=T−2h（sharp 旧点）→t_move=T−1h（home +Δ）
    →t_bet=T−55m（下一 sharp 点=首个 JC 未变确认点）；JC 价 T−3h 起
    陈盘（无变价）；信号 EV@sharp 过 11.7% 带。"""
    k = 2_000_000_000_000
    t_prev, t_move, t_bet = k - 2 * H, k - H, k - 55 * MS
    # sharp：home 公平从 0.40 → 0.445（+4.5pp，2-5pp 档）
    old = L.devig_simple(2.30, 3.40, 3.30)
    new = L.devig_simple(2.02, 3.45, 3.60)
    assert new[0] - old[0] > 0.02  # 2-5pp 档
    traj = [
        L.TrajPoint(t=t_prev, odds=(2.30, 3.40, 3.30), probs=old, n_books=8),
        L.TrajPoint(t=t_move, odds=(2.02, 3.45, 3.60), probs=new, n_books=8),
        L.TrajPoint(t=t_bet, odds=(2.02, 3.45, 3.60), probs=new, n_books=8),
    ]
    # JC 陈价 home 5.0（q=0.20 ≪ p_new≈0.46+）——信号远过带
    jc = L.build_jc_face("m1", [(k - 3 * H, 0, 5.0, 3.8, 1.95)])
    return traj, jc, k


def test_emit_bets_happy_path_golden() -> None:
    traj, jc, k = _fixture_case()
    bets = L.emit_bets("s1", traj, jc, k)
    assert len(bets) == 1
    b = bets[0]
    assert b.leg == "h"  # 移动方向腿=上行腿
    assert b.t_prev == k - 2 * H
    assert b.t_move == k - H
    assert b.t_bet == k - 55 * MS
    assert b.odds == pytest.approx(5.0)
    assert b.q_implied == pytest.approx(0.2)
    assert b.p_new == pytest.approx(traj[1].probs[0])
    assert b.edge_ret_pct == pytest.approx((traj[1].probs[0] * 5.0 - 1.0) * 100.0)
    assert b.edge_ret_pct > 11.7
    assert b.mag_bin == "2-5pp"
    assert b.lag_ms == 5 * MS
    assert L.cell_key(b) == ("lag<15m", "2-5pp")


def test_emit_bets_jc_change_between_move_and_bet_kills() -> None:
    traj, _jc, k = _fixture_case()
    jc_broken = L.build_jc_face(
        "m1",
        [(k - 3 * H, 0, 5.0, 3.8, 1.95), (k - 58 * MS, 1, 4.2, 3.8, 2.05)],
    )
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj, jc_broken, k, stats=stats)
    assert bets == []
    assert stats["jc_changed"] == 1


def test_emit_bets_signal_below_band_kills() -> None:
    traj, _jc, k = _fixture_case()
    # JC 陈价 2.35：EV@sharp≈+9.5% < 11.7%（2.4 得 +11.8% 过带——界灵敏度互证）
    jc_tight = L.build_jc_face("m1", [(k - 3 * H, 0, 2.35, 3.3, 3.3)])
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj, jc_tight, k, stats=stats)
    assert bets == []
    assert stats["signal_not_passed"] == 1


def test_emit_bets_deadline_guard() -> None:
    traj, jc, k = _fixture_case()
    # 确认点挪到 T−20m（>T−30m 护栏）——无注
    t_bet_late = k - 20 * MS
    traj_late = [
        traj[0],
        traj[1],
        L.TrajPoint(t=t_bet_late, odds=traj[2].odds, probs=traj[2].probs, n_books=8),
    ]
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj_late, jc, k, stats=stats)
    assert bets == []
    assert stats["past_deadline"] == 1


def test_emit_bets_no_confirmation_point_after_move() -> None:
    traj, jc, k = _fixture_case()
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj[:2], jc, k, stats=stats)
    assert bets == []
    assert stats["confirm_point_missing"] == 1


def test_emit_bets_pit_assertion_t_prev_equals_t_move_fails_loud() -> None:
    traj, jc, k = _fixture_case()
    same_t = L.TrajPoint(traj[0].t, traj[1].odds, traj[1].probs, 8)
    bad = [traj[0], same_t, traj[2]]
    # 构造 t_move==t_prev 不可能来自 build_trajectory（时点去重）；人为直调
    # detect_moves 在同点对上 Δ>0 会给 idx_prev==idx_move——发射器 PIT 断言兜底。
    with pytest.raises(ValueError, match="PIT"):
        L.emit_bets("s1", bad, jc, k)


def test_emit_bets_jc_price_set_after_t_prev_kills() -> None:
    # JC 在移动后有变价（t_prev 前已有旧价）→ 陈盘破
    traj, _jc, k = _fixture_case()
    jc_break = L.build_jc_face(
        "m1",
        [
            (k - 3 * H, 0, 5.0, 3.8, 1.95),
            (k - 90 * MS, 1, 4.2, 3.8, 2.05),  # 落在 (t_prev, t_bet]
        ],
    )
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj, jc_break, k, stats=stats)
    assert bets == []
    assert stats["jc_changed"] == 1


def test_emit_bets_jc_first_price_only_after_move_is_pre_missing() -> None:
    # JC 首笔价落在移动后才开——移动前无 JC 价（jc_pre_missing 淘汰路）
    traj, _jc, k = _fixture_case()
    jc_late_open = L.build_jc_face("m1", [(k - 90 * MS, 0, 5.0, 3.8, 1.95)])
    stats: dict[str, int] = {}
    bets = L.emit_bets("s1", traj, jc_late_open, k, stats=stats)
    assert bets == []
    assert stats["jc_pre_missing"] == 1


def test_emit_bets_jc_price_exact_at_t_prev_is_stale_ok() -> None:
    # JC 落价恰在 t_prev 刻（含 t_prev）=移动前旧价——陈盘成立
    traj, _jc, k = _fixture_case()
    jc_at_prev = L.build_jc_face("m1", [(k - 2 * H, 0, 5.0, 3.8, 1.95)])
    bets = L.emit_bets("s1", traj, jc_at_prev, k)
    assert len(bets) == 1


def test_emit_bets_jc_change_same_minute_after_bet_ok() -> None:
    # JC 变价与 t_bet 同分但晚 N 秒（JC 秒级粒度）——PIT 时刻序仍成立
    traj, _jc, k = _fixture_case()
    t_bet = k - 55 * MS
    jc_after = L.build_jc_face(
        "m1", [(k - 3 * H, 0, 5.0, 3.8, 1.95), (t_bet + 45_000, 1, 4.2, 3.8, 2.05)]
    )
    bets = L.emit_bets("s1", traj, jc_after, k)
    assert len(bets) == 1  # 变价在下注时点之后——不影响陈盘


def test_emit_bets_only_rising_leg_bets() -> None:
    # home 上行、away 下行同一步：只发 home 腿
    traj, _jc, k = _fixture_case()
    jc_away_rich = L.build_jc_face("m1", [(k - 3 * H, 0, 5.0, 3.8, 1.95)])
    bets = L.emit_bets("s1", traj, jc_away_rich, k)
    assert {b.leg for b in bets} == {"h"}


def test_move_window_bounds() -> None:
    k = 2_000_000_000_000
    old_odds, new_odds = (2.3, 3.4, 3.3), (2.0, 3.45, 3.6)  # home +≈4.5pp（2-5pp 档）

    def pt(t: int, odds: tuple[float, float, float]) -> L.TrajPoint:
        return L.TrajPoint(t, odds, L.devig_simple(*odds), 8)

    pre = pt(k - 7 * H, old_odds)
    before_lo = pt(k - 6 * H - 1, new_odds)
    at_lo = pt(k - 6 * H, new_odds)
    pre_hi = pt(k - 31 * MS, old_odds)
    at_hi = pt(k - 30 * MS, new_odds)
    past_hi = pt(k - 30 * MS + 1, new_odds)
    # 完成观测在窗下界之前 → 不算
    assert L.detect_moves([pre, before_lo], k) == []
    # 完成观测恰在窗下界 T−6h → 算
    assert len(L.detect_moves([pre, at_lo], k)) == 1
    # 完成观测恰在窗上界 T−30min → 算
    assert len(L.detect_moves([pre_hi, at_hi], k)) == 1
    # 完成观测越过窗上界 → 不算
    assert L.detect_moves([pre_hi, past_hi], k) == []


# —— bootstrap / 判决 ——


def test_bootstrap_cell_degenerate_values() -> None:
    rng = np.random.default_rng(7)
    evs = np.array([0.5, -1.0, 2.0, -1.0, 0.5])
    s = L.bootstrap_cell(evs, rng=rng, b=2000)
    assert s["n"] == 5
    assert s["ev_mean"] == pytest.approx(0.2)
    assert s["ci95_lo"] <= s["ev_mean"] <= s["ci95_hi"]
    assert 0.0 < s["p_one_sided_boot"] <= 1.0
    all_win = np.array([1.0, 2.0, 0.5])
    s2 = L.bootstrap_cell(all_win, rng=rng, b=1000)
    assert s2["p_one_sided_boot"] == pytest.approx(1 / 1001)  # add-one 下限


def test_cluster_bootstrap_cell_runs() -> None:
    rng = np.random.default_rng(11)
    evs = np.array([1.0, -1.0, 0.5, -1.0])
    mids = np.array(["m1", "m1", "m2", "m2"])
    s = L.cluster_bootstrap_cell(evs, mids, rng=rng, b=500)
    assert s["n_matches"] == 2
    assert s["ci95_lo"] <= s["ev_mean"] <= s["ci95_hi"]


def test_verdict_two_way_words() -> None:
    # 阳性：一格 CI 下界>0 且 adj≤0.05（九格含空格占位——m_full=9 全族 BH）
    pos = {
        ("lag<15m", "1-2pp"): {"n": 40, "ci95_lo": 0.05, "p_one_sided_boot": 0.001},
        ("lag<15m", "2-5pp"): {"n": 4, "ci95_lo": -1.0, "p_one_sided_boot": 0.4},
        ("lag<15m", "5pp+"): {"n": 0, "ev_mean": None, "p_one_sided_boot": 1.0},
    }
    v = L.verdict_from_cells(pos)
    assert v["verdict"].startswith("陈盘猎手候选")
    assert v["winners"] == ["lag<15m|1-2pp"]
    # 空格占位入族：m=3 分母（0.001×3=0.003≤0.05 仍过门）
    assert v["adj_p"]["lag<15m|1-2pp"] == pytest.approx(0.003)
    # 全阴：全格 CI 含 0
    neg = {
        ("lag<15m", "1-2pp"): {"n": 35, "ci95_lo": -0.2, "p_one_sided_boot": 0.3},
        ("lag<15m", "2-5pp"): {"n": 4, "ci95_lo": -1.0, "p_one_sided_boot": 0.5},
    }
    v2 = L.verdict_from_cells(neg)
    assert "JC 迟钝不可剥削" in v2["verdict"]
    assert v2["winners"] == []


def test_verdict_empty_cells_are_p1_placeholders_in_family() -> None:
    # 空格（n=0）以 p=1.0 占位入族——m_full 按全族计（prereg m_full=9），
    # 占位垫底不改真实候选 adj 的 step-up 封顶形态（E-48 机械效应钉值）
    cells = {
        ("lag<15m", "1-2pp"): {"n": 35, "ci95_lo": -0.5, "p_one_sided_boot": 0.2},
        ("lag<15m", "2-5pp"): {"n": 4, "ci95_lo": -1.0, "p_one_sided_boot": 0.9},
        ("lag<15m", "5pp+"): {"n": 0, "p_one_sided_boot": 1.0},
        ("15-60m", "1-2pp"): {"n": 0, "p_one_sided_boot": 1.0},
    }
    v = L.verdict_from_cells(cells)
    assert len(v["adj_p"]) == 4  # 全族 4 格（含占位）
    # p=0.2·4/1=0.8 → 封顶 min(0.8, 0.9·4/2=1.8, 1)=0.8；占位格 adj=1.0
    assert v["adj_p"]["lag<15m|1-2pp"] == pytest.approx(0.8)
    assert v["adj_p"]["lag<15m|5pp+"] == pytest.approx(1.0)


def test_verdict_bh_nine_family() -> None:
    cells = {
        (lag, mag): ({"n": 10, "ci95_lo": -1.0, "p_one_sided_boot": 0.5})
        for lag in L.LAG_BINS
        for mag in L.MAG_BINS
    }
    v = L.verdict_from_cells(cells)
    assert len(v["adj_p"]) == 9  # m_full=9 全族


# —— 装配面（pipeline 写盘字段一致性） ——


def test_pipeline_writes_bet_fields(tmp_path: object) -> None:
    traj, jc, k = _fixture_case()
    bets = L.emit_bets("s1", traj, jc, k)
    out = Path(str(tmp_path)) / "bets.parquet"
    PP.write_bets_parquet(bets, out)
    import pyarrow.parquet as pq

    tbl = pq.read_table(out).to_pydict()
    assert len(tbl["jc_match_id"]) == 1
    assert tbl["edge_ret_pct"][0] == pytest.approx(bets[0].edge_ret_pct)
    assert tbl["t_bet_ms"][0] == bets[0].t_bet


def test_math_utilities() -> None:
    assert L.median3([3.0, 1.0, 2.0]) == pytest.approx(2.0)
    assert L.median3([1.0, 2.0, 3.0, 4.0]) == pytest.approx(2.5)
    assert not math.isnan(sum(L.devig_simple(1.5, 5.0, 8.0)))
