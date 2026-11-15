#!/usr/bin/env python3
"""票 18 · 步骤 3：三窗一次性历史回放读数（H-M1/H-M4 主判 + H-M2/H-M3 结构）。

规格=冻结 prereg §2/§4（检验族：F1 m_full=9 BH 族内单侧改善主判+RW 敏感性
随报；F2/F3 零门结构读数）。仪器=E-40 逐字形式（τ 网格 CV+28 日 expanding
refit+配对 log-loss 差单侧 t 主判+DM(1)+RPS 共报；二值转置头注 §7）。

一读不回头：本脚本一次性产出全部读数+机器账（readings json + raw output +
逐场 d 向量 gz——#35 读数可复算面），中途任何装配错误=fail-loud 退出不落账。
dev 供给不足（<100 行）的格按 E-32 修订 C：p=1.0 入族留痕（不缺席分母）。
"""

from __future__ import annotations

import gzip
import json
import math
import os
import sys
import time
from typing import Any
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

import e53_lib as L  # noqa: E402
from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    bh_with_supply_filter,
)

OUT_DIR = Path(os.environ.get("FM18_OUT", HERE.parents[4] / ".scratch" / "fm18-out"))
REPORTS = HERE.parents[1] / "reports"
DEV_MIN_ROWS = 100  # dev 供给线（<此值=格断供形态，p=1.0 入族留痕）


def is_replay(season: str) -> bool:
    return season not in L.DEV_SEASONS


def _degenerate(note: str, n_rep: int) -> dict[str, Any]:
    return {
        "n": n_rep,
        "mean": None,
        "p_t": 1.0,
        "note": f"{note}——p=1.0 入族（E-32 修订 C：断供形态不缺席分母）",
    }


# --------------------------------------------------------------- 二值格管线（AH/OU）


