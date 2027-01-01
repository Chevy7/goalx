"""GBM 模型线（model-v2 票 02）：拟合/预测/引擎接线的行为断言。"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("lightgbm")

from goalx_backend.modelling.gbm_model import (
    GBM_FEATURES,
    feature_row,
    fit_gbm_model,
)
from goalx_backend.modelling.residual_layer import FEATURE_NAMES


def test_prematch_features_pit_contract():
    """PIT 契约（measure-05）：赛前特征集不得含开球后才可得的字段。"""
    for name in (*GBM_FEATURES, *FEATURE_NAMES):
        assert "inplay" not in name, f"赛前特征集混入赛中字段: {name}"


def _sample(elo: float, outcome: str) -> tuple[dict[str, float | None], str]:
    row = dict.fromkeys(GBM_FEATURES)
    row["elo_diff"] = elo
    row["fair_h"] = 0.4
    row["fair_d"] = 0.3
    row["fair_a"] = 0.3
    return row, outcome


def test_fit_and_predict_signal_recoverable():
    """可分特征学得出：elo_diff>100 → H、<−100 → A。"""
    samples = [*_deep_samples(60, 100.0, "H"), *_deep_samples(60, -100.0, "A")]
    artifact = fit_gbm_model(samples, train_window_end="2024-01-01")
    high = artifact.predict(_feature_row_with(150.0))
    low = artifact.predict(_feature_row_with(-150.0))
    assert high["h"] > 0.5
    assert low["a"] > 0.5


def _deep_samples(n: int, elo: float, outcome: str):
    return [(_feature_row_with(elo + (i % 7) - 3), outcome) for i in range(n)]


def _feature_row_with(elo: float) -> dict[str, float | None]:
    row = dict.fromkeys(GBM_FEATURES)
    row["elo_diff"] = elo
    row["fair_h"], row["fair_d"], row["fair_a"] = 0.4, 0.3, 0.3
    return row


def test_deterministic_replay():
    """同输入同输出（重放确定性纪律）。"""
    samples = [*_deep_samples(40, 50.0, "H"), *_deep_samples(40, -50.0, "A")]
    a = fit_gbm_model(samples, train_window_end="d1")
    b = fit_gbm_model(samples, train_window_end="d1")
    probe = _feature_row_with(30.0)
    assert a.predict(probe) == pytest.approx(b.predict(probe), rel=1e-9)


# --- 票 11：GBM 指纹内容寻址（旧 lgbm-{n} 公式同样本数必碰撞） ---


def test_fingerprint_same_content_same_value():
    """同训练样本内容 ⇒ 同数据指纹（数据身份面的重放确定性）。"""
    samples = [*_deep_samples(40, 50.0, "H"), *_deep_samples(40, -50.0, "A")]
    a = fit_gbm_model(samples, train_window_end="d1")
    b = fit_gbm_model(samples, train_window_end="d1")
    assert a.data_fingerprint == b.data_fingerprint


def test_fingerprint_same_count_different_content_discriminated():
    """票 11 核心判别：同 n 不同内容 ⇒ 不同指纹（旧公式必然碰撞的场景）。"""
    left = [*_deep_samples(40, 50.0, "H"), *_deep_samples(40, -50.0, "A")]
    right = [*_deep_samples(40, 80.0, "H"), *_deep_samples(40, -80.0, "A")]
    assert len(left) == len(right)  # 旧 lgbm-{n} 公式在此恒碰撞
    a = fit_gbm_model(left, train_window_end="d")
    b = fit_gbm_model(right, train_window_end="d")
    assert a.data_fingerprint != b.data_fingerprint


def test_fingerprint_single_cell_change_discriminated():
    """行级粒度：单行单特征值差异 ⇒ 不同指纹（内容寻址,非粗粒度桶）。"""
    left = [*_deep_samples(40, 50.0, "H"), *_deep_samples(40, -50.0, "A")]
    row, outcome = left[0]
    tweaked = list(left)
    tweaked[0] = ({**row, "elo_diff": (row["elo_diff"] or 0.0) + 1.0}, outcome)
    assert fit_gbm_model(left, train_window_end="d").data_fingerprint != (
        fit_gbm_model(tweaked, train_window_end="d").data_fingerprint
    )


def test_min_samples_fails_loud():
    with pytest.raises(ValueError, match="不足"):
        fit_gbm_model([_sample(1.0, "H")], train_window_end="d")


def test_predict_missing_features_are_nan():
    """全缺特征不炸（lightgbm 原生 NaN）；输出合法分布。"""
    samples = [*_deep_samples(30, 80.0, "H"), *_deep_samples(30, -80.0, "A")]
    artifact = fit_gbm_model(samples, train_window_end="d")
    empty = dict.fromkeys(GBM_FEATURES)
    out = artifact.predict(empty)
    assert sum(out.values()) == pytest.approx(1.0)
    assert all(v >= 0 for v in out.values())


def test_feature_row_merges_three_sources():
    """特征行 = 滞后面 + 公平概率 + 错价桶三源合并。"""
    row = feature_row(
        {"elo_diff": 50.0},
        {"h": 0.5, "d": 0.3, "a": 0.2},
        {"ah_line_drift": 0.25},
    )
    assert row["elo_diff"] == 50.0
    assert row["fair_h"] == 0.5
    assert row["ah_line_drift"] == 0.25


# ---- 引擎接线 ----


def _gold_rows(seed: int, count: int) -> list[dict[str, Any]]:
    import datetime as dt

    rows = []
    for i in range(count):
        day = 1 + (i // 5) * 7
        kickoff = dt.datetime(2023, 9, 1, 20, 0) + dt.timedelta(days=day - 1)
        rows.append(
            {
                "sid": f"m{seed}-{i}",
                "league": "英超",
                "kickoff": kickoff,
                "season": "2023-24",
                "home": f"T{seed}H{i % 8}",
                "away": f"T{seed}A{(i * 3 + 1) % 8}",
                "home_goals": (seed * 7 + i * 3) % 4,
                "away_goals": (seed * 11 + i * 5) % 3,
                "stage": "常规轮",
                "era": "trajectory",
                "admin_excluded": False,
                "salestop1x2_h": 2.0 + (i % 5) * 0.1,
                "salestop1x2_d": 3.4,
                "salestop1x2_a": 3.8,
                "close1x2_h": 2.0 + (i % 5) * 0.1,
                "close1x2_d": 3.4,
                "close1x2_a": 3.8,
                "elo_home_pre": 1500.0 + i,
                "elo_away_pre": 1450.0,
                "xg_home": 1.0 + (i % 3) * 0.5,
                "xg_away": 0.8,
                "fd_shots_home": 10 + i % 5,
                "fd_shots_away": 8,
                "version": "gold-test",
            }
        )
    return rows


def test_engine_gbm_variant_runs_had_only(gold_env):
    """gbm 变体全链：预测产生、hhad/ttg 跳过计数、run params 记档。"""
    import json

    from goalx_backend.evaluation import backtest as bt

    rows = [r for seed in (1, 2) for r in _gold_rows(seed, 160)]
    with gold_env(rows) as (face, duck_con, store):
        start = _warm_start(rows, warmup=80)  # 留 6+ 周给 gbm 池积累
        result = bt.run_backtest(
            face,
            duck_con,
            store,
            bt.BacktestParams(
                competitions=("E0",),
                start=start,
                min_train_matches=50,
                model="gbm",
            ),
            label="gbm-smoke",
        )
        assert result.predictions > 0
        assert result.skipped.get("gbm_no_matrix_skips", 0) > 0  # hhad/ttg 计数
        params = json.loads(
            face.execute(
                "SELECT params FROM backtest_runs WHERE id=?", (result.run_id,)
            ).fetchone()["params"]
        )
        assert params["model"] == "gbm"


def _warm_start(rows: list[dict[str, Any]], warmup: int = 110) -> str:
    import datetime as dt

    kickoff = rows[warmup]["kickoff"]
    assert isinstance(kickoff, dt.datetime)
    return kickoff.date().isoformat()


def test_engine_dc_default_unchanged(gold_env):
    """缺省 dc：无 gbm 计数（行为不变保护）。"""
    from goalx_backend.evaluation import backtest as bt

    rows = _gold_rows(1, 160)
    with gold_env(rows) as (face, duck_con, store):
        result = bt.run_backtest(
            face,
            duck_con,
            store,
            bt.BacktestParams(
                competitions=("E0",), start=_warm_start(rows), min_train_matches=50
            ),
            label="dc-default",
        )
        assert "gbm_no_matrix_skips" not in result.skipped


def test_engine_invalid_model_fails_loud(gold_env):
    from goalx_backend.evaluation import backtest as bt

    with gold_env(_gold_rows(1, 40)) as (face, duck_con, store):
        with pytest.raises(ValueError, match="未知模型线"):
            bt.run_backtest(
                face,
                duck_con,
                store,
                bt.BacktestParams(  # type: ignore[arg-type]
                    competitions=("E0",), model="bogus"
                ),
                label="bad",
            )


# --- 票 08：调参通道（prereg 冻结协议的行为钉子） ---


def test_tuning_grid_frozen_shape():
    """网格=prereg §1.1 冻结值：9 格=lr3×nl3、mdl 全钉轴心值 20、含轴心点。"""
    from goalx_backend.modelling.gbm_model import (
        DEFAULT_MIN_DATA_IN_LEAF,
        _tuning_grid,
    )

    grid = _tuning_grid()
    assert len(grid) == 9
    assert {g[0] for g in grid} == {0.01, 0.05, 0.2}
    assert {g[1] for g in grid} == {7, 15, 31}
    assert all(g[2] == DEFAULT_MIN_DATA_IN_LEAF for g in grid)
    # 轴心（历史固定形态所在列）必须在格内
    assert (0.05, 15, DEFAULT_MIN_DATA_IN_LEAF) in grid


def test_tune_below_min_pool_returns_none():
    """池 <500 → None（引擎回退历史固定形态，prereg §1.2 门槛）。"""
    from goalx_backend.modelling.gbm_model import (
        GBM_TUNING_MIN_POOL,
        tune_gbm_model,
    )

    samples = [*_deep_samples(200, 50.0, "H"), *_deep_samples(200, -50.0, "A")]
    assert len(samples) < GBM_TUNING_MIN_POOL
    assert tune_gbm_model(samples) is None


def test_tune_deterministic_replay():
    """同池重放同选择（含 best_iteration/val_logloss——确定性纪律）。"""
    from goalx_backend.modelling.gbm_model import tune_gbm_model

    samples = [*_deep_samples(260, 50.0, "H"), *_deep_samples(260, -50.0, "A")]
    assert tune_gbm_model(samples) == tune_gbm_model(samples)


def test_select_best_tie_break_lexicographic():
    """严格并列 tie-break：先圆 1e-12，再 (nl, mdl, lr) 字典序升。"""
    from goalx_backend.modelling.gbm_model import GBMTuningChoice, _select_best

    def choice(nl: int, mdl: int, lr: float, loss: float) -> GBMTuningChoice:
        return GBMTuningChoice(lr, nl, mdl, 10, loss)

    tied = [
        choice(31, 20, 0.01, 1.0),
        choice(7, 20, 0.2, 1.0),
        choice(7, 100, 0.01, 1.0),
        choice(15, 20, 0.05, 1.0),
    ]
    assert _select_best(tied) == choice(7, 20, 0.2, 1.0)
    # 1e-13 差（圆整半径内）=并列；真差 1e-11 不并列
    near = [choice(31, 20, 0.01, 1.0), choice(7, 20, 0.2, 1.0 + 1e-13)]
    assert _select_best(near) == choice(7, 20, 0.2, 1.0 + 1e-13)
    apart = [choice(31, 20, 0.01, 1.0 + 1e-11), choice(7, 20, 0.2, 1.0)]
    assert _select_best(apart) == choice(7, 20, 0.2, 1.0)


def test_tuning_val_tail_drives_selection_metric():
    """验证尾真实进入 ES/选择度量：同训练子集、可学 vs 打乱验证尾分层。"""
    import random as _random

    from goalx_backend.modelling.gbm_model import tune_gbm_model

    learnable = [
        # H/A 交错池（验证尾双类齐备——打乱才真实破坏可学性）
        (
            _feature_row_with(80.0 if i % 2 == 0 else -80.0),
            "H" if i % 2 == 0 else "A",
        )
        for i in range(520)
    ]
    shuffled = list(learnable)
    tail_n = int(len(shuffled) * 0.2)
    tail = shuffled[-tail_n:]
    labels = [t[1] for t in tail]
    _random.Random(20261114).shuffle(labels)
    shuffled[-tail_n:] = [
        (feat, lbl) for (feat, _old), lbl in zip(tail, labels, strict=True)
    ]
    a = tune_gbm_model(learnable)
    b = tune_gbm_model(shuffled)
    assert a is not None
    assert b is not None
    assert a.val_logloss < b.val_logloss  # 打乱验证尾抬升最优 val logloss


def test_fit_explicit_legacy_kwargs_byte_identical():
    """缺省路径逐字节同旧（票 08 红线）：显式旧常量 kwargs == 无 kwargs。"""
    samples = [*_deep_samples(60, 100.0, "H"), *_deep_samples(60, -100.0, "A")]
    default_fit = fit_gbm_model(samples, train_window_end="d")
    legacy_fit = fit_gbm_model(
        samples,
        train_window_end="d",
        learning_rate=0.05,
        num_leaves=15,
        min_data_in_leaf=20,
        num_boost_round=100,
    )
    probe = _feature_row_with(30.0)
    assert default_fit.predict(probe) == legacy_fit.predict(probe)
    assert default_fit.data_fingerprint == legacy_fit.data_fingerprint


def test_fit_tuned_kwargs_change_predictions():
    """调参 kwargs 生效：不同超参⇒不同预测（超参身份由调用方入 run params）。"""
    samples = [*_deep_samples(60, 100.0, "H"), *_deep_samples(60, -100.0, "A")]
    base = fit_gbm_model(samples, train_window_end="d")
    tuned = fit_gbm_model(
        samples, train_window_end="d", learning_rate=0.2, num_leaves=31
    )
    probe = _feature_row_with(30.0)
    assert base.predict(probe) != tuned.predict(probe)
    assert base.data_fingerprint == tuned.data_fingerprint  # 指纹=数据身份不掺超参


def test_gbm_tuning_summary_shape():
    """summary 块：调参/回退分账 + per-era/per-year top 配置（确定性）。"""
    from goalx_backend.modelling.gbm_model import gbm_tuning_summary

    log = [
        {
            "week": "2023-W30",
            "competition": "E0",
            "era": "trajectory",
            "n_pool": 600,
            "fallback": False,
            "learning_rate": 0.05,
            "num_leaves": 7,
            "min_data_in_leaf": 20,
            "best_iteration": 42,
            "val_logloss": 1.01,
        },
        {
            "week": "2023-W31",
            "competition": "E0",
            "era": "trajectory",
            "n_pool": 610,
            "fallback": False,
            "learning_rate": 0.2,
            "num_leaves": 7,
            "min_data_in_leaf": 20,
            "best_iteration": 12,
            "val_logloss": 1.02,
        },
        {
            "week": "2023-W32",
            "competition": "E0",
            "era": "psc_proxy",
            "n_pool": 400,
            "fallback": True,
        },
    ]
    summary = gbm_tuning_summary(log)
    assert summary["n_weeks"] == 3
    assert summary["tuned_weeks"] == 2
    assert summary["fallback_weeks"] == 1
    assert summary["config_counts"] == {"0.05/7/20": 1, "0.2/7/20": 1}
    assert summary["mean_best_iteration"] == 27.0
    assert summary["per_era"]["trajectory"] == {
        "n": 2,
        "top_config": "0.05/7/20",  # 并列 1-1 取字典序小
    }
    assert "psc_proxy" not in summary["per_era"]  # 回退周不冒充调参周
    assert summary["per_year"]["2023"]["n"] == 2
    assert gbm_tuning_summary([]) == {"n_weeks": 0}


# --- 票 08：引擎调参接线 ---


def _prediction_rows(face, run_id: int) -> list[tuple[object, ...]]:
    """预测面逐字节读（run 身份列外全列，重放/回退一致性断言用）。"""
    return [
        tuple(row)
        for row in face.execute(
            """
            SELECT match_key, match_date, had_probs, fair_probs, fair_source,
                   model_fingerprint, train_window_end
            FROM backtest_predictions WHERE run_id = ? ORDER BY match_key
            """,
            (run_id,),
        ).fetchall()
    ]


@pytest.mark.slow
def test_engine_gbm_tuning_grid_engaged(gold_env):
    """调参轮全链（池 ≥500 周真实调参）：run params/summary 块/无前视断言。"""
    import json

    from goalx_backend.evaluation import backtest as bt

    rows = _gold_rows(3, 640)
    with gold_env(rows) as (face, duck_con, store):
        start = _warm_start(rows, warmup=560)  # 首预测周池=560 ≥ 调参门槛
        result = bt.run_backtest(
            face,
            duck_con,
            store,
            bt.BacktestParams(
                competitions=("E0",),
                start=start,
                min_train_matches=50,
                model="gbm",
                gbm_tuning="grid",
            ),
            label="gbm-tuned",
        )
        assert result.predictions > 0
        params = json.loads(
            face.execute(
                "SELECT params FROM backtest_runs WHERE id=?", (result.run_id,)
            ).fetchone()["params"]
        )
        assert params["gbm_tuning"] == "grid"  # 不同超参形态⇒不同 run 身份
        summary = bt.run_summary(face, result.run_id) or {}
        tuning = summary["gbm_tuning"]
        assert tuning["tuned_weeks"] > 0
        assert tuning["fallback_weeks"] == 0
        assert tuning["config_counts"]
        assert tuning["per_era"]
        assert tuning["per_year"]
        # correctness-review F2：逐周调参日志按 prereg §5 承诺落 summary
        weekly = tuning["weekly_log"]
        assert len(weekly) == tuning["n_weeks"]
        tuned_rows = [e for e in weekly if not e["fallback"]]
        assert tuned_rows  # 池 ≥门槛 的周=全字段行
        for entry in tuned_rows:
            assert {
                "week",
                "competition",
                "era",
                "n_pool",
                "fallback",
                "learning_rate",
                "num_leaves",
                "min_data_in_leaf",
                "best_iteration",
                "val_logloss",
            } <= set(entry)
        # 无前视断言（先例 test_backtest.py:501）：调参/复拟合只用 cutoff 前池
        for row in face.execute(
            "SELECT match_date, train_window_end FROM backtest_predictions"
            " WHERE run_id = ?",
            (result.run_id,),
        ).fetchall():
            assert str(row["train_window_end"]) < str(row["match_date"])


@pytest.mark.slow
def test_engine_gbm_tuning_replay_deterministic(gold_env):
    """同种子重放逐字节一致（先例 test_backtest.py:517）：预测+summary 同。"""
    from goalx_backend.evaluation import backtest as bt

    rows = _gold_rows(3, 640)
    with gold_env(rows) as (face, duck_con, store):
        start = _warm_start(rows, warmup=560)
        params = bt.BacktestParams(
            competitions=("E0",),
            start=start,
            min_train_matches=50,
            model="gbm",
            gbm_tuning="grid",
        )
        first = bt.run_backtest(face, duck_con, store, params, label="tune-a")
        second = bt.run_backtest(face, duck_con, store, params, label="tune-b")
        assert _prediction_rows(face, first.run_id) == _prediction_rows(
            face, second.run_id
        )
        assert bt.run_summary(face, first.run_id) == bt.run_summary(face, second.run_id)


def test_engine_gbm_tuning_fallback_matches_default(gold_env):
    """池 <500 回退历史固定形态：预测与 off 调参 run 逐字节一致+计数留痕。"""
    from goalx_backend.evaluation import backtest as bt

    rows = [r for seed in (1, 2) for r in _gold_rows(seed, 160)]
    with gold_env(rows) as (face, duck_con, store):
        start = _warm_start(rows, warmup=110)
        common = {
            "competitions": ("E0",),
            "start": start,
            "min_train_matches": 50,
            "model": "gbm",
        }
        base = bt.run_backtest(
            face, duck_con, store, bt.BacktestParams(**common), label="gbm-off"
        )
        tuned = bt.run_backtest(
            face,
            duck_con,
            store,
            bt.BacktestParams(**common, gbm_tuning="grid"),
            label="gbm-fallback",
        )
        # 全部周池 <500 ⇒ 回退形态=默认形态（不调参路径行为不变红线）
        assert _prediction_rows(face, base.run_id) == _prediction_rows(
            face, tuned.run_id
        )
        assert tuned.skipped.get("gbm_tuning_fallback_weeks", 0) > 0
        summary = bt.run_summary(face, tuned.run_id) or {}
        block = summary["gbm_tuning"]
        assert block["n_weeks"] > 0
        assert block["fallback_weeks"] == block["n_weeks"]
        assert block["tuned_weeks"] == 0
        # correctness-review F2：回退周行也落 weekly_log（无配置键，诚实形态）
        weekly = block["weekly_log"]
        assert len(weekly) == block["n_weeks"]
        for entry in weekly:
            assert entry["fallback"] is True
            assert {"week", "competition", "era", "n_pool"} <= set(entry)
            assert "learning_rate" not in entry  # 回退行不带配置冒充


def test_engine_gbm_tuning_identity_discriminates(gold_env):
    """不同超参形态⇒不同 run 身份（票 11 指纹+run params 判别）：
    同数据 off vs grid 两 run 的 params JSON 不同——调参重跑溯源不被
    旧指纹吞掉（数据指纹同、超参身份由 params+调参日志承载）。"""
    import json

    from goalx_backend.evaluation import backtest as bt

    rows = [r for seed in (1, 2) for r in _gold_rows(seed, 160)]
    with gold_env(rows) as (face, duck_con, store):
        start = _warm_start(rows, warmup=110)
        common = {
            "competitions": ("E0",),
            "start": start,
            "min_train_matches": 50,
            "model": "gbm",
        }
        ids = []
        for label, tuning in (("id-off", "off"), ("id-grid", "grid")):
            run = bt.run_backtest(
                face,
                duck_con,
                store,
                bt.BacktestParams(**common, gbm_tuning=tuning),
                label=label,
            )
            ids.append(run.run_id)
        payloads = [
            face.execute(
                "SELECT params FROM backtest_runs WHERE id=?", (rid,)
            ).fetchone()["params"]
            for rid in ids
        ]
        assert payloads[0] != payloads[1]
        assert json.loads(payloads[0])["gbm_tuning"] == "off"
        assert json.loads(payloads[1])["gbm_tuning"] == "grid"


def test_engine_dc_model_with_tuning_fails_loud(gold_env):
    """调参档只许 gbm：dc 臂+grid fail-loud（票 08 DC 对照臂同车不调参）。"""
    from goalx_backend.evaluation import backtest as bt

    with gold_env(_gold_rows(1, 40)) as (face, duck_con, store):
        with pytest.raises(ValueError, match="仅 model=gbm"):
            bt.run_backtest(
                face,
                duck_con,
                store,
                bt.BacktestParams(competitions=("E0",), model="dc", gbm_tuning="grid"),
                label="bad-arm",
            )


def test_engine_invalid_tuning_fails_loud(gold_env):
    from goalx_backend.evaluation import backtest as bt

    with gold_env(_gold_rows(1, 40)) as (face, duck_con, store):
        with pytest.raises(ValueError, match="未知 GBM 调参档"):
            bt.run_backtest(
                face,
                duck_con,
                store,
                bt.BacktestParams(  # type: ignore[arg-type]
                    competitions=("E0",), model="gbm", gbm_tuning="bogus"
                ),
                label="bad-tuning",
            )


def test_classification_underflow_is_guarded() -> None:
    from goalx_backend.modelling.gbm_model import GBMArtifact

    class Booster:
        def predict(self, *args, **kwargs):
            return [[1e-15, 0.4, 0.6]]

    predicted = GBMArtifact(Booster(), ("lag",), "2026-01-01", "digest").predict({})
    assert min(predicted.values()) >= 1e-7
    assert sum(predicted.values()) == pytest.approx(1.0)
