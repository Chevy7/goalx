#!/usr/bin/env python3
"""E-64 陈盘猎手——覆盖账（票 31 ①②；判读前置件，盲于赛果，一次性）。

供给门账（n 相关、p 无关——E-32 纪律；本票无预注册 n 地板，覆盖账如实
单列，小格按总账「无法识别」纪律在 03 判读侧注记）：

- 时间戳口径账（①步探明件随账落盘）；
- 联动漏斗：linked sid→窗内轨迹→上行移动事件→（确认点/护栏/JC 陈盘/
  信号带）逐级计数；
- 九格 n（滞后桶×幅度档）+ 移动事件幅度分布 + 轨迹相邻时距。

输出：reports/31-coverage.json + 下注面 .scratch/31-e64/bets.parquet
（无赛果字段——02 侧不读 goals）。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
import sys

sys.path.insert(0, str(HERE))

import e64_pipeline as P  # noqa: E402

REPORTS = HERE.parents[1] / "reports"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", default=".scratch/31-e64/extract")
    parser.add_argument("--bets-out", default=".scratch/31-e64/bets.parquet")
    parser.add_argument("--out", default=str(REPORTS / "31-coverage.json"))
    args = parser.parse_args()

    faces_by_sid, sharp_by_sid, jc_faces = P.load_faces(Path(args.extract))
    result = P.assemble(faces_by_sid, sharp_by_sid, jc_faces)
    P.write_bets_parquet(result.bets, Path(args.bets_out))

    bets_per_match: dict[str, int] = {}
    for b in result.bets:
        bets_per_match[b.jc_match_id] = bets_per_match.get(b.jc_match_id, 0) + 1
    multi = sum(1 for v in bets_per_match.values() if v > 1)

    # —— 信号刻度四读数供给校准（备案 7 裁定的第一手账；n 面、盲于赛果） ——
    import numpy as np

    # 确认延迟（F1）：下注面 t_bet−t_move 与 t_prev→t_bet 全程
    lags_min = [b.lag_ms / 60_000 for b in result.bets]
    spans_min = [(b.t_bet - b.t_prev) / 60_000 for b in result.bets]

    pool = np.array(result.signal_pool, dtype=np.float64)  # (p_new, o, p_devig)
    if pool.size:
        raw_gap = (pool[:, 0] - 1.0 / pool[:, 1]) * 100.0
        dev_gap = (pool[:, 0] - pool[:, 2]) * 100.0
        ev_sharp = (pool[:, 0] * pool[:, 1] - 1.0) * 100.0
        rev_gap = -raw_gap
        readings = {
            "A_pp_raw_implied_p_new_minus_q": {
                "n_over_11.7": int((raw_gap > 11.7).sum()),
                "max_pp": float(raw_gap.max()),
                "verdict": "空转（十年供给 0）",
            },
            "B_pp_devig_p_new_minus_jcfair": {
                "n_over_11.7": int((dev_gap > 11.7).sum()),
                "max_pp": float(dev_gap.max()),
                "verdict": "空转（十年供给 0）",
            },
            "C_return_ev_at_sharp_p_times_o_minus_1": {
                "n_over_11.7": int((ev_sharp > 11.7).sum()),
                "max_pct": float(ev_sharp.max()),
                "verdict": "采用（备案 7：与主统计量同刻度/E-09 同式；阈值 0.117 照冻结）",
            },
            "D_pp_reverse_q_minus_p_new": {
                "n_over_11.7": int((rev_gap > 11.7).sum()),
                "max_pp": float(rev_gap.max()),
                "verdict": "弃用（E-09 已杀死的逆向选择方向，非猎手语义）",
            },
            "pool_n": int(pool.shape[0]),
        }
    else:
        readings = {"pool_n": 0}

    report = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "timestamp_semantics": {
            "jc_published_at": "updateDate+updateTime 北京钟固定 UTC+8；秒级粒度（非零秒位 98.4%）",
            "sharp_published_at": "源T 分钟级粒度（10 万样本秒位非零=0）",
            "kickoff": "两侧同一北京墙钟（odds 面 tz-aware vs fixture_universe naive 逐行差=0）；一切比较用绝对时刻",
            "same_minute_ties": "JC 秒位消解（JC 变价晚于同分 sharp 观测 ⇒ 该变价在下注时点之后，PIT 成立）",
        },
        "coverage": result.account,
        "signal_readings": readings,
        "bets_summary": {
            "total_bets": len(result.bets),
            "matches_with_bets": len(bets_per_match),
            "matches_with_multi_bets": multi,
            "max_bets_per_match": max(bets_per_match.values()) if bets_per_match else 0,
        },
        # —— correctness 批修 F1：确认延迟分布（下注面口径；n 面、盲于赛果） ——
        "confirm_delay_min": {
            "n_bets": len(result.bets),
            "t_bet_minus_t_move_p50_min": float(np.median(lags_min)) if lags_min else None,
            "t_bet_minus_t_move_p90_min": float(np.percentile(lags_min, 90)) if lags_min else None,
            "t_prev_to_t_bet_p50_min": float(np.median(spans_min)) if spans_min else None,
            "note": "确认延迟=t_bet−t_move（下注面）；t_prev→t_bet 全程另列；"
            "轨迹相邻间隔（1,627 移动事件面）见 coverage.traj_prev_gap_min",
        },
        # —— correctness 批修 F6：past_deadline 桶口径注记（不重跑） ——
        "past_deadline_note": "同界结构性恒 0：抽取上界=移动窗上界=可售护栏线（开球−30min）"
        "⇒ t_bet 恒 ≤deadline、past_deadline 护栏在当前抽取口径下不可达——口径注记非经验读数",
        # —— correctness 批修 F5：sid 计数刻度钉值（±1 差异留档） ——
        "sid_move_caliber": {
            "sid_with_move_event_ge1pp": result.account["sid_with_move_event"],
            "any_up_tick_ge0_05pp_prefix_account": 25233,
            "reviewer_independent_recount": 25234,
            "note": "sid_with_move_event=过 1pp 档口径（现行机器账=1,332）；"
            "任一上行 tick（≥0.05pp、未过 1pp 档）=25,233（档界单位修正前的机器账字段值，"
            "报告 §2 引用钉此口径）；审查独立复算 25,234——±1 sid 差异留档（并列/边界语义），"
            "本票按机器账 25,233 钉死",
        },
    }
    P.json_dump(report, Path(args.out))
    print(
        f"coverage: bets={len(result.bets)} cells={result.account['bets_by_cell']} "
        f"funnel={result.account['funnel']}"
    )


if __name__ == "__main__":
    main()