def run_cell_binary(
    rows: list[dict], z_key: str, say, tau_override: float | None = None
) -> dict[str, Any]:
    """AH/OU 格：logit(p̂)=logit(q)+θ·z（MAP 强收缩）；z=z_steps 主臂/z_dpi B 臂。

    tau_override 非 None=B 敏感性臂沿用同格主臂冻结 τ（E-40 锚臂先例）。
    """
    rows = sorted(rows, key=lambda r: (r["kms"], r["sid"]))
    dev = [r for r in rows if not is_replay(r["season"])]
    rep = [r for r in rows if is_replay(r["season"])]
    if len(dev) < DEV_MIN_ROWS or not rep:
        say(f"  [binary z={z_key}] dev={len(dev)} rep={len(rep)}——断供形态")
        return {"reading": _degenerate(f"dev 供给 {len(dev)}<{DEV_MIN_ROWS}", len(rep)), "sids": [], "d": np.array([])}

    zv = np.array([float(r[z_key]) for r in dev])
    m, s = L.standardize(zv)

    def zmat(rs: list[dict]) -> np.ndarray:
        return np.array([[(float(r[z_key]) - m) / s] for r in rs])

    def q2(rs: list[dict]) -> np.ndarray:
        return np.array([[1.0 - r["q"], r["q"]] for r in rs])

    # τ CV（dev 月滚前瞻；E-40 逐字）
    start_ms = min(r["kms"] for r in dev)
    end_ms = max(r["kms"] for r in dev) + L.DAY_MS
    folds = L.monthly_folds(dev, start_ms, end_ms)
    tau_losses: dict[float, list[float]] = {t: [] for t in L.TAU_GRID}
    for tau in L.TAU_GRID:
        for fold in folds:
            tr, ev = fold["train"], fold["eval"]
            if not tr or not ev:
                continue
            theta, ok = L.fit_map_binary(
                q2(tr), zmat(tr), np.array([r["y"] for r in tr], dtype=int), tau
            )
            if not ok:
                msg = f"MAP 未收敛（τ={tau}）——fail-loud"
                raise RuntimeError(msg)
            p = L.probs_binary(q2(ev), zmat(ev), theta)
            yy = np.array([r["y"] for r in ev], dtype=int)
            tau_losses[tau].extend(
                (-np.log(np.clip(p[np.arange(len(yy)), yy], 1e-12, None))).tolist()
            )
    means = {t: float(np.mean(v)) for t, v in tau_losses.items() if v}
    if not means:
        say(f"  [binary z={z_key}] τ CV 无 eval 段——断供形态")
        return {"reading": _degenerate("τ CV 无 eval 段", len(rep)), "sids": [], "d": np.array([])}
    tau_star = (
        tau_override
        if tau_override is not None
        else min(means, key=lambda t: (means[t], t))  # 并列取更小 τ（E-40 头注 §3）
    )

    # 28 日 expanding refit → replay 行预测（训练=kickoff 严格早于网格点）
    q_rep, y_rep, z_rep = q2(rep), np.array([r["y"] for r in rep], dtype=int), zmat(rep)
    p_base = q_rep.copy()
    p_model = np.zeros_like(q_rep)
    pool_q, pool_z = q2(rows), zmat(rows)
    pool_y = np.array([r["y"] for r in rows], dtype=int)
    pool_kms = np.array([r["kms"] for r in rows])
    # replay 行下标 → pool 行下标（seg 双侧统一索引——rep/pool 错位=装配 bug 源，
    # 首跑自检段对账逐行 sid 一致性）
    pool_of_rep = np.array(
        [i for i, r in enumerate(rows) if is_replay(r["season"])], dtype=int
    )
    rep_kms = np.array([r["kms"] for r in rep])
    point = int(rep_kms.min())
    last = int(rep_kms.max())
    while point <= last:
        nxt = point + L.REFIT_STEP_DAYS * L.DAY_MS
        seg_rep = np.nonzero((rep_kms >= point) & (rep_kms < nxt))[0]
        if len(seg_rep):
            mask = pool_kms < point
            theta, ok = L.fit_map_binary(
                pool_q[mask], pool_z[mask], pool_y[mask], tau_star
            )
            if not ok:
                msg = "replay refit MAP 未收敛——fail-loud"
                raise RuntimeError(msg)
            seg_pool = pool_of_rep[seg_rep]
            pp = L.probs_binary(pool_q[seg_pool], pool_z[seg_pool], theta)
            p_model[seg_rep] = pp
        point = nxt
    if (p_model == 0).all(axis=1).any():
        msg = "replay 行未获预测（网格覆盖异常）——fail-loud"
        raise RuntimeError(msg)
    ll_base = L.logloss_vec_rows(p_base, y_rep)
    ll_model = L.logloss_vec_rows(p_model, y_rep)
    d = ll_base - ll_model
    reading = L.paired_reading(ll_base, ll_model)
    reading["rps"] = L.rps_reading(
        L.rps_vec_rows(p_base, y_rep), L.rps_vec_rows(p_model, y_rep)
    )
    reading["tau_star"] = tau_star
    reading["tau_cv"] = {str(t): round(v, 6) for t, v in means.items()}
    reading["std_frozen"] = {z_key: [m, s]}
    reading["d_golden_head"] = [round(float(x), 8) for x in d[:5]]
    say(
        f"  [binary z={z_key}] n={reading['n']} Δ={reading.get('mean'):+.6f} "
        f"p_t={reading['p_t']:.4g} τ*={tau_star}"
    )
    return {"reading": reading, "sids": [r["sid"] for r in rep], "d": d}


# --------------------------------------------------------------- 1x2 格管线


