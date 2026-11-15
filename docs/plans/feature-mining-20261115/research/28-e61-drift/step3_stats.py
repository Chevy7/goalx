#!/usr/bin/env python3
"""票 28 · 步骤 3：m_full=9 双报读数（一读不回头——本步为唯一读数产出）。

判读族（e61_lib 头注 §11–§12，全部双侧、BH=生产助手 step-up 单调化）：

- 方向族 AUC m=9：Mann-Whitney 双侧（y=1 ⇔ 漂移方向正）；
- 符号族（带号特征 ①③×3=6 格；②无号机械不可定义）：BH 双分母——
  m=9（p=1.0 占位补齐，prereg 字面）+ m=6（敏感性）并报；
- 幅度族 m=9：|漂移| ~ z(特征) OLS 斜率（HC1 稳健 t）+五分位带均值（描述）；
- 经济门（带号格）：可捕获漂移=正确报向行 sign(f)×(6h→收盘逐腿中位漂移
  on 规范腿) 均值 >0.5pp；开→收字面变体随报。规范腿=1x2 取特征自身腿，
  AH/OU 取主队覆盖/大球腿（腿 0）。

产物：``reports/28-e61-stats.json``（机器账，tracked）+ stdout 九格摘要。
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import e61_lib as L  # noqa: E402

REPORTS = HERE.parents[1] / "reports"
FEATURE_LABELS = {
    "f1": "①早段移动",
    "f2": "②开盘分歧",
    "f3": "③模型-开盘分歧",
}


def fvalue(row: dict, fname: str) -> float | None:
    """特征标量（f2 无号；f1/f3 带 {leg, v}）。"""
    v = row[fname]
    if v is None:
        return None
    return float(v) if fname == "f2" else float(v["v"])


def canonical_leg(row: dict, fname: str) -> int:
    """经济量规范腿：1x2=特征自身腿；AH/OU=主队覆盖/大球腿（头注 §12）。"""
    return int(row[fname]["leg"]) if row["market"] == "1x2" else 0


def auc_reading(f: np.ndarray, y: np.ndarray) -> dict:
    """方向族主统计量：AUC + Mann-Whitney 双侧 p。"""
    x1, x0 = f[y == 1], f[y == -1]
    if len(x1) == 0 or len(x0) == 0:
        return {"n": len(y), "auc": None, "p": 1.0, "note": "单侧类空——p=1.0 占位"}
    res = stats.mannwhitneyu(x1, x0, alternative="two-sided")
    auc = float(res.statistic) / (len(x1) * len(x0))
    return {"n": int(len(y)), "n_pos": int(len(x1)), "n_neg": int(len(x0)),
            "auc": round(auc, 6), "p": float(res.pvalue)}


def sign_reading(f: np.ndarray, sgn: np.ndarray) -> dict:
    """符号族：特征符号 vs 目标符号的一致率+双侧精确二项 p。"""
    mask = f != 0.0
    f, sgn = f[mask], sgn[mask]
    n = int(len(f))
    if n == 0:
        return {"n": 0, "k": None, "rate": None, "p": 1.0, "note": "n=0——p=1.0"}
    k = int(np.sum(np.sign(f) == sgn))
    res = stats.binomtest(k, n, 0.5, alternative="two-sided")
    return {"n": n, "k": k, "rate": round(k / n, 6), "p": float(res.pvalue)}


def slope_reading(f: np.ndarray, mag: np.ndarray) -> dict:
    """幅度族：|漂移| ~ z(特征) OLS（截距+HC1 稳健）+五分位带均值。"""
    n = int(len(f))
    if n < 3 or float(f.std()) <= 0.0:
        return {"n": n, "slope": None, "p": 1.0, "note": "n<3 或零方差——p=1.0"}
    z = (f - f.mean()) / f.std()
    x = np.column_stack([np.ones(n), z])
    beta, *_ = np.linalg.lstsq(x, mag, rcond=None)
    resid = mag - x @ beta
    meat = x.T @ ((resid**2)[:, None] * x)
    bread = np.linalg.inv(x.T @ x)
    hc1 = bread @ meat @ bread * n / (n - 2)
    se = float(np.sqrt(hc1[1, 1]))
    t = float(beta[1]) / se if se > 0 else 0.0
    p = float(2.0 * stats.t.sf(abs(t), n - 2))
    # 五分位带（描述面）
    qs = np.quantile(f, [0.2, 0.4, 0.6, 0.8])
    edges = [-np.inf, *qs, np.inf]
    bands = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        sel = (f > lo) & (f <= hi)
        bands.append(round(float(mag[sel].mean()), 4) if sel.any() else None)
    return {"n": n, "slope_pp_per_sd": round(float(beta[1]), 6), "se": round(se, 6),
            "t": round(t, 4), "p": p, "band_means": bands}


def econ_reading(cell_rows: list[dict], fname: str) -> dict:
    """经济门（带号格）：正确报向行的可捕获漂移（6h→收盘规范腿）。"""
    called = [
        r for r in cell_rows
        if np.sign(fvalue(r, fname)) != 0
        and r["tgt"] is not None
        and np.sign(fvalue(r, fname)) == r["tgt"]["sgn"]
    ]
    cap6, cap_oc, used = [], [], 0
    for r in called:
        cap_oc.append(r["tgt"]["mag"])
        if r["d6_vec"] is not None:
            leg = canonical_leg(r, fname)
            cap6.append(np.sign(fvalue(r, fname)) * r["d6_vec"][leg])
            used += 1
    return {
        "n_called": len(called),
        "n_called_with_d6": used,
        "capture_6h_pp": round(float(np.mean(cap6)), 4) if cap6 else None,
        "capture_open_close_pp": round(float(np.mean(cap_oc)), 4) if cap_oc else None,
        "gate_pp": L.ECON_GATE_PP,
        "gate_pass": bool(cap6) and float(np.mean(cap6)) > L.ECON_GATE_PP,
    }


def main() -> int:
    rows: list[dict] = []
    with gzip.open(L.FACES_GZ, "rt") as fh:
        for line in fh:
            rows.append(json.loads(line))
    print(f"面行 {len(rows)}——读数（一读不回头）…\n")

    cells: dict[str, dict] = {}
    for market in L.MARKETS:
        mr = [r for r in rows if r["market"] == market]
        for fname in ("f1", "f2", "f3"):
            key = f"{fname}:{market}"
            both = [r for r in mr if fvalue(r, fname) is not None and r["tgt"]]
            if not both:
                cells[key] = {"n_direction": 0, "note": "空格——p=1.0 占位"}
                continue
            f = np.array([fvalue(r, fname) for r in both])  # type: ignore[arg-type]
            y = np.array([r["tgt"]["sgn"] for r in both])
            mag = np.array([r["tgt"]["mag"] for r in both])
            cell = {
                "n_direction": len(both),
                "auc": auc_reading(f, y),
                "sign": (
                    sign_reading(f, y) if fname != "f2" else {"note": "②无号——符号族机械不可定义"}
                ),
                "slope": slope_reading(f, mag),
            }
            if fname != "f2":
                cell["econ"] = econ_reading(both, fname)
            cells[key] = cell

    # ---- BH 三族（生产助手 step-up 单调化）--------------------------------
    auc_pairs = [
        (k, cells[k]["auc"]["p"]) for k in cells if "auc" in cells[k]
    ]
    adj_auc = L.bh_adjust(auc_pairs)
    sign_real = [
        (k, cells[k]["sign"]["p"]) for k in cells
        if isinstance(cells[k].get("sign"), dict) and "p" in cells[k]["sign"]
    ]
    adj_sign6 = L.bh_adjust(sign_real)
    sign_pairs9 = list(sign_real) + [
        (f"f2:{m}", 1.0) for m in L.MARKETS
    ]
    adj_sign9 = L.bh_adjust(sign_pairs9)
    slope_pairs = [(k, cells[k]["slope"]["p"]) for k in cells if "slope" in cells[k]]
    adj_slope = L.bh_adjust(slope_pairs)

    for k in cells:
        c = cells[k]
        if "auc" in c:
            c["auc"]["adj_p"] = round(adj_auc[k], 6)
        if isinstance(c.get("sign"), dict) and "p" in c["sign"]:
            c["sign"]["adj_p_m9"] = round(adj_sign9[k], 6)
            c["sign"]["adj_p_m6"] = round(adj_sign6[k], 6)
        if "slope" in c:
            c["slope"]["adj_p"] = round(adj_slope[k], 6)

    survivors_stat = sorted(
        k for k in cells
        if (
            cells[k].get("auc", {}).get("adj_p", 1.0) <= L.ALPHA
            or cells[k].get("sign", {}).get("adj_p_m9", 1.0) <= L.ALPHA
            or cells[k].get("slope", {}).get("adj_p", 1.0) <= L.ALPHA
        )
    )
    survivors_full = sorted(
        k for k in survivors_stat
        if cells[k].get("econ", {}).get("gate_pass", False)
    )

    ledger = {
        "ticket": "28 / E-61",
        "m_full": L.M_FULL,
        "alpha": L.ALPHA,
        "families": {
            "auc": "Mann-Whitney 双侧 m=9",
            "sign": "精确二项双侧；实格 6（①③×3）+②占位 p=1.0 补 m=9（m=6 敏感性并报）",
            "slope": "HC1 OLS 双侧 m=9",
        },
        "cells": cells,
        "survivors_stat": survivors_stat,
        "survivors_full_gate": survivors_full,
    }
    (REPORTS / "28-e61-stats.json").write_text(
        json.dumps(ledger, ensure_ascii=False, indent=1)
    )

    # ---- stdout 九格摘要 ---------------------------------------------------
    print("== 方向 AUC / 符号 / 幅度斜率 九格（raw p / BH adj）==")
    for market in L.MARKETS:
        for fname in ("f1", "f2", "f3"):
            k = f"{fname}:{market}"
            c = cells[k]
            a = c.get("auc", {})
            s = c.get("sign", {})
            sl = c.get("slope", {})
            ec = c.get("econ", {})
            print(
                f"{k:10s} n={c.get('n_direction', 0):6d} "
                f"AUC={a.get('auc')!s:>8} p={a.get('p')!s:>9} adj={a.get('adj_p')!s:>8} | "
                f"符号率={s.get('rate')!s:>8} adj9={s.get('adj_p_m9')!s:>8} | "
                f"斜率={sl.get('slope_pp_per_sd')!s:>9} adj={sl.get('adj_p')!s:>8} | "
                f"cap6h={ec.get('capture_6h_pp')!s:>7}"
            )
    print(f"\n统计存活（任一族 adj≤0.05）: {survivors_stat or '无'}")
    print(f"全门存活（统计∧经济>0.5pp）: {survivors_full or '无'}")
    print("机器账 → reports/28-e61-stats.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
