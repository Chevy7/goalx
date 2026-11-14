"""票 14 §2 成本模型份额复算（correctness 批修 F2 补件）。

数据：ma12 run2（`ma12-gbm-tuned`，86min 全量 run）summary.gbm_tuning.
weekly_log——4,157 条（3,533 调参 + 624 回退），只读 URI 打开，零写入。

模型：ES boosting 每轮扫全池 → 调参周成本 = best_iteration × n_pool
（胜出格 best_iter 作 9 格迭代量代理）；回退周=固定 100 轮拟合。
公式变体（份额=E0/全联，E0 分子固定）：
  V1 和式 Σ_tuned           —— 调参周精确和（两侧同面）
  V2 和式全周面              —— 回退周按 100×n_pool 折算（两侧同面）
  V3 均值积式 tuned          —— n×mean(best_iter)×mean(n_pool)（乘积≠和式）
报告区间 12.5–12.7% = V3 下界 … V1 上界；对账=|变体−实测 12.06%| ≤0.7pp。

用法（worktree 根）：
    uv run python docs/plans/method-audit-20261114/research/14-perf-profile/ \
cost_model.py [--db …/goalx-research-ma12.db]（默认=主仓 .scratch run-artifacts 路径）
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from typing import Any

DB_DEFAULT = (
    "/Users/chevy/Desktop/code/goalx/.scratch/method-audit-20261114/"
    "run-artifacts/goalx-research-ma12.db"
)
RUN_LABEL = "ma12-gbm-tuned"  # ma12 run2（86min 全量）
COMPETITION = "E0"
FALLBACK_ROUNDS = 100  # 回退拟合固定 100 轮（报告 §1）
MEASURED_SHARE = 622.2 / 5160.0  # E0 切片 wall / 86min 全量（报告 §2）
RECONCILE_LIMIT_PP = 0.7  # 对账门（报告 §2：≤0.7pp）


def weekly_log(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, status, summary FROM backtest_runs WHERE label = ? ORDER BY id",
        (RUN_LABEL,),
    ).fetchall()
    done = [r for r in rows if str(r[1]) == "done"]
    if not done:
        raise ValueError(f"标签 {RUN_LABEL!r} 无 done run（fail-loud）")
    run_id, _, summary = done[-1]
    log = json.loads(summary)["gbm_tuning"]["weekly_log"]
    print(f"[source] run={run_id} label={RUN_LABEL} weekly_log={len(log)} 条")
    return log


def is_e0(e: dict[str, Any]) -> bool:
    return e["competition"] == COMPETITION


def rounds(e: dict[str, Any]) -> int:
    """该周 ES 轮数：调参周=best_iteration，回退周=固定 100 轮。"""
    return FALLBACK_ROUNDS if e.get("fallback") else int(e["best_iteration"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=DB_DEFAULT)
    args = parser.parse_args(argv)

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    log = weekly_log(conn)
    conn.close()
    tuned = [e for e in log if not e.get("fallback")]
    fallback = [e for e in log if e.get("fallback")]
    n_t, n_f = len(tuned), len(fallback)
    if n_t + n_f != len(log):
        raise AssertionError("回退位拆分不自洽（fail-loud）")

    # V1：和式 Σ_tuned（两侧均只计调参周）
    v1 = (
        sum(e["best_iteration"] * e["n_pool"] for e in tuned if is_e0(e))
        / sum(e["best_iteration"] * e["n_pool"] for e in tuned)
    )
    # V2：和式全周面（回退周按 100×n_pool 折算，两侧同面）
    v2 = (
        sum(rounds(e) * e["n_pool"] for e in log if is_e0(e))
        / sum(rounds(e) * e["n_pool"] for e in log)
    )
    # V3：均值积式 n×mean(best_iter)×mean(n_pool)（调参周面）
    by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in tuned:
        by_comp[e["competition"]].append(e)
    prod = {
        c: len(es)
        * sum(x["best_iteration"] for x in es)
        / len(es)
        * sum(x["n_pool"] for x in es)
        / len(es)
        for c, es in by_comp.items()
    }
    v3 = prod[COMPETITION] / sum(prod.values())

    variants = {
        "V1 和式 Σ_tuned": v1,
        "V2 和式全周面(回退@100轮)": v2,
        "V3 均值积式": v3,
    }
    lo, hi = min(variants.values()), max(variants.values())
    print(f"[tune-face] 调参 {n_t} + 回退 {n_f} = {len(log)} 周")
    for name, v in variants.items():
        print(f"[variant] {name}: {v * 100:.2f}%")
    print(f"[range] 公式变体区间 {lo * 100:.1f}–{hi * 100:.1f}%")
    dev_pp = abs(hi - MEASURED_SHARE) * 100
    print(f"[reconcile] 实测 {MEASURED_SHARE * 100:.2f}% 最大偏差 {dev_pp:.2f}pp")
    ok = (
        round(lo * 100, 1) == 12.5
        and round(hi * 100, 1) == 12.7
        and dev_pp <= RECONCILE_LIMIT_PP
    )
    verdict = "PASS" if ok else "FAIL"
    print(f"[gate] 区间 12.5–12.7% 且对账 ≤{RECONCILE_LIMIT_PP}pp: {verdict}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
