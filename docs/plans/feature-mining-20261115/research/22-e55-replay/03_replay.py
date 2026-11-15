#!/usr/bin/env python3
"""E-55 单次历史回放（票 22 执行件；prereg 19-motivation §1-§8 冻结协议逐字执行）。

一读不回头：本脚本产读数即落账（22-replay.json+raw-output+逐场轨迹
gz），零 peeking、零中间选型读数外泄。流程（§2/§4/§6）：

1. 装配判读面（face_assembly；联赛行主判 H-W1/W2、H-W3 主形态
   nextlg/pairing_pit_safe=1）；
2. 开发窗（1718–2122，备案 e55_common §2）τ∈{0.05,0.10,0.20} 28 日
   expanding 月滚 CV（逐场合并 mean log-loss，并列取更小 τ）+ z 标准化
   统计量冻结；
3. 全窗 28 日 expanding refit 网格出逐场样本外预测（暖机段=首 28 日只训
   不读，机械剔除留痕）；
4. 主读数=逐场配对 log-loss 差（单侧 t 主判+DM(1)+RPS 共报），BH 族
   m_full=3（库内助手双报口径：全分母/过滤分母，供给门槛=假设级 n≥200
   与 p 无关）；
5. 敏感性臂只报不判：Shin 锚、H-W2 联赛+杯注记臂、H-W3 next_* 臂
   （end_state 注记）、联赛分层描述格、逐季 era 臂；
6. σ_d 功效补齐（§8-④ 放行：只入功效不入判据——MDE₈₀ 随报）；
7. 逐场轨迹持久化（教训 #35）：judge 行全量落 gz CSV。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e55_common import (  # noqa: E402
    ALPHA_ONE_SIDED,
    DEV_SEASONS,
    M_FULL,
    REFIT_STEP_DAYS,
    SUPPLY_N_FLOOR,
    TAU_GRID,
    Standardizer,
    fit_map,
    logloss_vec,
    paired_reading,
    probs_mat,
    rps_reading,
    rps_vec,
)
from face_assembly import FaceRow, assemble_face  # noqa: E402

from goalx_backend.data import corpus_duckdb  # noqa: E402
from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    bh_with_supply_filter,
)

REPORTS = HERE.parents[1] / "reports"
DAY = timedelta(days=REFIT_STEP_DAYS)
FEATS: dict[str, tuple[str, ...]] = {
    "W1": (
        "seg_early", "seg_late",
        "home_rank_pre", "home_title_gap", "home_bottom_gap",
        "home_rank_from_bottom",
        "away_rank_pre", "away_title_gap", "away_bottom_gap",
        "away_rank_from_bottom",
        "rank_diff", "title_gap_diff", "bottom_gap_diff",
        "rank_from_bottom_diff",
    ),
    "W2": (
        "home_m7", "home_m14", "home_short_rest", "home_off_season",
        "away_m7", "away_m14", "away_short_rest", "away_off_season",
        "m7_diff", "m14_diff", "short_rest_diff",
    ),
    "W3": ("hold_home", "hold_away", "hold_diff"),
}


def _arm_q(row: FaceRow, arm: str) -> tuple[float, float, float]:
    return row.q if arm == "main" else row.q_shin


def _design(
    rows: list[FaceRow], std: Standardizer, feats: tuple[str, ...], arm: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    q = np.array([_arm_q(r, arm) for r in rows])
    z = np.array([std.row_vector(r.z, feats) for r in rows])
    y = np.array([r.outcome for r in rows])
    return q, z, y


def tau_cv(
    dev: list[FaceRow], std: Standardizer, feats: tuple[str, ...]
) -> tuple[dict[float, float], float]:
    """开发窗 28 日 expanding CV（E-40 同律：折点起于面首场，逐场合并）。"""
    dev_sorted = sorted(dev, key=lambda r: (r.kickoff, r.sid))
    start = dev_sorted[0].kickoff
    end = dev_sorted[-1].kickoff
    folds: list[tuple[Any, Any]] = []
    point = start
    while point + DAY <= end:
        folds.append((point, point + DAY))
        point += DAY
    losses: dict[float, list[float]] = {t: [] for t in TAU_GRID}
    for tau in TAU_GRID:
        for cut, nxt in folds:
            train = [r for r in dev_sorted if r.kickoff < cut]
            evals = [r for r in dev_sorted if cut <= r.kickoff < nxt]
            if not train or not evals:
                continue
            q, z, y = _design(train, std, feats, "main")
            theta = fit_map(q, z, y, tau)
            qe, ze, ye = _design(evals, std, feats, "main")
            p = probs_mat(qe, ze, theta)
            losses[tau].extend(float(v) for v in logloss_vec(ye, p))
    means = {t: float(np.mean(v)) for t, v in losses.items() if v}
    if not means:
        raise RuntimeError("τ CV 无 eval 损失——装配面异常")
    best = min(means, key=lambda t: (means[t], t))
    return means, best


def rolling_predictions(
    face: list[FaceRow],
    std: Standardizer,
    feats: tuple[str, ...],
    tau: float,
    arm: str,
) -> tuple[dict[str, tuple[float, float, float]], int]:
    """
    全窗 28 日 expanding refit 网格（锚=面首场 kickoff）。

    训练=网格点前一切面行（跨季 expanding）；暖机段（首 28 日）只训不读。
    返回 (sid→p̂, 暖机段剔除行数)。
    """
    rows = sorted(face, key=lambda r: (r.kickoff, r.sid))
    anchor = rows[0].kickoff
    last = rows[-1].kickoff
    grid_start = anchor + DAY
    probs: dict[str, tuple[float, float, float]] = {}
    point = grid_start
    while point <= last:
        nxt = point + DAY
        seg = [r for r in rows if point <= r.kickoff < nxt]
        if seg:
            train = [r for r in rows if r.kickoff < point]
            if train:
                q, z, y = _design(train, std, feats, arm)
                theta = fit_map(q, z, y, tau)
                qe, ze, _ye = _design(seg, std, feats, arm)
                p = probs_mat(qe, ze, theta)
                for r, prob in zip(seg, p, strict=True):
                    probs[r.sid] = (float(prob[0]), float(prob[1]), float(prob[2]))
        point = nxt
    warmup = sum(1 for r in rows if r.kickoff < grid_start)
    missing = [r.sid for r in rows if r.kickoff >= grid_start and r.sid not in probs]
    if missing:
        raise RuntimeError(f"读数行未获预测（{len(missing)} 行）——网格覆盖异常")
    return probs, warmup


def run_hypothesis(
    key: str,
    face: list[FaceRow],
    say: Any,
    *,
    frozen: tuple[Standardizer, float] | None = None,
) -> dict[str, Any]:
    """单假设：τ CV→冻结→全窗回放→主读数（main/Shin 双臂）。

    frozen 传入=敏感性臂沿用主口径冻结 (std, τ*)（E-40 头注 §7：臂不另选
    τ/统计量——τ 按假设选、不按臂选）。
    """
    feats = FEATS[key]
    dev = [r for r in face if r.season in DEV_SEASONS]
    if not dev:
        raise RuntimeError(f"{key} 开发窗空——装配面异常")
    # 恒等式内检绊线（#31 形态；correctness F6 升强）：任一特征零方差
    # =装配缺陷（块未接线/单键漏接均抓——首跑废读教训落码），读数产出
    # 前 fail-loud。合法冻结块各特征在开发窗均应变动（实测三面全过）。
    probe = np.array(
        [
            [0.0 if (v := r.z.get(f)) is None else v for f in feats]
            for r in dev[:2000]
        ]
    )
    dead = [
        f for f, s in zip(feats, probe.std(axis=0), strict=True) if s <= 0.0
    ]
    if dead:
        raise RuntimeError(
            f"H-{key} 特征块结构性退化（零方差特征: {dead}）——装配缺陷，"
            "读数前 fail-loud（候选教训 #36 绊线）"
        )
    if frozen is not None:
        std, best_tau = frozen
        means = {}
        say(f"  [{key}]（臂）n={len(face)}（dev {len(dev)}） τ 沿用主口径 {best_tau}")
    else:
        std = Standardizer.fit(dev, feats)
        means, best_tau = tau_cv(dev, std, feats)
        say(
            f"  [{key}] n={len(face)}（dev {len(dev)}） τ CV: "
            f"{ {t: round(v, 6) for t, v in means.items()} } → τ*={best_tau}"
        )
    out: dict[str, Any] = {
        "n_face": len(face),
        "n_dev": len(dev),
        "tau_cv": {str(t): v for t, v in means.items()},
        "tau_star": best_tau,
        "std_frozen": {"mean": std.mean, "sd": std.sd},
        "arms": {},
        "trajectory_rows": 0,
    }
    out["_frozen"] = (std, best_tau)
    arm_out: dict[str, Any] = {}
    trajectories: dict[str, list[dict[str, object]]] = {}
    for arm in ("main", "shin"):
        probs, warmup = rolling_predictions(face, std, feats, best_tau, arm)
        read_rows = sorted(
            (r for r in face if r.sid in probs), key=lambda r: (r.kickoff, r.sid)
        )
        q_arr = np.array([_arm_q(r, arm) for r in read_rows])
        y = np.array([r.outcome for r in read_rows])
        p_arr = np.array([probs[r.sid] for r in read_rows])
        base_ll = logloss_vec(y, q_arr)
        model_ll = logloss_vec(y, p_arr)
        reading = paired_reading(base_ll, model_ll)
        arm_out[arm] = {
            "warmup_excluded": warmup,
            "primary": reading,
        }
        if arm == "main":
            arm_out[arm]["rps"] = rps_reading(rps_vec(y, q_arr), rps_vec(y, p_arr))
        say(
            f"  [{key}|{arm}] n={reading['n']} Δ={reading.get('mean', float('nan')):+.6f}"
            f" SE={reading.get('se', float('nan')):.6f}"
            f" p_t={reading['p_t']:.4g} DM={reading.get('dm')}"
            f" MDE80={reading.get('mde80', float('nan')):.6f}"
        )
        trajectories[arm] = [
            {
                "sid": r.sid,
                "kickoff": r.kickoff.isoformat(sep=" "),
                "league": r.league,
                "season": r.season,
                "outcome": r.outcome,
                "q_h": _arm_q(r, arm)[0],
                "q_d": _arm_q(r, arm)[1],
                "q_a": _arm_q(r, arm)[2],
                "p_h": probs[r.sid][0],
                "p_d": probs[r.sid][1],
                "p_a": probs[r.sid][2],
                "ll_base": float(b),
                "ll_model": float(m),
                "d": float(b - m),
            }
            for r, b, m in zip(read_rows, base_ll, model_ll, strict=True)
        ]
        out["trajectory_rows"] = len(trajectories[arm])
    out["arms"] = arm_out
    out["_trajectories"] = trajectories
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument(
        "--out", default=str(REPORTS / "22-replay.json")
    )
    parser.add_argument(
        "--raw-out", default=str(REPORTS / "22-raw-output-replay.txt")
    )
    parser.add_argument(
        "--trajectory-dir", default=str(REPORTS / "22-trajectories")
    )
    args = parser.parse_args()

    lines: list[str] = []
    say = lines.append
    say(
        f"=== E-55 战意族单次历史回放 · {datetime.now().astimezone().isoformat(timespec='seconds')} ==="
    )
    say(
        "冻结协议=research/19-motivation-prereg-draft.md §8（2026-11-15）；"
        "仪器=E-40 线性 log-odds×强收缩复用；基线=源T top-8 中位去水共识（简单归一主锚）"
    )
    with corpus_duckdb.reader() as duck_con:
        if duck_con is None:
            raise SystemExit("corpus duckdb 桥降级——回放无法装配")
        faces, account, frozen, arms = assemble_face(args.research_db, duck_con)

    say(
        f"装配账：{json.dumps(account, ensure_ascii=False)}"
    )
    say(f"H-W3 Elo 冻结统计量（开发窗）：{json.dumps(frozen)}")

    results: dict[str, Any] = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "assembly": account,
        "hw3_elo_frozen": frozen,
        "hypotheses": {},
        "sensitivity": {},
    }
    trajectories_all: dict[str, dict[str, list[dict[str, object]]]] = {}
    frozen_by_key: dict[str, tuple[Standardizer, float]] = {}
    for key in ("W1", "W2", "W3"):
        say(f"--- H-{key}（{'轮次段位×榜位利害' if key == 'W1' else '密集度疲劳' if key == 'W2' else '留力'}）---")
        res = run_hypothesis(key, faces[key], say)
        trajectories_all[key] = res.pop("_trajectories")
        frozen_by_key[key] = res.pop("_frozen")
        results["hypotheses"][key] = res

    # —— BH 族 m_full=3（§4：单侧 α=0.05、q=0.05；双报口径走库内助手） ——
    candidates = [
        Candidate(
            key=f"H-{k}",
            p=results["hypotheses"][k]["arms"]["main"]["primary"]["p_t"],
            supply=float(results["hypotheses"][k]["arms"]["main"]["primary"]["n"]),
        )
        for k in ("W1", "W2", "W3")
    ]
    bh = bh_with_supply_filter(
        candidates,
        supply_ok=lambda c: c.supply >= SUPPLY_N_FLOOR,
        alpha=ALPHA_ONE_SIDED,
    )
    results["bh"] = bh.as_report()
    say("== BH（族 m_full=3，单侧 α=0.05；供给门槛 n≥200 与 p 无关）==")
    for k in ("W1", "W2", "W3"):
        say(
            f"  H-{k}: p={results['hypotheses'][k]['arms']['main']['primary']['p_t']:.4g}"
            f" → adj_filtered={bh.adj_p_filtered[f'H-{k}']:.4g}"
            f" adj_full={bh.adj_p_full[f'H-{k}']:.4g}"
            f"{'  ← BH 存活' if f'H-{k}' in bh.survivors else ''}"
        )
    say(
        f"== 判决面（过滤口径操作面）：存活 {sorted(bh.survivors) or '无'}；"
        f"全分母对照 {sorted(bh.survivors_full) or '无'} ==")

    # —— 敏感性臂（只报不判） ——
    say("--- 敏感性臂（只报不判）---")
    sens: dict[str, Any] = {}
    # 1. H-W2 联赛+杯注记臂
    cup_arm_rows = faces["W2"] + arms["W2_cup_arm"]
    res = run_hypothesis("W2", cup_arm_rows, say, frozen=frozen_by_key["W2"])
    sens["W2_league_plus_cup"] = {
        k: v for k, v in res.items() if k not in ("_trajectories", "_frozen")
    }
    trajectories_all["W2_cup_arm"] = res["_trajectories"]
    # 2. H-W3 next_* 臂（end_state 注记）
    res = run_hypothesis("W3", arms["W3_next_arm"], say, frozen=frozen_by_key["W3"])
    sens["W3_next_arm_end_state"] = {
        "next_fixture_semantics": "end_state_schedule（票 07 F4 消费约束随账明示）",
        **{k: v for k, v in res.items() if k not in ("_trajectories", "_frozen")},
    }
    trajectories_all["W3_next_arm"] = res["_trajectories"]
    # 3. 联赛分层描述格（主锚 main 臂，逐格 n/Δ/SE——不入分母不判读）
    league_cells: dict[str, dict[str, float]] = {}
    for key in ("W1", "W2", "W3"):
        tr = trajectories_all[key]["main"]
        by_lg: dict[str, list[float]] = {}
        for t in tr:
            by_lg.setdefault(str(t["league"]), []).append(float(t["d"]))
        for lg, ds in by_lg.items():
            arr = np.array(ds)
            se = float(arr.std(ddof=1) / np.sqrt(len(arr))) if len(arr) > 1 else None
            league_cells[f"H-{key}|{lg}"] = {
                "n": len(arr),
                "mean_d": float(arr.mean()),
                "se": se,
            }
    sens["league_stratification_descriptive"] = league_cells
    # 4. 逐季 era 臂（E-02「结构会漂」纪律；描述面）
    season_cells: dict[str, dict[str, float]] = {}
    for key in ("W1", "W2", "W3"):
        tr = trajectories_all[key]["main"]
        by_s: dict[str, list[float]] = {}
        for t in tr:
            by_s.setdefault(str(t["season"]), []).append(float(t["d"]))
        for s, ds in by_s.items():
            arr = np.array(ds)
            season_cells[f"H-{key}|{s}"] = {"n": len(arr), "mean_d": float(arr.mean())}
    sens["era_by_season_descriptive"] = season_cells
    results["sensitivity"] = sens

    # —— σ_d 功效补齐落账（§8-④：只入功效不入判据——主臂 σ_d/MDE 随报） ——
    power = {
        f"H-{k}": {
            "sigma_d": results["hypotheses"][k]["arms"]["main"]["primary"].get("sigma_d"),
            "se_mean": results["hypotheses"][k]["arms"]["main"]["primary"].get("se"),
            "mde80": results["hypotheses"][k]["arms"]["main"]["primary"].get("mde80"),
            "n": results["hypotheses"][k]["arms"]["main"]["primary"]["n"],
        }
        for k in ("W1", "W2", "W3")
    }
    results["power_fill_sigma_d"] = power
    say("== σ_d 功效补齐（只入功效不入判据，§8-④）==")
    for k, v in power.items():
        say(
            f"  {k}: σ_d={v['sigma_d']:.6f} nats n={v['n']}"
            f" MDE80=(2.128+0.8416)·SE={v['mde80']:.6f} nats"
            if v["sigma_d"] is not None
            else f"  {k}: 不可算"
        )

    # —— 落盘：读数 JSON+raw output+逐场轨迹 gz（#35） ——
    REPORTS.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tdir = Path(args.trajectory_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    n_rows = 0
    for key, by_arm in trajectories_all.items():
        for arm, rows in by_arm.items():
            path = tdir / f"{key.lower()}_{arm}.csv.gz"
            with gzip.open(path, "wt", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
            n_rows += len(rows)
    say(
        f"逐场轨迹落盘：{tdir}（{n_rows} 行 gz CSV——判读单元持久化，教训 #35）"
    )
    say(f"读数落账：{args.out}")
    Path(args.raw_out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