def run_cell_1x2(rows: list[dict], say) -> dict[str, Any]:
    """1x2 格（H-M4 同构臂）：p̂=softmax(log q+g(z))，z=(Δπ_h,Δπ_d) 标准化。"""
    rows = sorted(rows, key=lambda r: (r["kms"], r["sid"]))
    dev = [r for r in rows if not is_replay(r["season"])]
    rep = [r for r in rows if is_replay(r["season"])]
    if len(dev) < DEV_MIN_ROWS or not rep:
        say(f"  [1x2] dev={len(dev)} rep={len(rep)}——断供形态")
        return {"reading": _degenerate(f"dev 供给 {len(dev)}<{DEV_MIN_ROWS}", len(rep)), "sids": [], "d": np.array([])}

    zh = np.array([r["z"][0] for r in dev])
    zd = np.array([r["z"][1] for r in dev])
    mh, sh = L.standardize(zh)
    md, sd = L.standardize(zd)

    def zmat(rs: list[dict]) -> np.ndarray:
        return np.stack(
            [
                np.array([(r["z"][0] - mh) / sh for r in rs]),
                np.array([(r["z"][1] - md) / sd for r in rs]),
            ],
            axis=1,
        )

    def q3(rs: list[dict]) -> np.ndarray:
        return np.array([r["q"] for r in rs])

    start_ms = min(r["kms"] for r in dev)
    end_ms = max(r["kms"] for r in dev) + L.DAY_MS
    folds = L.monthly_folds(dev, start_ms, end_ms)
    tau_losses: dict[float, list[float]] = {t: [] for t in L.TAU_GRID}
    for tau in L.TAU_GRID:
        for fold in folds:
            tr, ev = fold["train"], fold["eval"]
            if not tr or not ev:
                continue
            theta, ok = L.fit_map_1x2(
                q3(tr), zmat(tr), np.array([r["y"] for r in tr], dtype=int), tau
            )
            if not ok:
                msg = f"MAP 未收敛（τ={tau}）——fail-loud"
                raise RuntimeError(msg)
            p = L.probs_1x2(q3(ev), zmat(ev), theta)
            yy = np.array([r["y"] for r in ev], dtype=int)
            tau_losses[tau].extend(
                (-np.log(np.clip(p[np.arange(len(yy)), yy], 1e-12, None))).tolist()
            )
    means = {t: float(np.mean(v)) for t, v in tau_losses.items() if v}
    if not means:
        return {"reading": _degenerate("τ CV 无 eval 段", len(rep)), "sids": [], "d": np.array([])}
    tau_star = min(means, key=lambda t: (means[t], t))

    q_rep, y_rep, z_rep = q3(rep), np.array([r["y"] for r in rep], dtype=int), zmat(rep)
    p_base = q_rep.copy()
    p_model = np.zeros_like(q_rep)
    pool_q, pool_z = q3(rows), zmat(rows)
    pool_y = np.array([r["y"] for r in rows], dtype=int)
    pool_kms = np.array([r["kms"] for r in rows])
    # replay 行下标 → pool 行下标（seg 双侧统一索引——rep/pool 错位=装配 bug 源）
    pool_of_rep = np.array(
        [i for i, r in enumerate(rows) if is_replay(r["season"])], dtype=int
    )
    rep_kms = np.array([r["kms"] for r in rep])
    point, last = int(rep_kms.min()), int(rep_kms.max())
    while point <= last:
        nxt = point + L.REFIT_STEP_DAYS * L.DAY_MS
        seg_rep = np.nonzero((rep_kms >= point) & (rep_kms < nxt))[0]
        if len(seg_rep):
            mask = pool_kms < point
            theta, ok = L.fit_map_1x2(
                pool_q[mask], pool_z[mask], pool_y[mask], tau_star
            )
            if not ok:
                msg = "replay refit MAP 未收敛——fail-loud"
                raise RuntimeError(msg)
            seg_pool = pool_of_rep[seg_rep]
            pp = L.probs_1x2(pool_q[seg_pool], pool_z[seg_pool], theta)
            p_model[seg_rep] = pp
        point = nxt
    if (p_model == 0).all(axis=1).any():
        msg = "replay 行未获预测（网格覆盖异常）——fail-loud"
        raise RuntimeError(msg)
    ll_base = L.logloss_vec_rows(p_base, y_rep)
    ll_model = L.logloss_vec_rows(p_model, y_rep)
    d = ll_base - ll_model
    reading = L.paired_reading(ll_base, ll_model)
    reading["rps"] = L.rps_reading(
        L.rps_vec_rows(p_base, y_rep), L.rps_vec_rows(p_model, y_rep)
    )
    reading["tau_star"] = tau_star
    reading["tau_cv"] = {str(t): round(v, 6) for t, v in means.items()}
    reading["std_frozen"] = {"dpi_h": [mh, sh], "dpi_d": [md, sd]}
    reading["d_golden_head"] = [round(float(x), 8) for x in d[:5]]
    say(
        f"  [1x2] n={reading['n']} Δ={reading.get('mean'):+.6f} "
        f"p_t={reading['p_t']:.4g} τ*={tau_star}"
    )
    return {"reading": reading, "sids": [r["sid"] for r in rep], "d": d}


# --------------------------------------------------------------- H-M2（零门结构）


