"""票 12 α 存活验证脚本（docs/plans 研究件）的单元测试。

覆盖任务书要求的四面：分区边界（2019-03-01 恰界落现代窗）、置换确定性
（同种子同 p）、golden 复现门（过/败两向）、共同周交集空 fail-loud；
另钉 replay walk 在「保存面含模型侧」时与引擎 FusionState 路径逐位一致
（证明门的失败是数据面缺陷而非实现缺陷，见报告 §2）。
"""

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from goalx_backend.evaluation.backtest import match_week_key
from goalx_backend.modelling.fusion import FusionState

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = (
    _REPO / "docs/plans/method-audit-20261114/research/12-alpha-validation/validate.py"
)


def _load_validate():
    spec = importlib.util.spec_from_file_location("ma12_validate", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 装饰器需要模块已注册
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def validate():
    return _load_validate()


# --- 分区边界：2019-03-01 恰界落现代窗 --------------------------------------


def test_window_membership_boundary_week_modern(validate) -> None:
    days = {"2019-03-01", "2019-03-02"}
    assert validate.window_membership(days, "2019-W09") == "modern"


def test_window_membership_day_before_boundary_is_old(validate) -> None:
    assert validate.window_membership({"2019-02-28"}, "2019-W09") == "old"


def test_window_membership_straddling_week_is_old_by_earliest_day(validate) -> None:
    # 跨界周（含边界前比赛日）按周内最早比赛日归老窗
    assert validate.window_membership({"2019-02-27", "2019-03-02"}, "2019-W09") == "old"


def test_window_membership_zero_row_week_falls_back_to_iso_monday(validate) -> None:
    # 零行周（两臂均无预测行）回退 ISO 周一：2019-W10 周一=2019-03-11 现代；
    # 2019-W09 周一=2019-02-25 老窗（恰界 2019-03-01 在 W09 内但周一无面内
    # 比赛日可依，按最早可能比赛日=周一判）
    assert validate.window_membership(set(), "2019-W10") == "modern"
    assert validate.window_membership(set(), "2019-W09") == "old"


# --- 置换确定性 --------------------------------------------------------------


def test_permutation_same_seed_same_p(validate) -> None:
    deltas = np.array([1.0, -1.0, 1.0, 1.0, -1.0, 0.0, 1.0, -1.0] * 25)
    assert validate.permutation_p_value(deltas) == validate.permutation_p_value(deltas)


def test_permutation_exact_small_case(validate) -> None:
    # d=[+1,-1]：组合真值 P(Δ_perm≥0)=0.75；种子 20261114 经验值=0.7462
    # （10,000 次抽样的确定性落点——同种子同值，钉死防漂移）
    assert validate.permutation_p_value(np.array([1.0, -1.0])) == 0.7462


def test_permutation_all_positive_gives_zero_p(validate) -> None:
    deltas = np.ones(50)
    assert validate.permutation_p_value(deltas) == 0.0


def test_fmt_p_expression_unified(validate) -> None:
    # correctness 批修 F2：0/10,000 越线=p<0.0001 带 add-one 上界（非截断 0.0000）
    assert validate._fmt_p(0.0) == "p<0.0001（0/10,000，add-one ≤1/10001）"
    assert validate._fmt_p(7500 / 10000) == "p=0.7500（7500/10000）"


# --- golden 复现门 ------------------------------------------------------------


def _log_with_survival(n_weeks: int, surviving: int):
    entries = []
    for i in range(n_weeks):
        entries.append(
            {
                "competition": "E0",
                "week": f"2020-W{i % 52 + 1:02d}",
                "era": "psc_proxy",
                "alpha": 0.05 if i < surviving else 0.0,
            }
        )
    return entries


def test_golden_gate_pass_on_exact_match(validate) -> None:
    # 1000 周中 265 存活 → 0.2650
    ok, line = validate.golden_gate(_log_with_survival(1000, 265), "0.2650")
    assert ok, line


def test_golden_gate_fail_on_one_week_flip(validate) -> None:
    ok, _ = validate.golden_gate(_log_with_survival(1000, 265), "0.2651")
    assert not ok


def test_golden_gate_digitwise_formatting(validate) -> None:
    # 13.70% 报告位数=4dp 逐位同（0.1370 不是 0.137 的自由比较）
    ok, _ = validate.golden_gate(_log_with_survival(10000, 1370), "0.1370")
    assert ok


# --- 共同周交集空 fail-loud ----------------------------------------------------


def test_common_face_empty_raises(validate) -> None:
    log_dc = [
        {"competition": "E0", "week": "2020-W01", "era": "psc_proxy", "alpha": 0.0}
    ]
    log_gbm = [
        {"competition": "E1", "week": "2020-W01", "era": "psc_proxy", "alpha": 0.05}
    ]
    with pytest.raises(ValueError, match="共同周交集面为空"):
        validate.common_face(log_dc, log_gbm)


def test_common_face_intersects_on_comp_week_pairs(validate) -> None:
    log_dc = [
        {"competition": "E0", "week": "2020-W01", "era": "psc_proxy", "alpha": 0.0},
        {"competition": "E0", "week": "2020-W02", "era": "psc_proxy", "alpha": 0.1},
    ]
    log_gbm = [
        {"competition": "E0", "week": "2020-W01", "era": "psc_proxy", "alpha": 0.05},
        {"competition": "E1", "week": "2020-W01", "era": "psc_proxy", "alpha": 0.05},
    ]
    face = validate.common_face(log_dc, log_gbm)
    assert face == {("E0", "2020-W01"): (0.0, 0.05)}


# --- 修订 1：确定性门（golden v2）第一腿 ----------------------------------------


_PRED_SQL = """
CREATE TABLE backtest_predictions (
    run_id INTEGER, match_key TEXT, model_fingerprint TEXT,
    had_probs TEXT, fair_probs TEXT
)
"""


def _synth_conn(rows: list[tuple[int, str, str, str, str]]):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute(_PRED_SQL)
    conn.executemany("INSERT INTO backtest_predictions VALUES (?,?,?,?,?)", rows)
    return conn


def test_prediction_identity_pass_on_bit_identical_rows(validate) -> None:
    rows = [
        (1, "m1", "fp-a", '{"h": 0.5}', '{"h": 0.4}'),
        (1, "m2", "fp-b", '{"h": 0.3}', '{"h": 0.35}'),
    ]
    conn_new = _synth_conn(rows)
    conn_ref = _synth_conn([tuple(r) for r in rows])
    ok, detail = validate.prediction_identity(conn_new, 1, conn_ref, 1)
    assert ok, detail


def test_prediction_identity_fails_on_value_had_probs_or_keyset(validate) -> None:
    base = [(1, "m1", "fp-a", '{"h": 0.5}', '{"h": 0.4}')]
    # had_probs 最后一位不同（逐位一致门）
    drifted = [(1, "m1", "fp-a", '{"h": 0.5000000001}', '{"h": 0.4}')]
    ok, _ = validate.prediction_identity(_synth_conn(drifted), 1, _synth_conn(base), 1)
    assert not ok
    # 键集差异（新多一键）＝弱化禁止
    extra = [*(base), (1, "m9", "fp-z", '{"h": 0.5}', '{"h": 0.4}')]
    ok2, _ = validate.prediction_identity(_synth_conn(extra), 1, _synth_conn(base), 1)
    assert not ok2
    # model_fingerprint 差异
    refp = [(1, "m1", "fp-X", '{"h": 0.5}', '{"h": 0.4}')]
    ok3, _ = validate.prediction_identity(_synth_conn(refp), 1, _synth_conn(base), 1)
    assert not ok3


def test_find_run_by_label_skips_zombie_running_rows(validate) -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE backtest_runs (id INTEGER, label TEXT, status TEXT)")
    conn.executemany(
        "INSERT INTO backtest_runs VALUES (?,?,?)",
        [(1, "arm", "running"), (2, "arm", "done"), (3, "arm", "done")],
    )
    assert validate.find_run_by_label(conn, "arm") == 3
    with pytest.raises(ValueError, match="无 done run"):
        validate.find_run_by_label(conn, "missing")


# --- replay walk 机制保真：保存面含模型侧时与引擎路径逐位一致 -------------------


def _triple(probs) -> dict[str, float]:
    return {"h": float(probs[0]), "d": float(probs[1]), "a": float(probs[2])}


def test_replay_walk_exact_when_model_side_saved(validate) -> None:
    # 合成面：每周 10 场 × 23 周（末 3 周过 200 行暖门槛）；era 按周交替
    # （窗内时代样本 ≥30，走 era 拟合分支）；保存行 had=模型侧（融合前三向）。
    rng = np.random.default_rng(7)
    rows = []
    start = date(2020, 1, 6)  # 周一
    for week in range(23):
        era = "psc_proxy" if week % 2 == 0 else "trajectory"
        for _ in range(10):
            fair = rng.dirichlet([2.0, 3.0, 2.5])
            model = rng.dirichlet([2.0, 3.0, 2.5])
            rows.append(
                validate.PredRow(
                    competition="E0",
                    match_date=(start + timedelta(days=7 * week)).isoformat(),
                    era=era,
                    ftr="HDA"[int(rng.integers(0, 3))],
                    had=_triple(model),
                    fair=_triple(fair),
                )
            )
    # 引擎侧真值：直接走 FusionState（融合史模型侧=保存行 had）
    state = FusionState(
        mode=validate.FUSION_MODE,
        window=validate.FUSION_WINDOW,
        min_samples=validate.FUSION_MIN_SAMPLES,
    )
    engine_log = []
    by_week: dict[str, list] = {}
    for row in rows:
        by_week.setdefault(match_week_key(row.match_date), []).append(row)
    for week_key in sorted(by_week):
        week_rows = by_week[week_key]
        eras_here = {r.era for r in week_rows}
        week_era = next(iter(eras_here)) if len(eras_here) == 1 else "mixed"
        alpha = state.fit_for_week(week_era)
        if alpha is not None:
            engine_log.append(
                {"competition": "E0", "week": week_key, "era": week_era, "alpha": alpha}
            )
        for r in week_rows:
            state.record(r.had, r.fair, r.ftr, r.era)
    replayed = validate.replay_alpha_face(rows)
    assert replayed == engine_log
