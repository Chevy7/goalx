#!/usr/bin/env python3
"""票 28 · 步骤 3b：经济门语义补账（读后增补件，零统计读数重算）。

来源与定位（随报告 §0 落账）：步骤 3 读数产出后发现冻结实现层约定 §12
的「可捕获漂移=正确报向行条件均值」是**有偏估计**——下注者不能以未来
正确性为条件（错向行的损失不入账），prereg 字面「可捕获漂移>执行成本
参照」的可执行语义=**无条件策略 EV**（全体带号行 sign(f)×(6h→收盘
规范腿漂移) 均值）。本步只补算该量+特征③信息时点矛盾量化，**不触碰**
任何统计检验（步骤 3 机器账原样封存，两口径并报、以 prereg 语义口径
为判决门——保守方向）。

同因量化：ma12 GBM 臂预测的信息截止=train_window_end（match_date 前
1–7 天，中位 1 天），晚于 t_6h（开盘提前量中位 ~245h）——特征③对
「下注时点=开盘后 6h 内」不可执行（模型 prob 在下注时点尚不存在）。

产物：``reports/28-e61-econ-ev.json``（tracked）。
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import e61_lib as L  # noqa: E402
from step3_stats import fvalue  # noqa: E402

REPORTS = HERE.parents[1] / "reports"


def main() -> int:
    rows = [json.loads(l) for l in gzip.open(L.FACES_GZ, "rt")]

    econ: dict = {}
    for market in L.MARKETS:
        mr = [r for r in rows if r["market"] == market]
        for fname in ("f1", "f3"):
            ev_vals = []
            for r in mr:
                v = fvalue(r, fname)
                if v is None or r["tgt"] is None or r["d6_vec"] is None:
                    continue
                leg = int(r[fname]["leg"]) if market == "1x2" else 0
                ev_vals.append(float(np.sign(v)) * r["d6_vec"][leg])
            econ[f"{fname}:{market}"] = {
                "n": len(ev_vals),
                "unconditional_ev_pp": round(float(np.mean(ev_vals)), 4) if ev_vals else None,
                "gate_pp": L.ECON_GATE_PP,
                "gate_pass_unconditional": (
                    bool(ev_vals) and float(np.mean(ev_vals)) > L.ECON_GATE_PP
                ),
            }

    # 特征③信息时点：模型截止 lag 分布 + t_6h 对照
    con = sqlite3.connect(f"file:{L.MA12_DB}?mode=ro", uri=True)
    lags = con.execute(
        "SELECT julianday(match_date) - julianday(train_window_end) AS lag, count(*) "
        "FROM backtest_predictions WHERE run_id = ? GROUP BY lag ORDER BY 2 DESC LIMIT 5",
        (L.GBM_RUN_ID,),
    ).fetchall()
    con.close()
    lead = [(r["kms"] - r["t_6h"]) / 86_400_000.0 for r in rows if r["market"] == "1x2"]
    timing = {
        "model_cutoff_lag_days_top": [(float(a), int(b)) for a, b in lags],
        "t6h_to_kickoff_days": {
            "median": round(float(np.median(lead)), 2),
            "p10": round(float(np.quantile(lead, 0.10)), 2),
            "p90": round(float(np.quantile(lead, 0.90)), 2),
        },
        "conclusion": (
            "模型信息截止（T−1..T−7，中位 T−1）晚于 t_6h（中位 T−10.2）——"
            "特征③在下注时点不可得，E-61 下注时点 PIT 条款对③不可执行"
        ),
    }
    out = {
        "role": "读后增补：经济门 prereg 语义口径（无条件策略 EV）——步骤 3 条件口径有偏（错向损失不入账）；统计读数零重算",
        "unconditional_ev": econ,
        "f3_timing": timing,
    }
    (REPORTS / "28-e61-econ-ev.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for k, v in econ.items():
        print(f"{k:10s} n={v['n']:6d} 无条件EV={v['unconditional_ev_pp']!s:>8}pp "
              f"过门={v['gate_pass_unconditional']}")
    print("补账 → reports/28-e61-econ-ev.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
