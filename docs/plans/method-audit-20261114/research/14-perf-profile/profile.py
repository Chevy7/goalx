"""票 14 时间剖面：计时包装（monkeypatch 观察者）跑调参路径切片。

纪律：零数值路径改动——所有包装只测时不改数据（透传参数/返回值原样）；
本脚本产出的 run 与引擎直跑逐位一致由 compare.py（byte-match 门）实证。

用法（worktree 根）：
    uv run python docs/plans/method-audit-20261114/research/14-perf-profile/profile.py \
        [--competition E0] [--db data/ma14-perf.db]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import lightgbm as lgb

from goalx_backend.config import get_settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, connect_research
from goalx_backend.evaluation import backtest as bt
from goalx_backend.evaluation import metrics as ev
from goalx_backend.modelling import gbm_model

# ma08 run3（74min 读数 run）params 逐字段复刻（DB 读数），仅 competitions 切片
RUN3_PARAMS: dict[str, Any] = {
    "haircut": 0.112769853065198,
    "start": "2016-08-01",
    "end": None,
    "ev_threshold": 0.015,
    "kelly_fraction": 0.25,
    "ref_bankroll": 5000.0,
    "stake_cap": 50.0,
    "half_life_days": 365.0,
    "min_train_matches": 100,
    "parlay2": True,
    "max_sim_odds": 50.0,
    "markets": ("had", "hhad", "ttg"),
    "fair_source": "auto",
    "calibration": "isotonic",
    "calibration_min_samples": 200,
    "calibration_window": 1000,
    "fusion": "era",
    "fusion_min_samples": 200,
    "fusion_window": 1000,
    "residual": "off",
    "model": "gbm",
    "bet_filter": "off",
    "gbm_tuning": "grid",
}

REG: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])  # name -> [count, sec]
LGB_CALLS: list[dict[str, Any]] = []  # 逐 lgb.train 调用记录
BIG_DUMPS: list[int] = []  # >100KB 的 json.dumps 单次字节数（summary 面）
_CONTEXT: list[str] = []  # 调用上下文栈（tune/final 内层调用归类）

_TABLE_RE = re.compile(r"backtest_(\w+)")


def _timed(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """计时包装：在 tune/fit 上下文栈内调用时按栈路径分桶。"""

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            label = name if not _CONTEXT else f"{name}@{'/'.join(_CONTEXT)}"
            REG[label][0] += 1
            REG[label][1] += time.perf_counter() - t0

    return wrapper


def _ctx_timed(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """带上下文入栈的计时包装（tune/final 内层调用按栈顶归类）。"""

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        _CONTEXT.append(name)
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            dt = time.perf_counter() - t0
            top = _CONTEXT.pop()
            assert top == name  # 插桩自检（栈不平衡=包装漏包）
            label = name if not _CONTEXT else f"{name}@{'/'.join(_CONTEXT)}"
            REG[label][0] += 1
            REG[label][1] += dt

    return wrapper


class TimedConn:
    """sqlite 连接代理：execute/commit 计时（表+动词分桶），其余透传。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def execute(self, sql: str, *args: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return self._inner.execute(sql, *args)
        finally:
            dt = time.perf_counter() - t0
            verb = sql.lstrip().split(None, 1)[0].upper()
            table = _TABLE_RE.search(sql)
            key = f"db:{verb}:{table.group(1) if table else 'other'}"
            REG[key][0] += 1
            REG[key][1] += dt

    def commit(self) -> None:
        t0 = time.perf_counter()
        try:
            self._inner.commit()
        finally:
            REG["db:COMMIT"][0] += 1
            REG["db:COMMIT"][1] += time.perf_counter() - t0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def install() -> None:
    """装计时包装（观察者：透传一切参数与返回值）。"""
    # 模型面（gbm_model 内部名解析走模块全局）
    gbm_model._to_matrix = _timed("py:to_matrix", gbm_model._to_matrix)
    gbm_model._samples_fingerprint = _timed(
        "py:samples_fingerprint", gbm_model._samples_fingerprint
    )
    gbm_model.GBMArtifact.predict = _timed(
        "py:gbm_predict", gbm_model.GBMArtifact.predict
    )
    # bt 命名空间引用面（backtest.py 自 import 的名字）
    bt.tune_gbm_model = _ctx_timed("tune", bt.tune_gbm_model)
    bt.fit_gbm_model = _ctx_timed("fit", bt.fit_gbm_model)
    # 引擎周循环
    bt._fit_week_model = _timed("week:fit_week_model", bt._fit_week_model)
    bt._record_week_predictions = _timed(
        "week:record_week_predictions", bt._record_week_predictions
    )
    bt._place_week_bets = _timed("week:place_week_bets", bt._place_week_bets)
    bt._gbm_pool_advance = _timed("walk:gbm_pool_advance", bt._gbm_pool_advance)
    bt.fair_probs_from_gold = _timed("py:fair_probs", bt.fair_probs_from_gold)
    bt.fetch_decade_matches = _timed("prep:fetch_decade_matches", bt.fetch_decade_matches)
    bt.build_lag_features = _timed("prep:build_lag_features", bt.build_lag_features)
    bt.alpha_survival = _timed("summary:alpha_survival", bt.alpha_survival)
    bt.gbm_tuning_summary = _timed("summary:gbm_tuning_summary", bt.gbm_tuning_summary)
    # lightgbm
    orig_train = lgb.train
    orig_construct = lgb.Dataset.construct

    def timed_train(*args: Any, **kwargs: Any) -> Any:
        params = args[0] if args else kwargs.get("params", {})
        ctx = _CONTEXT[-1] if _CONTEXT else "?"
        t0 = time.perf_counter()
        booster = orig_train(*args, **kwargs)
        dt = time.perf_counter() - t0
        LGB_CALLS.append(
            {
                "ctx": ctx,
                "lr": params.get("learning_rate"),
                "nl": params.get("num_leaves"),
                "rounds": kwargs.get("num_boost_round"),
                "best_iter": getattr(booster, "best_iteration", None),
                "sec": round(dt, 4),
            }
        )
        REG[f"lgb:train[{ctx}]"][0] += 1
        REG[f"lgb:train[{ctx}]"][1] += dt
        return booster

    def timed_construct(self: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return orig_construct(self)
        finally:
            ctx = _CONTEXT[-1] if _CONTEXT else "?"
            REG[f"lgb:dataset_construct[{ctx}]"][0] += 1
            REG[f"lgb:dataset_construct[{ctx}]"][1] += time.perf_counter() - t0

    lgb.train = timed_train
    lgb.Dataset.construct = timed_construct
    # json.dumps（预测行逐场序列化 + summary 一次性大序列化）
    orig_dumps = json.dumps

    def timed_dumps(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        out = orig_dumps(*args, **kwargs)
        dt = time.perf_counter() - t0
        REG["py:json_dumps"][0] += 1
        REG["py:json_dumps"][1] += dt
        if len(out) > 100_000:
            BIG_DUMPS.append(len(out))
            REG["py:json_dumps_summary"][0] += 1
            REG["py:json_dumps_summary"][1] += dt
        return out

    json.dumps = timed_dumps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--competition", default="E0")
    parser.add_argument("--label", default=None)
    parser.add_argument("--db", default="data/ma14-perf.db")
    args = parser.parse_args(argv)
    label = args.label or f"ma14-perf-{args.competition.lower()}"

    install()

    settings = get_settings()
    store = CorpusStore(settings.corpus_root)
    duck = corpus_duckdb.connect(settings)
    rconn = TimedConn(connect_research(Path(args.db)))
    # 运行指纹 db 面=运行面库（fixtures 等表，CLI 同款接线）；worktree
    # data/ 无运行面库——只读接主仓活库（零写入，仅 SELECT 指纹面）
    ops_db = Path("/Users/chevy/Desktop/code/goalx/data/goalx.db")
    fconn = connect(ops_db, readonly=True) if ops_db.exists() else None
    params = bt.BacktestParams(competitions=(args.competition,), **RUN3_PARAMS)
    t0 = time.perf_counter()
    result = bt.run_backtest(
        rconn, duck, store, params, label=label, fingerprint_conn=fconn
    )
    t_run = time.perf_counter() - t0
    t1 = time.perf_counter()
    ev.compute_run_metrics(rconn, result.run_id)
    t_metrics = time.perf_counter() - t1
    duck.close()
    store.close()
    rconn._inner.close()
    if fconn is not None:
        fconn.close()

    total = t_run + t_metrics
    print(f"\n== profile: run={t_run:.1f}s metrics={t_metrics:.1f}s total={total:.1f}s ==")
    for name, (count, sec) in sorted(REG.items(), key=lambda kv: -kv[1][1]):
        print(f"{sec:9.2f}s  n={count:<7d} {name}")
    if BIG_DUMPS:
        print(f"summary dumps bytes: {BIG_DUMPS}")
    out = Path(args.db).with_suffix(".profile.json")
    out.write_text(
        json.dumps(
            {
                "wall": {"run": t_run, "metrics": t_metrics},
                "reg": {k: {"n": int(v[0]), "sec": v[1]} for k, v in REG.items()},
                "lgb_calls": LGB_CALLS,
                "big_dumps": BIG_DUMPS,
            },
            ensure_ascii=False,
        )
    )
    print(f"profile json -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
