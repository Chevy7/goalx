#!/usr/bin/env python3
"""E-45 随车单测（E-04 同源恒等式，prereg §3.4）：先行，违例即停不跑 U1。

构造同源定价合成面（单一公允分布 × 各玩法 haircut，票 16 实测 OR 换算），
U1 计算器（e45_step2_u1 的 stakes/EV/结算/税同一件函数）在合成面上必须
满足 EV≤−haircut 零违例：
- 单玩法单注：EV = −h_play 精确（|差|<1e-9）；
- 两腿等支付篮（had+ttg）：EV ≤ −min(h_had,h_ttg)+1e-9（解析值=P_A/S_B−1，
  介于 −h_ttg 与 −h_had 之间——混合 margin 的结构事实随报）；
- 三腿增强臂（had+hhad+ttg）：EV ≤ −min(h_had,h_hhad,h_ttg)+1e-9；
- crs 直购：EV = −h_crs 精确；
- 整数化注额：EV ≤ −h_min + 整数化界（≤2 元/腿舍入，界=Σ|Δstake|·o·p/B 报最大）。
税/结算映射钉值表随车。任何违例 → exit 1（停）。
"""

from __future__ import annotations

import math
import sys

import numpy as np

import e45_lib as L
from e45_step2_u1 import BASKET, CELL_NAME, HAD_DIR, basket_stakes, ev_expected, replay_pair

# 票 16 实测 close OR → haircut=1−1/OR
HAIRCUTS = {"had": 1 - 1 / 1.1339, "hhad": 1 - 1 / 1.1345,
            "ttg": 1 - 1 / 1.2786, "crs": 1 - 1 / 1.4544}

PROFILES = {  # λ 组（主,客）：强主/平衡/强客/低分/高分
    "强主": (2.6, 0.9), "平衡": (1.35, 1.35), "强客": (0.9, 2.6),
    "低分": (0.9, 0.8), "高分": (2.6, 2.4),
}
HI = 10  # 比分截断（0..10；>10 联合概率并入截断重归一，量级可忽略）


