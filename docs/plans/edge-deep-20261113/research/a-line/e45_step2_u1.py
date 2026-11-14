#!/usr/bin/env python3
"""E-45 U1：跨玩法 dutching 复制 crs（配对判读，票 22 配对法；只读）。

prereg-e45-route-a §3 冻结口径：
- 配对单元=（场, crs 完备格）：复制篮 [had 向 + ttg 档] 两腿等支付权重
  w=(1/o)/S_B（票 22 形式适配）vs crs 直购同格；同报价时点=末笔；同预算 B。
- 完备格=9/31（(dir,band) 粗格比分集恰为该格比分集；3+8 粗格张不成 31 细格
  的形状残差逐格单列，不进配对判读=可判面分母）。
- 执行摩擦两口径：票面 vs 可执行（HAD/TTG/CRS singleList single=1 三腿全开；
  2 元整数化票 22 原式）；主表=可执行。
- 税=E-31 单票口径（prereg §3.2 冻结）：单票奖金>1 万全额 20%。
- 主预算 B=600（票 22 主口径），税敏感臂 B=6000。
- 三窗=季边界（y0≤2021 search / 2022-23 validation / 2024-25 confirmation），
  n 地板 200/200/100；配对 z 单侧 α=0.05；BH 族=本轮全部格×热度带（36 格，
  p=1.0 入族）；MDE₈₀=2.8016·SE 随报；验证窗零存活→确认窗不消费。
- hhad 增强臂（3 腿 had+hhad+ttg）只报不判。
- U2 底座对照（§2.4）：每格随报 U2 Δ 分位带 δ₀ 与货币空间换算。

E-04 单测（e45_step2_selftest.py）先行：同源合成面上 EV≤−haircut 零违例，
违例即停不跑本面。
"""

from __future__ import annotations

import json
from collections import defaultdict

import numpy as np

import e45_lib as L

BASKET, RESIDUAL = L.replication_map()
CELL_NAME = {
    "s01s00": "1:0", "s02s00": "2:0", "s00s01": "0:1", "s00s02": "0:2",
    "s00s00": "0:0", "s01s01": "1:1", "s02s02": "2:2", "s03s03": "3:3",
    "s-1sd": "平其他",
}
HAD_DIR = {"H": "h", "D": "d", "A": "a"}
BUDGETS = (600, 6000)
N_FLOOR = {"search": 200, "validation": 200, "confirmation": 100}


# ---------------------------------------------------------------- 计算器（E-04 单测同一件）

def basket_stakes(leg_odds: list[float], budget: int) -> list[int]:
    """等支付两/三腿篮权重 → 2 元整数化注额（票 22 round_stakes 原式）。"""
    inv = [1.0 / o for o in leg_odds]
    s_b = sum(inv)
    return L.round_stakes([v / s_b for v in inv], budget)


def ev_expected(stakes: list[int], leg_odds: list[float],
                leg_probs: list[float], budget: int) -> float:
    """合成面期望 EV（E-04 单测用；与重放共用 stakes/赔率/结算事件构造）。"""
    ev = -float(budget)
    for stake, o, p in zip(stakes, leg_odds, leg_probs, strict=True):
        ev += stake * o * p
    return ev