def hm2_readings(ahou: list[dict], x2: list[dict]) -> dict[str, Any]:
    """H-M2 续漂符号：事件窗净方向×结局窗（窗末→收盘）方向，H0:P(同向)=0.5。"""
    out: dict[str, Any] = {}
    for market in ("ah", "ou"):
        for w, _, _ in L.WINDOWS:
            rows = [
                r
                for r in ahou
                if r["market"] == market
                and r["window"] == w
                and r["supported"]
                and abs(r["net_steps_raw"]) > 1e-9
                and r["cont_steps_raw"] is not None
            ]
            moved = [
                r
                for r in rows
                if abs(r["cont_steps_raw"]) > 1e-9 and r["cont_supported"]
            ]
            k = sum(
                1
                for r in moved
                if np.sign(r["cont_steps_raw"]) == np.sign(r["net_steps_raw"])
            )
            n = len(moved)
            lo, hi = L.wilson_ci(k, n) if n else (float("nan"), float("nan"))
            up = [r for r in moved if r["net_steps_raw"] > 0]
            dn = [r for r in moved if r["net_steps_raw"] < 0]
            out[f"{market}:{w}"] = {
                "n_move_window": len(rows),
                "n_flat_or_unsupported_cont": len(rows) - n,
                "n_sign_test": n,
                "same": k,
                "same_rate": round(k / n, 4) if n else None,
                "ci95_wilson": [round(lo, 4), round(hi, 4)] if n else None,
                "p_two_sided": L.binom_two_sided_p(k, n) if n else None,
                "by_direction": {
                    "up_event": {
                        "n": len(up),
                        "same_rate": round(
                            sum(1 for r in up if r["cont_steps_raw"] > 0) / len(up), 4
                        )
                        if up
                        else None,
                    },
                    "down_event": {
                        "n": len(dn),
                        "same_rate": round(
                            sum(1 for r in dn if r["cont_steps_raw"] < 0) / len(dn), 4
                        )
                        if dn
                        else None,
                    },
                },
                "floor": L.N_FLOOR_F2,
                "meets": len(rows) >= L.N_FLOOR_F2,
            }
    for w, _, _ in L.WINDOWS:
        rows = [
            r
            for r in x2
            if r["window"] == w
            and abs(r["dpi_home"]) > 1e-6
            and r["cont_dpi_home"] is not None
        ]
        moved = [r for r in rows if abs(r["cont_dpi_home"]) > 1e-6]
        k = sum(
            1 for r in moved if np.sign(r["cont_dpi_home"]) == np.sign(r["dpi_home"])
        )
        n = len(moved)
        lo, hi = L.wilson_ci(k, n) if n else (float("nan"), float("nan"))
        out[f"1x2:{w}"] = {
            "note": "1x2 面=Δπ_home 方向（B 定义主侧，实现约定头注 §7）；晚窗结局窗 (收盘,收盘]=空=结构性 n=0",
            "n_move_window": len(rows),
            "n_sign_test": n,
            "same": k,
            "same_rate": round(k / n, 4) if n else None,
            "ci95_wilson": [round(lo, 4), round(hi, 4)] if n else None,
            "p_two_sided": L.binom_two_sided_p(k, n) if n else None,
            "floor": L.N_FLOOR_F2,
            "meets": len(rows) >= L.N_FLOOR_F2,
        }
    return out


# --------------------------------------------------------------- H-M3（零门结构）


def _terciles(face: list[dict]) -> None:
    face.sort(key=lambda r: (r["n_supported_total"], r["sid"]))
    n = len(face)
    t1, t2 = n // 3, (2 * n) // 3
    for i, r in enumerate(face):
        r["tercile"] = 0 if i < t1 else (1 if i < t2 else 2)


