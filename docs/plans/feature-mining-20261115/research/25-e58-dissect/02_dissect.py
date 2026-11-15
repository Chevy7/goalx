#!/usr/bin/env python3
"""E-58 战意二次解剖·两臂历史回放（票 25 执行件；prereg-25 冻结协议逐字执行）。

一读不回头：本脚本产读数即落账（25-dissect.json+raw-output+逐场轨迹 gz），
零 peeking。流程（prereg §1/§2/§3）：

1. A 臂（时点变体）：同 W1/W2/W3 特征块（首读冻结定义逐字——只换锚）对
   **开盘锚**（top-8 中位开盘去水）条件增量；m_full=3 BH 双报；开盘锚
   σ_d 单独实测（只入功效）。
2. B 臂（精细化拆解）：新变量面（连续利害指数/分钟级疲劳 21 日主判/
   利害×密集度/利害×Elo 差/对手强度连续化）对**收盘锚**（E-55 同式）；
   m_full=5 BH 双报；σ_d 随读（只入功效，E-55 实测带参照）。
3. 敏感性臂只报不判：Shin 锚（全假设）、B2 7/14 日窗、B2 杯行注记臂。
4. 逐场轨迹持久化（教训 #35：judge 行 gz+研究库表 03_persist）。

读数保护：--read 拒绝覆盖既有读数产物（一读不回头的机械保证，E-57 同款）。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

from e58_common import (  # noqa: E402
    ALPHA_ONE_SIDED,
    DEV_SEASONS,
    E55_SIGMA_D_BAND,
    MDE80_Z_CELL_A,
    MDE80_Z_CELL_B,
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
from b_arm_face import assemble_b2  # noqa: E402

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data import corpus_duckdb  # noqa: E402
from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    bh_with_supply_filter,
)

REPORTS = HERE.parents[1] / "reports"
DAY = timedelta(days=REFIT_STEP_DAYS)

#: A 臂特征块（首读 22-e55-replay/03_replay.py FEATS 逐字）
FEATS_A: dict[str, tuple[str, ...]] = {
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

#: B 臂特征块（prereg-25 §2 清单；B3/B4=纯交互项（主效应归 B1/首读））
FEATS_B: dict[str, tuple[str, ...]] = {
    "B1": (
        "stakes_home", "stakes_away", "stakes_diff",
        "euro_band_home", "euro_band_away", "euro_band_diff",
        "eurox_home", "eurox_away", "eurox_diff",
    ),
    "B2": ("min21_home", "min21_away", "min21_diff"),
    "B3": (
        "sxm7_home", "sxm7_away", "sxm7_diff",
        "sxm14_home", "sxm14_away", "sxm14_diff",
    ),
    "B4": ("sxelo_home", "sxelo_away", "sxelo_diff"),
    "B5": (
        "nstr_elo_home", "nstr_elo_away", "nstr_elo_diff",
        "nstr_rank_home", "nstr_rank_away", "nstr_rank_diff",
    ),
}

FEATS_SENS: dict[str, tuple[str, ...]] = {
    "B2_min7": ("min7_home", "min7_away", "min7_diff"),
    "B2_min14": ("min14_home", "min14_away", "min14_diff"),
    "B2_cup_arm": ("min21_home", "min21_away", "min21_diff"),
}

LABELS = {
    "W1": "轮次段位×榜位利害（开盘锚）",
    "W2": "密集度疲劳（开盘锚）",
    "W3": "留力（开盘锚）",
    "B1": "连续利害指数+欧战带交互（收盘锚）",
    "B2": "分钟级疲劳 21 日主判（收盘锚）",
    "B3": "利害×密集度交互（收盘锚）",
    "B4": "利害×Elo 差交互（收盘锚）",
    "B5": "对手强度连续化（收盘锚）",
}


def _arm_q(row: FaceRow, arm: str) -> tuple[float, float, float]:
    return row.q if arm == "main" else row.q_shin


def _executor_sha256() -> dict[str, str]:
    """执行件指纹：读数管线四模块（本件+三本地依赖）运行时 sha256。

    F2 根因修（correctness E-55 F5 同族二发）：读后编辑自此与读数产物
    可鉴伪对照——指纹随 dissect.json 落盘，事后改脚本不改变已落账读数
    的出处钉值。
    """
    return {
        name: hashlib.sha256((HERE / name).read_bytes()).hexdigest()
        for name in (
            "e58_common.py",
            "face_assembly.py",
            "b_arm_face.py",
            "02_dissect.py",
        )
    }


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
    """开发窗 28 日 expanding CV（E-40/E-55 同律：折点起于面首场，逐场合并）。"""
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
    全窗 28 日 expanding refit 网格（锚=面首场 kickoff）——E-55 同式。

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
    mde_z_cell: float,
    frozen: tuple[Standardizer, float] | None = None,
    feats_override: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """单假设：τ CV→冻结→全窗回放→主读数（main/Shin 双臂）。

    frozen 传入=敏感性臂沿用主口径冻结 (std, τ*)（τ 按假设选、不按臂选）。
    feats_override=敏感性臂换窗（B2 7/14）时同结构键位。
    """
    feats = feats_override if feats_override is not None else (
        FEATS_A.get(key) or FEATS_B.get(key) or FEATS_SENS[key]
    )
    dev = [r for r in face if r.season in DEV_SEASONS]
    if not dev:
        raise RuntimeError(f"{key} 开发窗空——装配面异常")
    # 恒等式内检绊线（教训 #36）：特征块全零方差=装配缺陷（如块未接线），
    # 读数产出前 fail-loud（E-55 首跑废读教训落码）
    probe = np.array(
        [
            [0.0 if (v := r.z.get(f)) is None else v for f in feats]
            for r in dev[:2000]
        ]
    )
    if float(probe.std(axis=0).max()) <= 0.0:
        raise RuntimeError(
            f"H-{key} 特征块结构性≡（z 全零方差）——装配缺陷，读数前 fail-loud"
        )
    means: dict[float, float] = {}
    if frozen is not None:
        _, best_tau = frozen
        if feats_override is not None:
            # 窗口臂（B2 7/14）：特征键位不同——标准化器按臂块键位在开发窗
            # 机械重配（τ 仍沿用主口径不按臂选；E-40 §7「统计量」语义=同块
            # 不另选，异块键位机械必需——备案）
            std = Standardizer.fit(dev, feats)
            say(
                f"  [{key}]（窗口臂）n={len(face)}（dev {len(dev)}）"
                f" τ 沿用主口径 {best_tau}；标准化器按臂块键位开发窗重配"
            )
        else:
            std, _ = frozen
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
        reading = paired_reading(base_ll, model_ll, mde_z_cell=mde_z_cell)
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


def bh_family(
    keys: tuple[str, ...],
    results: dict[str, Any],
    say: Any,
    label: str,
) -> dict[str, Any]:
    """BH 族内双报（库内助手；供给门槛=假设级 n≥200 与 p 无关）。"""
    candidates = [
        Candidate(
            key=f"H-{k}",
            p=results["hypotheses"][k]["arms"]["main"]["primary"]["p_t"],
            supply=float(results["hypotheses"][k]["arms"]["main"]["primary"]["n"]),
        )
        for k in keys
    ]
    bh = bh_with_supply_filter(
        candidates,
        supply_ok=lambda c: c.supply >= SUPPLY_N_FLOOR,
        alpha=ALPHA_ONE_SIDED,
    )
    say(
        f"== BH（{label}；单侧 α={ALPHA_ONE_SIDED}；供给门槛 n≥{SUPPLY_N_FLOOR} 与 p 无关）=="
    )
    for k in keys:
        say(
            f"  H-{k}: p={results['hypotheses'][k]['arms']['main']['primary']['p_t']:.4g}"
            f" → adj_filtered={bh.adj_p_filtered[f'H-{k}']:.4g}"
            f" adj_full={bh.adj_p_full[f'H-{k}']:.4g}"
            f"{'  ← BH 存活' if f'H-{k}' in bh.survivors else ''}"
        )
    say(
        f"== 判决面（过滤口径操作面）：存活 {sorted(bh.survivors) or '无'}；"
        f"全分母对照 {sorted(bh.survivors_full) or '无'} =="
    )
    return bh.as_report()


def _assemble_all(
    research_db: str,
    tm_db: str,
    corpus_root: Path,
    say: Any,
) -> tuple[dict[str, Any], dict[str, list[FaceRow]], dict[str, list[FaceRow]], dict[str, list[FaceRow]]]:
    """两臂判读面+B2 分钟面装配（供给/覆盖计数随行可打印）。"""
    with corpus_duckdb.reader() as duck_con:
        if duck_con is None:
            raise SystemExit("corpus duckdb 桥降级——回放无法装配")
        say("--- A 臂装配（anchor=open）---")
        faces_a, account_a, frozen_elo_a, _arms_a, anchor_acc_a = assemble_face(
            research_db, duck_con, anchor="open"
        )
        say(f"A 臂装配账：{json.dumps(account_a, ensure_ascii=False)}")
        say(f"A 臂开盘锚供给账：{json.dumps(anchor_acc_a, ensure_ascii=False)}")
        say(f"A 臂 H-W3 Elo 冻结统计量（开发窗）：{json.dumps(frozen_elo_a)}")

        say("--- B 臂装配（anchor=close）---")
        faces_c, account_c, frozen_elo_c, arms_c, _anchor_c = assemble_face(
            research_db, duck_con, anchor="close"
        )
        say(f"B 臂装配账：{json.dumps(account_c, ensure_ascii=False)}")
        say(f"B 臂 H-W3 Elo 冻结统计量（开发窗）：{json.dumps(frozen_elo_c)}")

        say("--- B 臂 H-B2 分钟疲劳面装配（XI×桥×appearances）---")
        b2_faces, b2_account = assemble_b2(
            tm_db,
            corpus_root,
            faces_c["W1"],
            arms_c["W2_cup_arm"],
        )
        say(f"H-B2 装配账：{json.dumps(b2_account, ensure_ascii=False)}")

    assembly = {
        "arm_a": {**account_a, "anchor": "open", **anchor_acc_a},
        "arm_b": {**account_c, "anchor": "close"},
        "hw3_elo_frozen": frozen_elo_a,
        "b2": b2_account,
    }
    return assembly, faces_a, faces_c, b2_faces


def _smoke_tripwires(
    faces_a: dict[str, list[FaceRow]],
    faces_c: dict[str, list[FaceRow]],
    b2_faces: dict[str, list[FaceRow]],
) -> None:
    """冒烟绊线（E-55 废读教训 #36+E-57 --smoke 先例）：

    ① 全部判读块（A×3+B×5+臂×3）零方差 fail-loud；② 共识恒等式 Σq≡1
    （两锚全行）；③ 读数行比例钉形（A/B 联赛行同面——开盘锚供给=收盘
    供给±哨兵价差）。零读数落盘零读数打印。
    """
    blocks: dict[str, tuple[str, tuple[str, ...], list[FaceRow]]] = {}
    for k, feats in FEATS_A.items():
        blocks[f"A_{k}"] = (k, feats, faces_a[k])
    b_main = {"B1": faces_c["W1"], "B2": b2_faces["B2"], "B3": faces_c["W1"],
              "B4": faces_c["W1"], "B5": faces_c["W3"]}
    for k, feats in FEATS_B.items():
        blocks[k] = (k, feats, b_main[k])
    b2_arm_faces = {"B2_min7": b2_faces["B2_min7"], "B2_min14": b2_faces["B2_min14"],
                    "B2_cup_arm": b2_faces["B2_cup_arm"]}
    for k, feats in FEATS_SENS.items():
        blocks[k] = (k, feats, b2_arm_faces[k])
    for name, (_k, feats, face) in blocks.items():
        dev = [r for r in face if r.season in DEV_SEASONS]
        if not dev:
            raise RuntimeError(f"{name} 开发窗空——装配面异常")
        probe = np.array(
            [[0.0 if (v := r.z.get(f)) is None else v for f in feats] for r in dev[:2000]]
        )
        if float(probe.std(axis=0).max()) <= 0.0:
            raise RuntimeError(f"{name} 特征块结构性≡（z 全零方差）——装配缺陷")
        print(f"  [smoke] {name}: dev_n={len(dev)} 块方差 max={float(probe.std(axis=0).max()):.6f} OK")
    for arm_name, faces in (("open", faces_a), ("close", faces_c)):
        worst = max(
            abs(sum(r.q) - 1.0) for r in faces["W1"] + faces["W3"]
        )
        if worst > 1e-9:
            raise RuntimeError(f"{arm_name} 锚 Σq≠1（max|Δ|={worst}）——去水恒等式破")
        print(f"  [smoke] {arm_name} 锚 Σq≡1（max|Δ|={worst:.2e}）OK")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-db", default="data/goalx-research.db")
    parser.add_argument("--tm-db", default="data/goalx-research-fm25-tm.db")
    parser.add_argument(
        "--corpus-root", default="", help="语料树根（缺省 Settings.corpus_root；只读）"
    )
    parser.add_argument("--out", default=str(REPORTS / "25-dissect.json"))
    parser.add_argument(
        "--raw-out", default=str(REPORTS / "25-raw-output-dissect.txt")
    )
    parser.add_argument(
        "--trajectory-dir",
        default=str(
            HERE.parents[4] / ".scratch" / "25-e58-dissect" / "trajectories"
        ),
        help="gz 原件目录（worktree .scratch——不入 git，重跑逐字节可再生）",
    )
    parser.add_argument(
        "--read", action="store_true",
        help="读数落盘（已存在即拒绝覆盖——一读不回头的机械保证）",
    )
    parser.add_argument(
        "--smoke", action="store_true",
        help="门前冒烟：装配+全块零方差绊线+恒等式；零读数落盘零读数打印",
    )
    args = parser.parse_args()

    out_path = Path(args.out)
    if args.read and out_path.exists():
        raise SystemExit(f"读数产物已存在，拒绝覆盖（一读不回头）：{out_path}")
    if args.smoke and args.read:
        raise SystemExit("--smoke 与 --read 互斥")

    corpus_root = Path(args.corpus_root) if args.corpus_root else get_settings().corpus_root
    lines: list[str] = []
    say = lines.append
    say(
        f"=== E-58 战意二次解剖·两臂历史回放 · {datetime.now().astimezone().isoformat(timespec='seconds')} ==="
    )
    say(
        "冻结协议=research/25-e55-second-dissection-prereg.md（2026-11-15 协调者冻结）；"
        "仪器=E-40 线性 log-odds×强收缩复用；A 臂锚=top-8 中位开盘去水（盘前首笔，PIT）；"
        "B 臂锚=源T top-8 中位收盘去水（E-55 同式）"
    )

    assembly, faces_a, faces_c, b2_faces = _assemble_all(
        args.research_db, args.tm_db, corpus_root, say
    )

    if args.smoke:
        print("\n".join(lines))
        print("== 冒烟：装配+绊线（零读数）==")
        _smoke_tripwires(faces_a, faces_c, b2_faces)
        print("== 冒烟全过（读数未产）==")
        return

    results: dict[str, Any] = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "assembly_arm_a": assembly["arm_a"],
        "assembly_arm_b": assembly["arm_b"],
        "hw3_elo_frozen": assembly["hw3_elo_frozen"],
        "b2_assembly": assembly["b2"],
    }

    trajectories_all: dict[str, dict[str, list[dict[str, object]]]] = {}

    # —— A 臂回放（m_full=3） ——
    say("=== A 臂（时点变体：同块 vs 开盘锚）===")
    results["arm_a"] = {"hypotheses": {}}
    for key in ("W1", "W2", "W3"):
        say(f"--- H-{key}（{LABELS[key]}）---")
        res = run_hypothesis(key, faces_a[key], say, mde_z_cell=MDE80_Z_CELL_A)
        trajectories_all[f"A_{key}"] = res.pop("_trajectories")
        res.pop("_frozen")
        results["arm_a"]["hypotheses"][key] = res
    results["arm_a"]["bh"] = bh_family(
        ("W1", "W2", "W3"), results["arm_a"], say, "A 臂族 m_full=3"
    )
    # 开盘锚 σ_d 单独补齐（prereg §3：只入功效不入判据）
    power_a = {
        f"H-{k}": {
            "sigma_d": v["arms"]["main"]["primary"].get("sigma_d"),
            "se_mean": v["arms"]["main"]["primary"].get("se"),
            "mde80": v["arms"]["main"]["primary"].get("mde80"),
            "n": v["arms"]["main"]["primary"]["n"],
        }
        for k, v in results["arm_a"]["hypotheses"].items()
    }
    results["arm_a"]["power_fill_sigma_d_open_anchor"] = power_a
    say("== A 臂开盘锚 σ_d 补齐（只入功效不入判据，prereg §3）==")
    for k, v in power_a.items():
        say(
            f"  {k}: σ_d={v['sigma_d']:.6f} nats n={v['n']}"
            f" MDE80=({MDE80_Z_CELL_A:.3f}+0.8416)·SE={v['mde80']:.6f} nats"
            if v["sigma_d"] is not None
            else f"  {k}: 不可算"
        )
    say(
        f"  E-55 收盘锚实测带（参照）：{E55_SIGMA_D_BAND[0]:.4f}–{E55_SIGMA_D_BAND[1]:.4f} nats"
    )

    # —— B 臂回放（m_full=5） ——
    say("=== B 臂（精细化拆解：新变量面 vs 收盘锚）===")
    results["arm_b"] = {"hypotheses": {}}
    b_faces = {
        "B1": faces_c["W1"],
        "B2": b2_faces["B2"],
        "B3": faces_c["W1"],
        "B4": faces_c["W1"],
        "B5": faces_c["W3"],
    }
    frozen_by_key_b: dict[str, tuple[Standardizer, float]] = {}
    for key in ("B1", "B2", "B3", "B4", "B5"):
        say(f"--- H-{key}（{LABELS[key]}）---")
        res = run_hypothesis(key, b_faces[key], say, mde_z_cell=MDE80_Z_CELL_B)
        trajectories_all[key] = res.pop("_trajectories")
        frozen_by_key_b[key] = res.pop("_frozen")
        results["arm_b"]["hypotheses"][key] = res
    results["arm_b"]["bh"] = bh_family(
        ("B1", "B2", "B3", "B4", "B5"), results["arm_b"], say, "B 臂族 m_full=5"
    )
    power_b = {
        f"H-{k}": {
            "sigma_d": v["arms"]["main"]["primary"].get("sigma_d"),
            "se_mean": v["arms"]["main"]["primary"].get("se"),
            "mde80": v["arms"]["main"]["primary"].get("mde80"),
            "n": v["arms"]["main"]["primary"]["n"],
        }
        for k, v in results["arm_b"]["hypotheses"].items()
    }
    results["arm_b"]["power_fill_sigma_d"] = power_b
    say("== B 臂 σ_d 随报（只入功效不入判据；E-55 实测带参照）==")
    for k, v in power_b.items():
        say(
            f"  {k}: σ_d={v['sigma_d']:.6f} nats n={v['n']}"
            f" MDE80=({MDE80_Z_CELL_B:.3f}+0.8416)·SE={v['mde80']:.6f} nats"
            if v["sigma_d"] is not None
            else f"  {k}: 不可算"
        )

    # —— 敏感性臂（只报不判） ——
    say("--- 敏感性臂（只报不判）---")
    sens: dict[str, Any] = {}
    # 1. B2 窗口臂（7/14 日；主口径冻结）
    for wkey in ("B2_min7", "B2_min14"):
        res = run_hypothesis(
            wkey, b2_faces[wkey], say,
            mde_z_cell=MDE80_Z_CELL_B,
            frozen=frozen_by_key_b["B2"],
            feats_override=FEATS_SENS[wkey],
        )
        sens[wkey] = {k: v for k, v in res.items() if k not in ("_trajectories", "_frozen")}
        trajectories_all[wkey] = res["_trajectories"]
    # 2. B2 杯行注记臂（21 日窗）
    res = run_hypothesis(
        "B2_cup_arm", b2_faces["B2_cup_arm"], say,
        mde_z_cell=MDE80_Z_CELL_B,
        frozen=frozen_by_key_b["B2"],
    )
    sens["B2_cup_arm"] = {k: v for k, v in res.items() if k not in ("_trajectories", "_frozen")}
    trajectories_all["B2_cup_arm"] = res["_trajectories"]
    results["sensitivity"] = sens

    # —— 落盘（--read 才写读数产物；轨迹 gz 直写最终位置+清单随读产出） ——
    if args.read:
        REPORTS.mkdir(parents=True, exist_ok=True)
        # 执行件指纹随 dissect.json 落盘（F2 根因修：读后编辑自此可鉴伪）
        results["executor_sha256"] = _executor_sha256()
        Path(args.out).write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tdir = Path(args.trajectory_dir)
        tdir.mkdir(parents=True, exist_ok=True)
        n_rows = 0
        manifest_files: dict[str, str] = {}
        for key, by_arm in trajectories_all.items():
            for arm, rows in by_arm.items():
                path = tdir / f"{key.lower()}_{arm}.csv.gz"
                with gzip.open(path, "wt", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                    writer.writeheader()
                    writer.writerows(rows)
                manifest_files[path.name] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                n_rows += len(rows)
        manifest = {
            "note": "逐场判读轨迹 gz 原件不入 git（重跑逐字节可再生+研究库已持久化）",
            "persisted_in_research_db": "e58_judge_rows",
            "generated_at": results["run_at"],
            "files": dict(sorted(manifest_files.items())),
        }
        manifest_path = REPORTS / "25-trajectories-manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        say(
            f"逐场轨迹落盘：{tdir}（{n_rows} 行 gz CSV——判读单元持久化，教训 #35）"
        )
        say(f"轨迹清单（sha256）：{manifest_path}")
        say(f"读数落账：{args.out}")
        Path(args.raw_out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