def replay_pair(had: dict, ttg: dict, crs: dict, score: tuple[int, int] | None,
                cell_key: str, budget: int, singles: dict | None = None,
                hhad: dict | None = None, hhad_line: float | None = None,
                ) -> dict | None:
    """一对（复制篮 vs crs 直购）构造+结算。返回票面读数 dict；可执行性由调用方判。

    legs 事件（与结算映射同一件）：
    - had 腿命中 ⇔ had_dir(hg,ag)==dir；ttg 腿命中 ⇔ ttg_band(hg+ag)==band；
    - crs 直购命中 ⇔ crs_cell_key(hg,ag)==cell。
    """
    if score is None:
        return None
    d, b = BASKET[cell_key]
    leg_odds = [had[HAD_DIR[d]], ttg[f"s{b}"]]
    stakes = basket_stakes(leg_odds, budget)
    hg, ag = score
    had_hit = 1.0 if L.had_dir(hg, ag) == HAD_DIR[d] else 0.0
    ttg_hit = 1.0 if L.ttg_band(hg + ag) == b else 0.0
    prize_b = stakes[0] * leg_odds[0] * had_hit + stakes[1] * leg_odds[1] * ttg_hit
    o_c = crs[cell_key]
    prize_d = budget * o_c if L.crs_cell_key(hg, ag) == cell_key else 0.0
    net_b = L.net_after_ticket_tax(prize_b, budget)
    net_d = L.net_after_ticket_tax(prize_d, budget)
    out = {"cell": cell_key, "o_c": o_c, "dir": d, "band": b,
           "net_basket": net_b, "net_direct": net_d, "D": net_b - net_d,
           "s_b": sum(1.0 / o for o in leg_odds)}
    # hhad 增强臂（3 腿，只报不判）：hhad 腿命中 ⇔ 让球向==d（大小写经 HAD_DIR 归一）
    if hhad is not None and hhad_line is not None:
        hdir = L.hhad_dir(hg, ag, hhad_line)
        legs3 = [had[HAD_DIR[d]], hhad[HAD_DIR[d]], ttg[f"s{b}"]]
        stakes3 = basket_stakes(legs3, budget)
        h_hit = 1.0 if hdir == HAD_DIR[d] else 0.0
        prize3 = (stakes3[0] * legs3[0] * had_hit + stakes3[1] * legs3[1] * h_hit
                  + stakes3[2] * legs3[2] * ttg_hit)
        out["net_basket_hhad"] = L.net_after_ticket_tax(prize3, budget)
    return out


def same_source_ev(had: dict, ttg: dict, crs: dict, cell_key: str, budget: int) -> dict:
    """同源（各玩法自家 1/o 归一=公允）下的票面结构 EV：U1 读数的 margin 差先验面板。"""
    d, b = BASKET[cell_key]
    q_had = L.simple_norm(np.array([1.0 / had[k] for k in L.HAD_KEYS]))
    q_ttg = L.simple_norm(np.array([1.0 / ttg[k] for k in L.TTG_KEYS]))
    o_dir, o_band = had[HAD_DIR[d]], ttg[f"s{b}"]
    s_b = 1.0 / o_dir + 1.0 / o_band
    p_a = float(q_had[L.HAD_KEYS.index(HAD_DIR[d])] + q_ttg[b])
    o_c = crs[cell_key]
    ev_b = p_a / s_b - 1.0
    ev_d = float(q_crs_cell(crs, cell_key)) * o_c - 1.0
    return {"ev_basket": ev_b, "ev_direct": ev_d, "pred_D": ev_b - ev_d}


def q_crs_cell(crs: dict, cell_key: str) -> float:
    inv = np.array([1.0 / crs[k] for k in L.CRS_KEYS])
    return float(inv[L.CRS_KEYS.index(cell_key)] / inv.sum())


# ---------------------------------------------------------------- 主流程