def hm3_readings(ahou: list[dict]) -> dict[str, Any]:
    """H-M3 强度三分位×收盘校准带（E-06 型自校准残差；era 敏感性随行）。"""
    out: dict[str, Any] = {}
    for market in ("ah", "ou"):
        face = [
            r
            for r in ahou
            if r["market"] == market
            and r["window"] == "late"
            and r["q"] is not None
            and r["y"] is not None
        ]
        _terciles(face)
        cells: dict[str, Any] = {}
        for ter in range(3):
            for bi, (lo, hi) in enumerate(L.CAL_BANDS):
                sub = [
                    r
                    for r in face
                    if r["tercile"] == ter and lo <= r["q"] < hi
                ]
                key = f"T{ter + 1}:b{bi + 1}"
                if len(sub) >= 2:
                    imp = float(np.mean([r["q"] for r in sub]))
                    kk = sum(r["y"] for r in sub)
                    nn = len(sub)
                    real = kk / nn
                    se = math.sqrt(real * (1 - real) / nn)
                    cells[key] = {
                        "n": nn,
                        "implied": round(imp, 4),
                        "realized": round(real, 4),
                        "residual_pp": round((real - imp) * 100, 2),
                        "se_pp": round(se * 100, 2),
                        "z": round((real - imp) / se, 3) if se > 0 else None,
                        "meets": nn >= L.N_FLOOR_F3,
                    }
                else:
                    cells[key] = {"n": len(sub), "meets": False}
        trends = {}
        for bi, (lo, hi) in enumerate(L.CAL_BANDS):
            def cell_resid(ter: int) -> tuple[float, float]:
                sub = [r for r in face if r["tercile"] == ter and lo <= r["q"] < hi]
                if not sub:
                    return (float("nan"), 0.0)
                real = sum(r["y"] for r in sub) / len(sub)
                se = math.sqrt(max(real * (1 - real), 1e-12) / len(sub))
                return (real - float(np.mean([r["q"] for r in sub])), se)

            r1, s1 = cell_resid(0)
            r3, s3 = cell_resid(2)
            denom = math.sqrt(s1 * s1 + s3 * s3)
            trends[f"b{bi + 1}"] = {
                "resid_diff_pp": round((r3 - r1) * 100, 2) if denom else None,
                "z": round((r3 - r1) / denom, 3) if denom > 0 else None,
            }
        era: dict[str, Any] = {}
        for label, pred in (
            ("eraA_le_2020-21", lambda s: s <= L.ERA_SPLIT_SEASON),
            ("eraB_gt_2020-21", lambda s: s > L.ERA_SPLIT_SEASON),
        ):
            sub_face = [r for r in face if pred(r["season"])]
            m = {}
            for bi, (lo, hi) in enumerate(L.CAL_BANDS):
                ss = [r for r in sub_face if lo <= r["q"] < hi]
                m[f"b{bi + 1}"] = {
                    "n": len(ss),
                    "residual_pp": round(
                        (
                            sum(r["y"] for r in ss) / len(ss)
                            - float(np.mean([r["q"] for r in ss]))
                        )
                        * 100,
                        2,
                    )
                    if ss
                    else None,
                }
            era[label] = m
        ints = [r["n_supported_total"] for r in face]
        dens = [
            r["n_supported_total"] / r["span_days"]
            for r in face
            if r["span_days"] and r["span_days"] > 0
        ]
        out[market] = {
            "n_face": len(face),
            "intensity_descriptive": {
                "crossings_median": float(np.median(ints)),
                "crossings_p25_p75": [
                    float(np.percentile(ints, 25)),
                    float(np.percentile(ints, 75)),
                ],
                "density_median_per_day": round(float(np.median(dens)), 4)
                if dens
                else None,
                "reversals_median": float(np.median([r["reversals"] for r in face])),
            },
            "cells": cells,
            "trend_T3_minus_T1": trends,
            "era_sensitivity": era,
        }
    return out


# --------------------------------------------------------------- main


