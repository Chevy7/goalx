#!/usr/bin/env python3
"""票 30 · 步骤 ③：五假设单次回放（prereg §2 冻结族；一读不回头）。

输入=01 覆盖账冻结的装配面（``.scratch/fm30-out/*.jsonl``——面重建一次、
判读一次；重跑本脚本不重装配）。m_full=5 BH 双报走库内
``evaluation.multiple_testing.bh_with_supply_filter``（供给指标=假设级 n、
地板 200=§4 预注册，与 p 无关）；判决词两向照 prereg §3 预冻结。

- H-X1 分歧→赛果：主判=符号得分 sign(d)·(y−π_1x2) 联赛分层 z（单侧）；
  字面符号检验+Bernoulli 方差得分 z 共报；逐书口径同三统计量共报。
- H-X2 分歧→收敛：主判=缺口闭合 sign(d_t24h)·(d_t24h−d_close) 分层 z
  （单侧；E-06——收盘只做目标）；字面符号检验+「哪边动」双市场分解共报。
- H-X3 书内转换风格：主判=跨书时间对半分同号二项；逐书 z/|e_b| 共报。
- H-X4 JC 恒等面：主判=δ=d_JC−d_sharp 联赛分层双侧 z；逐腿/联赛格分布+
  mismatch 剔除敏感性臂共报（与 E-62 地图互补——格分布描述随报）。
- H-X5 条件增量：E-40 仪器（softmax(log q+βz)、τ CV 冻结、28 日 expanding
  refit）；主判=池化 ΔLL 单侧 t；DM/RPS/|Δp̂| 共报；m=1。

σ_d/MDE₈₀ 只入功效不入判据（§4）。输出 ``reports/30-e63-parity.json``。
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e63_lib as L  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    bh_with_supply_filter,
)

REPO = HERE.parents[4]
OUT_DIR = Path(os.environ.get("FM30_OUT", REPO / ".scratch" / "fm30-out"))
REPORTS = REPO / "docs" / "plans" / "feature-mining-20261115" / "reports"


def sgn(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def hx1(leg_rows: list[dict[str, Any]], book_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """H-X1 分歧→赛果（市场级主判+逐书共报）。"""
    d = np.array([r["pi_ah_close"] - r["pi_x2_close"] for r in leg_rows])
    pi = np.array([r["pi_x2_close"] for r in leg_rows])
    y = np.array([r["y"] for r in leg_rows], dtype=float)
    r_resid = y - pi
    v = np.array([float(sgn(x)) for x in d]) * r_resid
    lg = np.array([r["league"] for r in leg_rows])
    primary = L.stratified_z(v, lg)
    if "z" in primary:
        primary["p"] = float(stats.norm.sf(primary["z"]))  # H1: v>0
    # 字面符号检验（同号率>0.5）
    same = int(sum(1 for dv, rv in zip(d, r_resid) if sgn(dv) == sgn(rv)))
    sign_test = {"k": same, "n": int(len(d)), "p": L.binom_sign_test(same, len(d))}
    # Bernoulli 方差得分 z（H0 下精确方差）
    t_score = float(v.sum())
    var_b = float((pi * (1.0 - pi)).sum())
    score_z = {
        "sum": t_score,
        "var_bernoulli": var_b,
        "z": t_score / math.sqrt(var_b) if var_b > 0 else 0.0,
    }
    score_z["p"] = float(stats.norm.sf(score_z["z"]))
    # 分歧方向分组的基线残差（「一侧市场是对的」描述）
    hi = r_resid[d > 0]
    lo = r_resid[d < 0]
    # 逐书共报（同面同腿；同场跨书相关→共报注记）
    bd = np.array([r["d_b"] for r in book_rows])
    bpi = np.array([r["pi_b"] - r["d_b"] for r in book_rows])  # π_1x2=π_b−d_b 反解
    by = np.array([r["y"] for r in book_rows], dtype=float)
    bres = by - bpi
    bv = np.array([float(sgn(x)) for x in bd]) * bres
    blg = np.array([r["league"] for r in book_rows])
    book_reading = L.stratified_z(bv, blg)
    if "z" in book_reading:
        book_reading["p"] = float(stats.norm.sf(book_reading["z"]))
    return {
        "n": int(len(d)),
        "primary": primary,
        "sign_test_literal": sign_test,
        "score_z_bernoulli": score_z,
        "resid_by_divergence_sign": {
            "mean_r_d_pos": float(hi.mean()) if len(hi) else None,
            "n_d_pos": int(len(hi)),
            "mean_r_d_neg": float(lo.mean()) if len(lo) else None,
            "n_d_neg": int(len(lo)),
        },
        "wedge_decomposition_f2": {
            "mean_resid_overall_pp": float(r_resid.mean() * 100.0),
            "centered_score_pp": float(
                (np.array([float(sgn(x)) for x in d]) * (r_resid - r_resid.mean())).mean()
                * 100.0
            ),
            "note": (
                "符号得分=楔水平+方向性两成分（F2）：楔=两向/三向 devig 结构差"
                "（E[r̄]≠0，随 sign(d) 偏正分布入得分）；中心化得分=扣楔后的"
                "纯方向性（信息成分）——经济门判读以两成分并读，禁把楔读作信息"
            ),
        },
        "d_distribution": {
            "mean": float(d.mean()),
            "sd": float(d.std(ddof=1)),
            "frac_pos": float((d > 0).mean()),
        },
        "per_book_coreport": {
            "n": int(len(bd)),
            "stratified": book_reading,
            "note": "逐书行同场跨书相关——共报不判",
        },
        "economic_pp": float(v.mean() * 100.0),
        "economic_note": "符号得分均值 pp；参照 >0.5pp——楔/信息分拆见 wedge_decomposition_f2",
    }


def hx2(leg_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """H-X2 分歧→收敛（t24h 特征→close 目标；E-06）。"""
    rows = [r for r in leg_rows if r["pi_ah_t24"] is not None]
    d_t = np.array([r["pi_ah_t24"] - r["pi_x2_t24"] for r in rows])  # type: ignore[operator]
    d_c = np.array(
        [r["pi_ah_close_fp"] - r["pi_x2_close_fp"] for r in rows]  # type: ignore[operator]
    )
    d_ah = np.array([r["pi_ah_close_fp"] - r["pi_ah_t24"] for r in rows])  # type: ignore[operator]
    d_x2 = np.array([r["pi_x2_close_fp"] - r["pi_x2_t24"] for r in rows])  # type: ignore[operator]
    s = np.array([float(sgn(x)) for x in d_t])
    closure = s * (d_t - d_c)  # 正=缺口闭合
    lg = np.array([r["league"] for r in rows])
    primary = L.stratified_z(closure, lg)
    if "z" in primary:
        primary["p"] = float(stats.norm.sf(primary["z"]))
    closed = int(sum(1 for dt, dc in zip(d_t, d_c) if sgn(dc - dt) == -sgn(dt) and sgn(dt) != 0))
    sign_test = {"k": closed, "n": int(len(rows)), "p": L.binom_sign_test(closed, len(rows))}
    pos = s > 0
    return {
        "n": int(len(rows)),
        "primary": primary,
        "sign_test_literal": sign_test,
        "which_side_moves": {
            "d_t_pos": {
                "n": int(pos.sum()),
                "mean_move_ah": float(d_ah[pos].mean()),
                "mean_move_1x2": float(d_x2[pos].mean()),
            },
            "d_t_neg": {
                "n": int((~pos).sum()),
                "mean_move_ah": float(d_ah[~pos].mean()),
                "mean_move_1x2": float(d_x2[~pos].mean()),
            },
        },
        "economic_pp": float(closure.mean() * 100.0),
        "economic_note": "可捕获=缺口闭合均值（pp；哪边动=动侧交易的漂移）；参照 >0.5pp",
        "e06_note": "收盘价只做目标（特征=t24h 恒等缺口）",
        "mechanical_component_f7": {
            "wedge_mean_t24h": float(d_t.mean()),
            "wedge_mean_close": float(d_c.mean()),
            "wedge_contraction": float(d_t.mean() - d_c.mean()),
            "mechanical_share_of_closure": float(
                (d_t.mean() - d_c.mean()) / closure.mean()
            )
            if closure.mean() != 0
            else None,
            "note": (
                "闭合读数含机械成分（F7）：楔自身水平 t24h→close 收缩（devig "
                "结构差的系统性收敛）贡献大头（份额见上）——扣机械后的交易性"
                "收敛远小于总闭合；方向可预测≠可捕捉"
            ),
        },
        "mean_reversion_caveat": "缺口闭合含噪声耗散（向真缺口回归）成分——方向可预测≠可捕捉全额",
    }


def hx3(book_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """H-X3 书内转换风格稳定性（跨书对半分同号二项主判）。"""
    by_book: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in book_rows:
        by_book[r["book"]].append(r)
    per_book: dict[str, dict[str, Any]] = {}
    k = 0
    n_books = 0
    for book, rows in sorted(by_book.items()):
        e = np.array([r["pi_b"] - r["med_ah"] for r in rows])
        kms = np.array([r["kms"] for r in rows])
        order = np.argsort(kms, kind="stable")
        half = len(order) // 2
        m1 = float(e[order[:half]].mean())
        m2 = float(e[order[half:]].mean())
        mean = float(e.mean())
        sd = float(e.std(ddof=1))
        se = sd / math.sqrt(len(e))
        agree = sgn(m1) == sgn(m2) and sgn(m1) != 0
        if len(order) >= 2 and sgn(m1) != 0 and sgn(m2) != 0:
            n_books += 1
            k += 1 if agree else 0
        per_book[book] = {
            "n": int(len(e)),
            "mean_e": mean,
            "sd_e": sd,
            "plain_z": mean / se if se > 0 else 0.0,
            "half1_mean": m1,
            "half2_mean": m2,
            "halves_same_sign": bool(agree),
        }
    primary = {
        "k": k,
        "n_books": n_books,
        "p": L.binom_sign_test(k, n_books),
        "note": "跨书时间对半分同号二项（H1: 同号率>0.5=稳定风格）",
    }
    e_all = np.array([r["pi_b"] - r["med_ah"] for r in book_rows])
    return {
        "n_rows": int(len(book_rows)),
        "primary": primary,
        "per_book": per_book,
        "economic_pp": float(np.abs(e_all).mean() * 100.0),
        "economic_note": "可捕捉面=逐书 |e_b| 均值（书对自市场中位的转换偏离 pp）；参照 >0.5pp",
        "power": {
            "sigma_d": float(e_all.std(ddof=1)),
            "note": "σ_d 只入功效（§4）",
        },
    }


def hx4(jc_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """H-X4 JC 恒等面（δ=d_JC−d_sharp 分层双侧 z 主判；格分布描述随报）。"""
    rows = [r for r in jc_rows if r["d_sharp"] is not None]
    delta = np.array([r["d_jc"] - r["d_sharp"] for r in rows])  # type: ignore[operator]
    lg = np.array([r["league"] for r in rows])
    leg = np.array([f"L={r['goal_line']:+d} {r['leg']}" for r in rows])
    primary = L.stratified_z(delta, lg)
    if "z" in primary:
        primary["p_two_sided"] = float(2.0 * stats.norm.sf(abs(primary["z"])))
        primary["p"] = min(1.0, primary["p_two_sided"])
    by_leg = {}
    for tag in np.unique(leg):
        sel = leg == tag
        by_leg[str(tag)] = {
            "n": int(sel.sum()),
            "mean_delta": float(delta[sel].mean()),
            "mean_abs_delta": float(np.abs(delta[sel]).mean()),
        }
    cell_map: dict[str, dict[str, Any]] = {}
    for league in np.unique(lg):
        sel = lg == league
        cell_map[str(league)] = {
            "n": int(sel.sum()),
            "mean_delta": float(delta[sel].mean()),
            "mean_abs_delta": float(np.abs(delta[sel]).mean()),
        }
    # 敏感性臂：桥 score_check=mismatch 行剔除（票 06 已知 88 行量级的透镜面）
    keep = np.array([r["score_check"] != "mismatch" for r in rows])
    sens = L.stratified_z(delta[keep], lg[keep]) if keep.any() else {"n": 0, "p": 1.0}
    if "z" in sens:
        sens["p"] = min(1.0, float(2.0 * stats.norm.sf(abs(sens["z"]))))
    return {
        "n": int(len(rows)),
        "primary": primary,
        "by_leg": by_leg,
        "league_cell_map": dict(sorted(cell_map.items(), key=lambda kv: -kv[1]["n"])),
        "delta_distribution": {
            "mean": float(delta.mean()),
            "mean_abs": float(np.abs(delta).mean()),
            "sd": float(delta.std(ddof=1)),
        },
        "sensitivity_drop_mismatch": sens,
        "economic_pp": float(np.abs(delta).mean() * 100.0),
        "economic_note": "可捕捉面=|δ| 均值（JC 欧亚转换 vs 世界转换偏离 pp）；参照 >0.5pp",
        "structural_constant_ruling_f4": {
            "delta_mean_pp": float(delta.mean() * 100.0),
            "ruling": (
                "correctness F4：δ 均值=JC/世界 margin 制度差的结构常数"
                "（零信息分配模型全额复现 −0.32pp）——非跨市场信息，以结构"
                "常数备案、不入候选；验证票若开须带分配模型对照"
            ),
        },
        "map_note": "格分布=联赛格描述（与 E-62 地图互补，描述不判）",
    }


def hx5(leg_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """H-X5 条件增量（E-40 仪器：parity 分歧作特征 vs 收盘共识基线，m=1）。"""
    face = [r for r in leg_rows if r["leg"] == "home"]
    face = sorted(face, key=lambda r: (r["kms"], r["sid"]))
    dev = [r for r in face if r["season"] in L.DEV_SEASONS]
    dvals = np.array([r["pi_ah_close"] - r["pi_x2_close"] for r in dev])
    mean_d = float(dvals.mean())
    sd_d = float(dvals.std(ddof=1))
    if sd_d <= 0:
        raise SystemExit("H-X5 特征零方差——装配缺陷 fail-loud")

    def zvec(rows: list[dict[str, Any]]) -> np.ndarray:
        return np.array(
            [[(r["pi_ah_close"] - r["pi_x2_close"] - mean_d) / sd_d] for r in rows]
        )

    def qmat(rows: list[dict[str, Any]]) -> np.ndarray:
        return np.array([list(r["q3"]) for r in rows])

    def yvec(rows: list[dict[str, Any]]) -> np.ndarray:
        return np.array([r["outcome"] for r in rows], dtype=int)

    # τ CV（开发窗 28 日 expanding；并列取更小——E-40 备案同款）
    losses: dict[float, list[float]] = {t: [] for t in L.TAU_GRID}
    folds = L.monthly_folds(dev, dev[0]["kms"], dev[-1]["kms"])
    for tau in L.TAU_GRID:
        for fold in folds:
            train, evals = fold["train"], fold["eval"]
            if not train or not evals:
                continue
            theta, ok = L.fit_map_1x2(qmat(train), zvec(train), yvec(train), tau)
            if not ok:
                continue
            p = L.probs_1x2(qmat(evals), zvec(evals), theta)
            eps = 1e-12
            ll = -np.log(
                np.clip(p[np.arange(len(evals)), yvec(evals)], eps, None)
            )
            losses[tau].extend(float(v) for v in ll)
    means = {t: float(np.mean(v)) for t, v in losses.items() if v}
    if not means:
        raise SystemExit("H-X5 τ CV 无 eval 损失——面异常 fail-loud")
    tau_star = min(means, key=lambda t: (means[t], t))

    # 全窗 28 日 expanding refit（暖机段只训不读）
    probs: dict[str, np.ndarray] = {}
    grid_folds = L.monthly_folds(face, face[0]["kms"], face[-1]["kms"])
    for fold in grid_folds:
        train, evals = fold["train"], fold["eval"]
        if not train or not evals:
            continue
        theta, _ok = L.fit_map_1x2(qmat(train), zvec(train), yvec(train), tau_star)
        p = L.probs_1x2(qmat(evals), zvec(evals), theta)
        for r, prob in zip(evals, p, strict=True):
            probs[r["sid"]] = prob
    read_rows = [r for r in face if r["sid"] in probs]
    warmup = len(face) - len(read_rows)
    q_arr = qmat(read_rows)
    y_arr = yvec(read_rows)
    p_arr = np.array([probs[r["sid"]] for r in read_rows])
    eps = 1e-12
    base_ll = -np.log(np.clip(q_arr[np.arange(len(y_arr)), y_arr], eps, None))
    model_ll = -np.log(np.clip(p_arr[np.arange(len(y_arr)), y_arr], eps, None))
    primary = L.paired_reading(base_ll, model_ll)
    primary["p"] = primary["p_t"]  # 家族入口归一（ΔLL 单侧 t 主判）
    # RPS 共报
    def rps_vec(pm: np.ndarray) -> np.ndarray:
        ch = pm[:, 0]
        cd = pm[:, 0] + pm[:, 1]
        oh = (y_arr == 0).astype(float)
        od = (y_arr <= 1).astype(float)
        return 0.5 * ((ch - oh) ** 2 + (cd - od) ** 2)

    rps_d = float((rps_vec(q_arr) - rps_vec(p_arr)).mean())
    delta_p = float(np.abs(p_arr - q_arr).mean())
    return {
        "n_face": len(face),
        "n_read": len(read_rows),
        "warmup_excluded": warmup,
        "std_frozen": {"mean": mean_d, "sd": sd_d, "n_dev": len(dev)},
        "tau_cv": {str(t): v for t, v in means.items()},
        "tau_star": tau_star,
        "primary": primary,
        "rps_diff_mean": rps_d,
        "mean_abs_dp_pp": delta_p * 100.0,
        "economic_pp": delta_p * 100.0,
        "economic_note": "ΔLL nats 主读；经济面=平均 |Δp̂| pp（参照 >0.5pp）",
    }


def main() -> int:
    leg_rows = [json.loads(x) for x in (OUT_DIR / "leg_rows.jsonl").read_text(encoding="utf-8").splitlines()]
    book_rows = [json.loads(x) for x in (OUT_DIR / "book_rows.jsonl").read_text(encoding="utf-8").splitlines()]
    jc_rows = [json.loads(x) for x in (OUT_DIR / "jc_rows.jsonl").read_text(encoding="utf-8").splitlines()]

    x1 = hx1(leg_rows, book_rows)
    x2 = hx2(leg_rows)
    x3 = hx3(book_rows)
    x4 = hx4(jc_rows)
    x5 = hx5(leg_rows)
    hypos = {"H-X1": x1, "H-X2": x2, "H-X3": x3, "H-X4": x4, "H-X5": x5}

    # —— BH 双报（m_full=5；供给门=假设级 n≥200 预注册，与 p 无关） ——
    supply_n = {
        "H-X1": x1["n"],
        "H-X2": x2["n"],
        "H-X3": x3["n_rows"],
        "H-X4": x4["n"],
        "H-X5": x5["n_read"],
    }
    cands = [
        Candidate(key=k, p=float(hypos[k]["primary"]["p"]), supply=float(supply_n[k]))
        for k in ("H-X1", "H-X2", "H-X3", "H-X4", "H-X5")
    ]
    bh = bh_with_supply_filter(cands, supply_ok=lambda c: c.supply >= L.SUPPLY_FLOOR, alpha=L.ALPHA)

    # —— 判决词两向（prereg §3 预冻结） ——
    econ_gate_pp = 0.5
    verdict_rows = {}
    for k in ("H-X1", "H-X2", "H-X3", "H-X4", "H-X5"):
        adj = bh.adj_p_filtered.get(k, 1.0)
        adj_full = bh.adj_p_full.get(k, 1.0)
        econ = float(hypos[k]["economic_pp"])
        mechanical = bool(adj <= L.ALPHA and econ > econ_gate_pp)
        note = None
        if k == "H-X4" and mechanical:
            # correctness F4 裁：机械双门虽过，δ=margin 制度差结构常数
            # （零信息分配模型全额复现）——非信息，不入候选（备案改判）
            mechanical = False
            note = "F4 结构常数改判：分配模型全额复现，不入候选（correctness 裁）"
        verdict_rows[k] = {
            "adj_p_filtered": adj,
            "adj_p_full": adj_full,
            "raw_p": float(hypos[k]["primary"]["p"]),
            "n": supply_n[k],
            "economic_pp": econ,
            "economic_gate_pp": econ_gate_pp,
            "passes": mechanical,
            "note": note,
        }
    any_pass = any(v["passes"] for v in verdict_rows.values())
    verdict = {
        "direction": "candidate" if any_pass else "archive",
        "wording": (
            "跨市场平价候选——转验证票"
            if any_pass
            else "半整数恒等面无分歧信号——归档留门（重开=新市场面/玩法扩容）"
        ),
        "per_hypothesis": verdict_rows,
    }

    out = {
        "ticket": "feature-mining/30-e63-parity",
        "prereg": "research/30-e63-cross-parity-prereg.md（prereg-28 冻结）",
        "m_full": L.M_FULL,
        "supply_floor": L.SUPPLY_FLOOR,
        "hypotheses": hypos,
        "bh": bh.as_report(),
        "verdict": verdict,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "30-e63-parity.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("== E-63 五假设回放 ==")
    for k in ("H-X1", "H-X2", "H-X3", "H-X4", "H-X5"):
        h = hypos[k]
        pr = h["primary"]
        print(
            f"{k}: n={supply_n[k]} p={pr['p']:.4f} "
            f"adj={verdict_rows[k]['adj_p_filtered']:.4f} econ={h['economic_pp']:.3f}pp "
            f"{'PASS' if verdict_rows[k]['passes'] else '—'}"
        )
        if "z" in pr:
            print(f"    z={pr['z']:.3f} mean={pr['mean']:.5f} se={pr['se']:.5f}")
        elif "k" in pr:
            print(f"    k/n={pr['k']}/{pr.get('n_books', pr.get('n'))}")
    print(f"判决：{verdict['wording']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