def main() -> None:
    cache = L.load_cache()
    with open("u2_quantiles.json") as f:
        u2q = json.load(f)

    rows = []  # (sid, date, window, cell, band(o_c), executable, D600, D6000, hh600…)
    cov = defaultdict(int)
    for rec in cache["recs"]:
        if not (rec["date"] and rec["had"] and rec["ttg"] and rec["crs"] and rec["score"]):
            if rec["date"] and rec["ttg"] and rec["crs"] and rec["score"]:
                cov["无had(仅ttg+crs)"] += 1
            continue
        w = L.window_of_season(L.season_y0(rec["date"]))
        if w is None:
            cov["季2026(窗外)"] += 1
            continue
        cov["配对面"] += 1
        sg = rec["single"]
        exec_ok = (sg.get("HAD") == 1 and sg.get("TTG") == 1 and sg.get("CRS") == 1)
        for cell in BASKET:
            r6 = replay_pair(rec["had"], rec["ttg"], rec["crs"], rec["score"],
                             cell, 600, sg, rec["hhad"], rec["hhad_line"])
            r60 = replay_pair(rec["had"], rec["ttg"], rec["crs"], rec["score"],
                              cell, 6000, sg, rec["hhad"], rec["hhad_line"])
            ss = same_source_ev(rec["had"], rec["ttg"], rec["crs"], cell, 600)
            rows.append({
                "sid": rec["sid"], "date": rec["date"], "window": w,
                "cell": cell, "band": L.heat_band(r6["o_c"]),
                "exec": exec_ok, "o_c": r6["o_c"],
                "D600": r6["D"], "D6000": r60["D"],
                "net_b": r6["net_basket"], "net_d": r6["net_direct"],
                "pred_D": ss["pred_D"], "ev_b": ss["ev_basket"], "ev_d": ss["ev_direct"],
                "hh600": r6.get("net_basket_hhad"),
            })
        if exec_ok:
            cov["可执行场"] += 1

    print("== E-45 U1：dutching 复制 crs 配对（票 22 配对法；末笔同点、同预算、单票税）==")
    print(f"复制完备率（结构）：{len(BASKET)}/31 = {len(BASKET)/31:.1%}（可判面分母=9 完备格；"
          f"22 不完备格单列，见完备性账）")
    print(f"覆盖账：{dict(cov)}")
    n_exec = sum(1 for r in rows if r["exec"])
    print(f"配对行（场×完备格）：{len(rows)}；可执行行：{n_exec}（{n_exec/len(rows):.1%}）——"
          f"主表=可执行口径（HAD/TTG/CRS 三 single=1）")

    # ---- 完备性账（形状残差逐格）----
    print("\n-- 完备性账：31 格分类（结构，与数据无关）--")
    print("完备格（进配对判读）:")
    for c, (d, b) in sorted(BASKET.items()):
        print(f"  {CELL_NAME.get(c, c):<6}{c:<9} dir={d} band={b}")
    print("不完备格（形状残差，不进判读；残差方向=粗格内兄弟格，残差量级=兄弟格 1/o 占比）：")
    # 兄弟格隐含质量占比（全样本均值，描述性量级）
    mass_ratio: dict[str, list[float]] = defaultdict(list)
    for rec in cache["recs"]:
        if not rec["crs"]:
            continue
        inv_total = sum(1.0 / o for o in rec["crs"].values())
        for key, sibs in RESIDUAL.items():
            own = 1.0 / rec["crs"][key]
            sib = sum(1.0 / rec["crs"][s] for s in sibs)
            mass_ratio[key].append(sib / (own + sib) if (own + sib) > 0 else 0.0)
    for key, sibs in sorted(RESIDUAL.items()):
        mr = float(np.mean(mass_ratio[key]))
        print(f"  {CELL_NAME.get(key, key):<6}{key:<9} 兄弟={','.join(sibs)}"
              f" 兄弟隐含占比均值={mr:.3f}")

    # ---- 主表：逐格×热度带×窗（可执行口径，B=600 与 6000 并列）----
    u2_band_of_cell = {c: b for c, (d, b) in BASKET.items()}
    u2_dir_of_cell = {c: d for c, (d, b) in BASKET.items()}
    print("\n-- 主读数：配对差 D=复制篮税后EV−crs直购税后EV（逐场一读；可执行口径）--")
    slices = sorted({(r["cell"], r["band"]) for r in rows})
    fam_val: list[tuple[str, float]] = []
    detail: dict[tuple, dict] = {}
    for cell, band in slices:
        eid = f"{cell}|{band}"
        for w in ("search", "validation", "confirmation"):
            sel = [r for r in rows if r["cell"] == cell and r["band"] == band
                   and r["window"] == w and r["exec"]]
            m6, s6, n6 = L.clustered_mean([(r["sid"], r["D600"]) for r in sel])
            m60, s60, n60 = L.clustered_mean([(r["sid"], r["D6000"]) for r in sel])
            z6 = m6 / s6 if s6 and s6 > 0 else float("nan")
            z60 = m60 / s60 if s60 and s60 > 0 else float("nan")
            floor = N_FLOOR[w]
            ok = n6 >= floor
            detail[(cell, band, w)] = {"n": n6, "m": m6, "se": s6, "z": z6,
                                       "m60": m60, "se60": s60, "z60": z60,
                                       "n60": n60, "floor_ok": ok,
                                       "mde80": L.MDE80_K * s6 if s6 and s6 > 0 else float("nan")}
            if w == "validation":
                fam_val.append((eid, z6 if ok else float("nan")))
    # 轮级单家族 BH（E-32 修订 C：全 36 格入族，z 不可算/不足 n → p=1.0）
    all_eids = [f"{c}|{b}" for c, (dc, bc) in sorted(BASKET.items()) for b in ("<2", "2-4", "4-8", ">8")]
    fam_full = [(eid, dict(fam_val).get(eid, float("nan"))) for eid in all_eids]
    bh_pass = L.bh_family(fam_full, alpha=0.05)
    print(f"BH 族=本轮全部格×热度带（{len(fam_full)} 格，轮级单家族 α=0.05）；"
          f"验证窗存活：{sorted(bh_pass) if bh_pass else '无'}")

    hdr = (f"{'格':<10}{'带':<5}{'窗':<14}{'n':>6}{'D̄600':>9}{'±se':>8}{'z':>7}"
           f"{'MDE80':>8}{'D̄6000':>9}{'z60':>7}{'δ0对照(p95)':>12}")
    for w in ("search", "validation", "confirmation"):
        print(f"\n[{w}]（n 地板 {N_FLOOR[w]}）")
        print(hdr)
        for cell, band in slices:
            dd = detail[(cell, band, w)]
            if dd["n"] == 0:
                continue
            d_key = f"had↔crs:{u2_dir_of_cell[cell]}"
            b_key = f"ttg↔crs:s{u2_band_of_cell[cell]}"
            d0 = max(abs(u2q[d_key]["p95"]), abs(u2q[b_key]["p95"]))
            o_c_med = float(np.median([r["o_c"] for r in rows
                                       if r["cell"] == cell and r["band"] == band
                                       and r["window"] == w and r["exec"]]))
            d0_money = d0 * o_c_med
            flag = "" if dd["floor_ok"] else " n<地板"
            star = " ★BH存活" if (w == "validation" and f"{cell}|{band}" in bh_pass) else ""
            print(f"{CELL_NAME.get(cell, cell):<10}{band:<5}{w:<14}{dd['n']:>6}"
                  f"{dd['m']:>+9.4f}{dd['se']:>8.4f}{dd['z']:>+7.2f}"
                  f"{dd['mde80']:>8.4f}{dd['m60']:>+9.4f}{dd['z60']:>+7.2f}"
                  f"{d0_money:>11.3f}{flag}{star}")

    # 确认窗（只对 BH 幸存者；零存活→不消费）
    if bh_pass:
        print("\n[confirmation 一次性消费]（BH 幸存格；失败即死）")
        for eid in sorted(bh_pass):
            cell, band = eid.split("|")
            dd = detail[(cell, band, "confirmation")]
            verdict = ("存活" if dd["floor_ok"] and dd["z"] > 1.6449 else
                       "死（失败即死）" if dd["n"] > 0 else "无行（无法识别）")
            print(f"  {eid}: n={dd['n']} D̄={dd['m']:+.4f} z={dd['z']:+.2f} MDE80={dd['mde80']:.4f} → {verdict}")
    else:
        print("\n[confirmation 不消费]：验证窗 BH 零存活——停止条件触发（E-40 机械结果化）")

    # ---- 票面 vs 可执行两口径并列表（B=600，全窗 pooled+分窗）----
    print("\n-- 执行摩擦两口径（B=600；D̄±se；票面 vs 可执行）--")
    print(f"{'格':<10}{'窗':<14}{'票面n':>7}{'票面D̄':>9}{'可执行n':>8}{'可执行D̄':>9}")
    for cell in sorted(BASKET):
        for w in ("search", "validation", "confirmation"):
            face = [r for r in rows if r["cell"] == cell and r["window"] == w]
            ex = [r for r in face if r["exec"]]
            mf, sf, nf = L.clustered_mean([(r["sid"], r["D600"]) for r in face])
            me, se_, ne = L.clustered_mean([(r["sid"], r["D600"]) for r in ex])
            print(f"{CELL_NAME.get(cell, cell):<10}{w:<14}{nf:>7}{mf:>+9.4f}{ne:>8}{me:>+9.4f}")

    # ---- 同源结构预期 D（margin 差先验面板，描述性）----
    print("\n-- 同源票面结构预期 D（各玩法自家归一=公允的 margin 差先验；描述性，prereg §3.1 先验量级）--")
    for cell in sorted(BASKET):
        sub = [r for r in rows if r["cell"] == cell and r["exec"]]
        print(f"  {CELL_NAME.get(cell, cell):<6}n={len(sub)} 预期D̄={np.mean([r['pred_D'] for r in sub]):+.4f}"
              f" 票面EV篮={np.mean([r['ev_b'] for r in sub]):+.4f} 直购={np.mean([r['ev_d'] for r in sub]):+.4f}")

    # ---- 两臂各自 ROI（判读必需列：D>0 是 margin 差结构，两臂对庄家均深负）----
    print("\n-- 两臂各自税后 ROI/预算（可执行口径，B=600；D̄=篮−直购）--")
    print(f"{'格':<10}{'窗':<14}{'n':>6}{'篮ROI':>9}{'直购ROI':>9}{'D̄/B':>8}{'预期D̄/B':>9}")
    for cell in sorted(BASKET):
        for w in ("search", "validation", "confirmation"):
            sub = [r for r in rows if r["cell"] == cell and r["window"] == w and r["exec"]]
            if not sub:
                continue
            roi_b = np.mean([r["net_b"] for r in sub]) / 600
            roi_d = np.mean([r["net_d"] for r in sub]) / 600
            dbar = np.mean([r["D600"] for r in sub]) / 600
            pred = np.mean([r["pred_D"] for r in sub])
            print(f"{CELL_NAME.get(cell, cell):<10}{w:<14}{len(sub):>6}{roi_b:>+9.4f}"
                  f"{roi_d:>+9.4f}{dbar:>8.4f}{pred:>9.4f}")

    # ---- hhad 增强臂（只报不判）----
    print("\n-- hhad 增强臂（3 腿 had+hhad+ttg；只报不判）--")
    hh_rows = [r for r in rows if r["hh600"] is not None]
    n_hh_all, n_hh_exec2 = 0, 0
    for rec in cache["recs"]:
        if rec["date"] and rec["hhad"] and rec["hhad_line"] and rec["had"] and rec["ttg"] and rec["crs"]:
            n_hh_all += 1
            if (rec["single"].get("HAD") == 1 and rec["single"].get("HHAD") == 1
                    and rec["single"].get("TTG") == 1 and rec["single"].get("CRS") == 1):
                n_hh_exec2 += 1
    print(f"hhad 面在场配对场 {n_hh_all}；四 single 全开场 {n_hh_exec2}"
          f"（HHAD single=1 极稀——增强臂读数=票面口径，可执行面近空如实记）")
    for cell in sorted(BASKET):
        sub = [r for r in hh_rows if r["cell"] == cell]
        if not sub:
            continue
        dh = [r["hh600"] - r["net_d"] for r in sub]
        print(f"  {CELL_NAME.get(cell, cell):<6}n={len(sub)} D̄(hhad篮)={np.mean(dh):+.4f}")

    # 落盘机器账
    with open("u1-rows.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("\nu1-rows.jsonl 已落盘（逐行原始读数，可复算）")


if __name__ == "__main__":
    main()