def main() -> int:
    lines: list[str] = []
    say = lines.append
    t0 = time.time()
    say(f"=== 票 18 步骤 3 · 一次性历史回放读数 · {time.strftime('%F %T')} ===")
    ahou = [
        json.loads(x)
        for x in (OUT_DIR / "ahou_faces.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    x2 = [
        json.loads(x)
        for x in (OUT_DIR / "x2_faces.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    say(f"面行：AH/OU {len(ahou)} / 1x2 {len(x2)}")

    # ---- F1 九格：AH/OU 主臂 A（z=净跨阶）+ 1x2 臂 B（z=Δπ，=H-M4 同构）
    readings: dict[str, Any] = {}
    dvecs: dict[str, tuple[list[str], np.ndarray]] = {}
    tau_by_cell: dict[str, float] = {}
    for market in ("ah", "ou"):
        for w, _, _ in L.WINDOWS:
            cell = f"{market}:{w}"
            say(f"--- F1 格 {cell}")
            rows = [
                r
                for r in ahou
                if r["market"] == market
                and r["window"] == w
                and r["q"] is not None
                and r["y"] is not None
            ]
            res = run_cell_binary(rows, "z_steps", say)
            readings[cell] = res["reading"]
            dvecs[cell] = (res["sids"], res["d"])
            if res["reading"].get("tau_star") is not None:
                tau_by_cell[cell] = res["reading"]["tau_star"]
    for w, _, _ in L.WINDOWS:
        cell = f"1x2:{w}"
        say(f"--- F1 格 {cell}（H-M4 欧赔漂移同构臂）")
        rows = [r for r in x2 if r["window"] == w]
        res = run_cell_1x2(rows, say)
        readings[cell] = res["reading"]
        dvecs[cell] = (res["sids"], res["d"])

    # ---- B 敏感性臂（AH/OU 同市场 Δπ z；τ 沿用同格主臂冻结值）
    b_arm: dict[str, Any] = {}
    for market in ("ah", "ou"):
        for w, _, _ in L.WINDOWS:
            cell = f"{market}:{w}"
            rows = [
                r
                for r in ahou
                if r["market"] == market
                and r["window"] == w
                and r["q"] is not None
                and r["y"] is not None
                and r["z_dpi"] is not None
            ]
            res = run_cell_binary(
                rows, "z_dpi", say, tau_override=tau_by_cell.get(cell)
            )
            b_arm[cell] = res["reading"]

    # ---- BH m_full=9 双分母（供给=判读 n；门槛 n≥200 预注册机械过滤）
    cands = [
        Candidate(key=cell, p=float(r["p_t"]), supply=float(r["n"]))
        for cell, r in readings.items()
    ]
    dual = bh_with_supply_filter(
        cands, supply_ok=lambda c: c.supply >= L.N_FLOOR_F1, alpha=L.ALPHA
    )

    # ---- RW 敏感性（随报不换主判）
    cell_stats = {
        c: {"t": readings[c]["t"]} for c in readings if "t" in readings[c]
    }
    rw = (
        L.rw_stepdown_signflip(cell_stats, dvecs)
        if cell_stats
        else {"note": "无 t 统计量格"}
    )

    # ---- σ_d 功效补齐（§8-3：只入功效不入判据；replay d 向量事后测量）
    power: dict[str, Any] = {}
    for cell, r in readings.items():
        if "sd_d" in r and r.get("n"):
            sigma_d = float(r["sd_d"])
            n = int(r["n"])
            mde_bonf = (L.Z_BONF_M9 + L.Z80) * sigma_d / math.sqrt(n)
            power[cell] = {
                "sigma_d_nats": round(sigma_d, 6),
                "mde80_e40_form_nats": round(L.MDE80_K * float(r["se"]), 6),
                "mde80_bonf_m9_nats": round(mde_bonf, 6),
                "e05_ref": L.E05_REF,
                "power_verdict": "MDE₈₀ ≪ E-05 参照 0.0087——阴性是判据判的非 n 判的"
                if mde_bonf < L.E05_REF
                else "MDE₈₀ ≥ E-05 参照——功效受限如实报",
            }

    say("--- H-M2 续漂结构（零门）")
    hm2 = hm2_readings(ahou, x2)
    say("--- H-M3 强度×校准（零门）")
    hm3 = hm3_readings(ahou)

    ledger: dict[str, Any] = {
        "built_at": time.strftime("%F %T"),
        "family_f1": {
            "m_full": L.M_FULL,
            "readings": readings,
            "bh_dual": dual.as_report(),
            "rw_sensitivity": rw,
        },
        "b_arm_sensitivity": b_arm,
        "sigma_d_power": power,
        "hm2": hm2,
        "hm3": hm3,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "18-e53-machine-ledger.json").write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with gzip.open(REPORTS / "18-e53-d-vectors.jsonl.gz", "wt", encoding="utf-8") as fh:
        for cell, (sids, d) in dvecs.items():
            if not len(d):
                continue
            for s, dd in zip(sids, d, strict=True):
                fh.write(
                    json.dumps(
                        {"cell": cell, "sid": s, "d": round(float(dd), 8)},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    say(f"=== 步骤 3 完成（{time.time()-t0:.0f}s）===")
    (REPORTS / "18-e53-raw-output.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