def poisson_pmf(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def fair_joint(lh: float, la: float) -> dict[tuple[int, int], float]:
    grid = [(h, a) for h in range(HI + 1) for a in range(HI + 1)]
    w = np.array([poisson_pmf(lh, h) * poisson_pmf(la, a) for h, a in grid])
    w /= w.sum()
    return dict(zip(grid, w, strict=True))


def marginals(joint: dict[tuple[int, int], float]) -> dict:
    had_p = {"h": 0.0, "d": 0.0, "a": 0.0}
    ttg_p = {f"s{k}": 0.0 for k in range(8)}
    crs_p = {k: 0.0 for k in L.CRS_KEYS}
    for (h, a), p in joint.items():
        had_p[L.had_dir(h, a)] += p
        ttg_p[f"s{L.ttg_band(h + a)}"] += p
        crs_p[L.crs_cell_key(h, a)] += p
    return {"had": had_p, "ttg": ttg_p, "crs": crs_p,
            "hhad": None, "joint": joint}


def price_play(p: dict, h: float) -> dict:
    return {k: (1.0 - h) / v for k, v in p.items()}


def main() -> int:
    print("== E-45 随车单测（E-04 同源恒等式）：同源合成面 EV≤−haircut 零违例 ==")
    print(f"haircuts（票 16 close OR 换算 1−1/OR）：{ {k: round(v, 4) for k, v in HAIRCUTS.items()} }")
    h_min_2leg = min(HAIRCUTS["had"], HAIRCUTS["ttg"])
    violations: list[str] = []
    n_checked = 0
    max_int_gap = 0.0
    max_basket_ev = -9.9

    for pname, (lh, la) in PROFILES.items():
        joint = fair_joint(lh, la)
        marg = marginals(joint)
        had = price_play(marg["had"], HAIRCUTS["had"])
        ttg = price_play(marg["ttg"], HAIRCUTS["ttg"])
        crs = price_play(marg["crs"], HAIRCUTS["crs"])
        # hhad（让球线取 -1/-1.5/1 三档示例；整数线结算可解析）
        for line in (-1.0, 1.0, 2.0):
            hh_p = {"h": 0.0, "d": 0.0, "a": 0.0}
            for (h, a), p in joint.items():
                hh_p[L.hhad_dir(h, a, line)] += p
            hhad = price_play(hh_p, HAIRCUTS["hhad"])
            # 期望逐（场线×格×预算）核验
            for cell, (d, b) in BASKET.items():
                for budget in (600, 6000):
                    # 直购 EV
                    o_c = crs[cell]
                    ev_d = marg["crs"][cell] * o_c - 1.0
                    n_checked += 1
                    if ev_d > -HAIRCUTS["crs"] + 1e-9:
                        violations.append(f"{pname} line{line} {cell} 直购 EV={ev_d:.6f}")
                    # 两腿篮（精确权重 EV 严格门 + 整数化 EV 界内门）
                    leg_odds = [had[HAD_DIR[d]], ttg[f"s{b}"]]
                    leg_p = [marg["had"][HAD_DIR[d]], marg["ttg"][f"s{b}"]]
                    s_b = sum(1.0 / o for o in leg_odds)
                    ev_exact = sum(leg_p) / s_b - 1.0
                    w_exact = [(1.0 / o) / s_b * budget for o in leg_odds]
                    ev_w = ev_expected(w_exact, leg_odds, leg_p, budget) / budget
                    n_checked += 1
                    if ev_w > -h_min_2leg + 1e-9:
                        violations.append(f"{pname} line{line} {cell} B{budget} 精确权重篮EV={ev_w:.9f}")
                    stakes = basket_stakes(leg_odds, budget)
                    ev_calc = ev_expected(stakes, leg_odds, leg_p, budget) / budget
                    n_checked += 1
                    max_basket_ev = max(max_basket_ev, ev_calc)
                    if ev_calc > -h_min_2leg + 0.005 + 1e-12:  # 整数化界（2 元/腿）
                        violations.append(f"{pname} line{line} {cell} B{budget} 整数化篮EV={ev_calc:.6f}")
                    int_gap = ev_calc - ev_exact
                    max_int_gap = max(max_int_gap, int_gap)
                    if abs(ev_w - ev_exact) > 1e-9:
                        violations.append(f"{pname} line{line} {cell} B{budget} 解析≠权重式 {ev_w:.9f}vs{ev_exact:.9f}")
                    # 三腿增强臂
                    legs3 = [had[HAD_DIR[d]], hhad[HAD_DIR[d]], ttg[f"s{b}"]]
                    p3 = [marg["had"][HAD_DIR[d]], hh_p[HAD_DIR[d]], marg["ttg"][f"s{b}"]]
                    sb3 = sum(1.0 / o for o in legs3)
                    w3 = [(1.0 / o) / sb3 * budget for o in legs3]
                    ev3w = ev_expected(w3, legs3, p3, budget) / budget
                    n_checked += 1
                    if ev3w > -min(h_min_2leg, HAIRCUTS["hhad"]) + 1e-9:
                        violations.append(f"{pname} line{line} {cell} B{budget} 三腿精确EV={ev3w:.9f}")
                    st3 = basket_stakes(legs3, budget)
                    ev3 = ev_expected(st3, legs3, p3, budget) / budget
                    n_checked += 1
                    if ev3 > -min(h_min_2leg, HAIRCUTS["hhad"]) + 0.005 + 1e-12:
                        violations.append(f"{pname} line{line} {cell} B{budget} 三腿整数化EV={ev3:.6f}")
            # 单玩法单注 EV = −h 精确
            for play, book, pm in (("had", had, marg["had"]), ("ttg", ttg, marg["ttg"]),
                                   ("crs", crs, marg["crs"])):
                for k, o in book.items():
                    ev = pm[k] * o - 1.0
                    n_checked += 1
                    if abs(ev + HAIRCUTS[play]) > 1e-9:
                        violations.append(f"{pname} {play} {k} 单注EV={ev:.9f}")
        print(f"  档 {pname}（λ={lh},{la}）：逐面核验完成")

    # 税/结算钉值表
    assert L.net_after_ticket_tax(10_000.0, 600) == 9_400.0
    assert L.net_after_ticket_tax(10_000.01, 600) == 10_000.01 * 0.8 - 600
    assert L.crs_cell_key(2, 1) == "s02s01" and L.crs_cell_key(6, 1) == "s-1sh"
    assert L.had_dir(3, 3) == "d" and L.ttg_band(11) == 7
    had0 = {"h": 2.0, "d": 3.4, "a": 3.8}
    ttg0 = {f"s{i}": 8.0 + i for i in range(8)}
    crs0 = {k: 30.0 for k in L.CRS_KEYS}
    # 钉值 1：(1:1) 格、比分 1:1——两腿全中；直购 600×30=18000>1 万 → 税后 14400
    st = basket_stakes([3.4, 10.0], 600)
    r1 = replay_pair(had0, ttg0, crs0, (1, 1), "s01s01", 600)
    assert r1 is not None
    assert abs(r1["net_direct"] - (18000 * 0.8 - 600)) < 1e-9
    assert abs(r1["net_basket"] - (st[0] * 3.4 + st[1] * 10.0 - 600)) < 1e-9
    assert abs(r1["D"] - (r1["net_basket"] - r1["net_direct"])) < 1e-12
    # 钉值 2：(1:1) 格、比分 2:2——had 腿中 ttg 腿不中；直购不中
    r2 = replay_pair(had0, ttg0, crs0, (2, 2), "s01s01", 600)
    assert r2 is not None and abs(r2["net_basket"] - (st[0] * 3.4 - 600)) < 1e-9
    assert r2["net_direct"] == -600.0
    # 钉值 3：(0:0) 格、比分 3:0——两腿全不中（band 3≠0、H≠D）；直购不中
    r3 = replay_pair(had0, ttg0, crs0, (3, 0), "s00s00", 600)
    assert r3 is not None and r3["net_basket"] == -600.0 and r3["net_direct"] == -600.0
    print(f"核验总数 {n_checked}（另结算/税钉值 3 组）；整数化最大 EV 上偏 {max_int_gap:.6f}（界 0.005）；"
          f"两腿篮最大 EV {max_basket_ev:+.6f}（≤−{h_min_2leg:.4f} 应零违例）")
    if violations:
        print(f"违例 {len(violations)} 条（E-04：太好的 EV 先问是不是破坏了恒等式）：")
        for v in violations[:20]:
            print(f"  ✗ {v}")
        return 1
    print("零违例——PASS（U1 可跑）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
