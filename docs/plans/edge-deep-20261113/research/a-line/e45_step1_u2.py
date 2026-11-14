#!/usr/bin/env python3
"""E-45 U2：JC 跨玩法收盘恒等式（仪器底座，结构面，只读）。

prereg-e45-route-a §2 冻结口径：
- 末笔行（票 16 先例，f 后缀键=变价方向旗不入价），简单 1/o 同侧归一主锚；
- 三 pairwise：had↔crs（H/D/A）、ttg↔crs（k=0..7）、经 crs 的 had↔ttg 传递
  （π_ttg×P_crs(dir|band) vs π_had 与反向 π_had×P_crs(band|dir) vs π_ttg）；
- 分布+分位数 p50/p90/p95/max 逐向逐格；era 三断点分段+断点内自然季分块；
- Shin 触发（类推条款）：任一头条读数（中位/分位）量级 <1.41pp → 强制 Shin
  双读同报（只报不判）；否则单读+Shin 附录随报（本实现两种情形都附全表）；
- 次读数：as-of 轨迹（had 事件时刻 t 取各玩法 ≤t 最近行重算 Δ）——描述性，
  含调价非同步（陈旧 as-of 事件占比）探针（§2.2 第一归因候选证据）。

输出：stdout（tee 到 u2-raw-output.txt）+ u2_quantiles.json（U1 底座对照）。
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import defaultdict

import numpy as np

import e45_lib as L

SHIN_TRIGGER_PP = 1.41  # §5-18 带位移参照值（2026-11-14 冻结类推条款）
OTHER_KEY = {"H": "s-1sh", "D": "s-1sd", "A": "s-1sa"}


def deltas_from_pi(pi: dict) -> dict[str, float]:
    """三 pairwise 逐场 Δ（简单归一/Shin 同式）：Δ=π_crs 侧 − π_对照侧。

    缺侧（had 未开售 / Shin 无定义侧）跳过该族。
    """
    out: dict[str, float] = {}
    if pi["had"] is not None and pi["crs_dir"] is not None:
        for d, dk in (("H", "h"), ("D", "d"), ("A", "a")):
            out[f"had↔crs:{d}"] = pi["crs_dir"][d] - pi["had"][dk]
    if pi["ttg"] is not None and pi["crs_band"] is not None:
        for k in range(8):
            out[f"ttg↔crs:s{k}"] = pi["crs_band"][k] - pi["ttg"][f"s{k}"]
    if not (pi["had"] is not None and pi["ttg"] is not None
            and pi["crs_by_key"] is not None):
        return out
    # 传递 A：π_ttg × P_crs(dir | band) → 方向分布 vs π_had
    for d, dk in (("H", "h"), ("D", "d"), ("A", "a")):
        trans = 0.0
        for k in range(8):
            m = pi["crs_band"][k]
            if m <= 0:
                continue
            mass = math.fsum(pi["crs_by_key"][key]
                             for cell, key in L.CELL_TO_KEY.items()
                             if L.BAND_OF_CELL[cell] == k and L.DIR_OF_CELL[cell] == d)
            if k == 7:  # 尾格比分（h+a≥7 主体）归 band7 条件
                mass += pi["crs_by_key"][OTHER_KEY[d]]
            trans += pi["ttg"][f"s{k}"] * mass / m
        out[f"传递:ttg→{d}"] = trans - pi["had"][dk]
    # 传递 B：π_had × P_crs(band | dir) → 总球分布 vs π_ttg
    for k in range(8):
        trans = 0.0
        for d, dk in (("H", "h"), ("D", "d"), ("A", "a")):
            m = pi["crs_dir"][d]
            if m <= 0:
                continue
            mass = math.fsum(pi["crs_by_key"][key]
                             for cell, key in L.CELL_TO_KEY.items()
                             if L.BAND_OF_CELL[cell] == k and L.DIR_OF_CELL[cell] == d)
            if k == 7:
                mass += pi["crs_by_key"][OTHER_KEY[d]]
            trans += pi["had"][dk] * mass / m
        out[f"传递:had→s{k}"] = trans - pi["ttg"][f"s{k}"]
    return out


def collect(cache: dict, method: str) -> tuple[dict[str, list[tuple[str, float]]], dict]:
    """逐场 Δ（带收盘日期键）。返回 ({name: [(date, val)]}, meta)。"""
    deltas: dict[str, list[tuple[str, float]]] = defaultdict(list)
    fc = {"had+crs": 0, "ttg+crs": 0, "all3": 0, "pi_none": 0}
    for rec in cache["recs"]:
        if not rec["date"]:
            continue
        had, ttg, crs = rec["had"], rec["ttg"], rec["crs"]
        has_hc = had is not None and crs is not None
        has_tc = ttg is not None and crs is not None
        if not (has_hc or has_tc):
            continue
        pi = L.pi_faces(had or {}, ttg or {}, crs or {}, method=method)
        if pi is None:
            fc["pi_none"] += 1
            continue
        d = deltas_from_pi(pi)
        for name, v in d.items():
            fam = name.split(":")[0]
            if fam == "had↔crs" and not has_hc:
                continue
            if fam == "ttg↔crs" and not has_tc:
                continue
            deltas[name].append((rec["date"], v))
        fc["had+crs" if has_hc and not has_tc else
           "ttg+crs" if has_tc and not has_hc else "all3"] += 1
    return dict(deltas), fc


def qrow(name: str, vals: list[float]) -> str:
    st = L.qstats(vals)
    return (f"{name:<16}{st['n']:>8}{st['mean']*100:>+9.3f}{st['se']*100:>8.3f}"
            f"{st['p50']*100:>+9.3f}{st['p90']*100:>+9.3f}{st['p95']*100:>+9.3f}"
            f"{st['max']*100:>+9.3f}{st['min']*100:>+9.3f}")


def main() -> None:
    cache = L.load_cache()
    meta0 = cache["meta"]
    print("== E-45 U2：JC 跨玩法收盘恒等式（结构面；bronze 末笔，票 16 先例解析）==")
    print(f"缓存：lines={meta0['n_lines']} sids={len(cache['recs'])} dup_rows={meta0['dup_rows']} "
          f"built={meta0['built']}；close 有效面：{meta0['play_present']}；弃锚：{meta0['drop_anchor'] or '0'}")

    deltas, fc = collect(cache, "simple")
    names = sorted(deltas)
    print(f"\n帧计数（简单归一）：{fc}（all3=had+ttg+crs 同时在场）")

    # ---- 覆盖账 ----
    era_count: dict[str, int] = defaultdict(int)
    season_count: dict[int, int] = defaultdict(int)
    for rec in cache["recs"]:
        if rec["date"] and (rec["had"] or rec["ttg"] or rec["crs"]):
            era_count[L.era_of(rec["date"])] += 1
            season_count[L.season_y0(rec["date"])] += 1
    print("\n-- 覆盖账（era 三断点 2014-10-01/2019-02-11/2020-11-01；断点1先于数据起 2016-01）--")
    print("era 场数:", dict(sorted(era_count.items())))
    print("季分块场数:", {y: season_count[y] for y in sorted(season_count)})

    # ---- 主读数 ----
    print("\n-- 主读数（简单 1/o 同侧归一主锚）：Δ=π_crs侧−π_对照侧，全量分布 --")
    print(f"{'格':<16}{'n':>8}{'mean':>9}{'±se':>8}{'p50':>9}{'p90':>9}{'p95':>9}{'max':>9}{'min':>9}")
    headline: dict[str, dict] = {}
    for name in names:
        headline[name] = L.qstats([v for _, v in deltas[name]])
        print(qrow(name, [v for _, v in deltas[name]]))

    trig = sorted({n for n in names for q in ("p50", "p90", "p95")
                   if abs(headline[n][q]) * 100 < SHIN_TRIGGER_PP})
    print(f"\nShin 触发判定（阈 {SHIN_TRIGGER_PP}pp 类推条款）："
          f"{'触发——Shin 双读同报' if trig else '未触发——单读为主'}"
          f"（触发的头条格 {len(trig)}/{len(names)}：{trig[:8]}{'…' if len(trig) > 8 else ''}）")

    # ---- era 三断点分段 ----
    print("\n-- era 三断点分段（主锚；p50/p95）--")
    print(f"{'格':<16}{'era':<28}{'n':>8}{'mean':>9}{'p50':>9}{'p95':>9}")
    eras = ("era1(<2019-02-11)", "era2(2019-02-11..2020-11-01)", "era3(>=2020-11-01)")
    for name in names:
        by_era: dict[str, list[float]] = defaultdict(list)
        for date, v in deltas[name]:
            by_era[L.era_of(date)].append(v)
        for era in eras:
            st = L.qstats(by_era.get(era, []))
            if st["n"] == 0:
                continue
            print(f"{name:<16}{era:<28}{st['n']:>8}{st['mean']*100:>+9.3f}"
                  f"{st['p50']*100:>+9.3f}{st['p95']*100:>+9.3f}")

    # ---- 断点内自然季分块（族级 mean|Δ|）----
    # 注：带划分全 31 格覆盖后，逐场 Σ向 Δ≡0（归一恒等式）——族级带符号合并无信息，
    # 季分块用族内 mean|Δ|（逐场逐向绝对值均值）读漂移。
    fam_of = {"had↔crs": 3, "ttg↔crs": 8, "传递": 11}
    by_season: dict[tuple[str, int], list[float]] = defaultdict(list)
    sum_check = defaultdict(float)
    for name in names:
        fam = name.split(":")[0]
        for date, v in deltas[name]:
            by_season[(fam, L.season_y0(date))].append(abs(v))
            sum_check[(fam, date)] += v
    max_id = max((abs(v) for v in sum_check.values()), default=0.0)
    print(f"\n归一恒等式内检：逐场逐族 ΣΔ 绝对值最大 {max_id:.2e}（应≈0）")
    print("\n-- 断点内自然季分块（主锚；族内 mean|Δ| pp，括号=场数；季=7月1日界）--")
    print(f"{'季':<6}{'had↔crs|Δ|':>18}{'ttg↔crs|Δ|':>18}{'传递|Δ|':>18}")
    for y0 in sorted({y for _, y in by_season}):
        cells = []
        for fam, div in fam_of.items():
            vals = by_season.get((fam, y0), [])
            cells.append(f"{np.mean(vals)*100:.3f}({len(vals)//div})" if vals else "--")
        print(f"{y0:<6}{cells[0]:>18}{cells[1]:>18}{cells[2]:>18}")

    # ---- Shin 附录/双读 ----
    ds, fcs = collect(cache, "shin")
    print(f"\n-- Shin{'双读（已触发）' if trig else '附录'}（Štrumbelj 2014 iterated，报告 27 同式；只报不判）--")
    print(f"Shin 无定义场（B<=1 全玩法收敛失败）：{fcs['pi_none']}")
    print(f"{'格':<16}{'n':>8}{'mean':>9}{'p50':>9}{'p90':>9}{'p95':>9}{'max':>9}")
    shin_head: dict[str, dict] = {}
    for name in names:
        if name not in ds:
            continue
        vals = [v for _, v in ds[name]]
        shin_head[name] = L.qstats(vals)
        st = shin_head[name]
        print(f"{name:<16}{st['n']:>8}{st['mean']*100:>+9.3f}{st['p50']*100:>+9.3f}"
              f"{st['p90']*100:>+9.3f}{st['p95']*100:>+9.3f}{st['max']*100:>+9.3f}")

    # ---- 次读数：as-of 轨迹（描述性）----
    print("\n-- 次读数：as-of 轨迹（had 事件时刻取各玩法 ≤t 最近行重算 Δ；描述性）--")
    asof_abs: dict[str, list[float]] = defaultdict(list)
    final_abs: dict[str, list[float]] = defaultdict(list)
    stale_events = total_events = 0
    close_deltas: dict[str, float] = {}
    rec_by_sid = {r["sid"]: r for r in cache["recs"]}
    for tr in cache["asof"]:
        snaps = tr["snaps"]
        rec = rec_by_sid.get(tr["sid"])
        d_close = None
        if rec and rec["had"] and rec["ttg"] and rec["crs"]:
            pi_c = L.pi_faces(rec["had"], rec["ttg"], rec["crs"])
            if pi_c is not None:
                d_close = deltas_from_pi(pi_c)
        for i, s in enumerate(snaps):
            pi = L.pi_faces(s["had"], s["ttg"], s["crs"])
            if pi is None:
                continue
            d = deltas_from_pi(pi)
            is_final = i == len(snaps) - 1
            for name, v in d.items():
                if name.startswith("had↔crs") or name.startswith("ttg↔crs"):
                    asof_abs[name].append(v)
                    if is_final:
                        final_abs[name].append(v)
            total_events += 1
            t = s["t"]
            if s["ttg_t"] < t or s["crs_t"] < t:
                stale_events += 1
    print(f"快照事件 {total_events}；陈旧 as-of 事件（ttg 或 crs 最近行时刻早于 had 事件时刻）"
          f"{stale_events}（{100*stale_events/max(total_events,1):.1f}%）——调价非同步证据（§2.2 第一归因候选）")
    print(f"{'格':<16}{'as-of n':>9}{'as-of|Δ|mean':>13}{'末事件|Δ|mean':>13}")
    for name in sorted(asof_abs):
        a = np.abs(asof_abs[name])
        c = np.abs(final_abs[name])
        print(f"{name:<16}{len(a):>9}{a.mean()*100:>12.3f}pp{c.mean()*100:>12.3f}pp")

    # ---- 平局方向本地反向预设注记（§5）----
    # 预设=平局带高估（E-24 +6.7pp 高买）。U2 两面均 JC 自家：读数语义=更贴人群的
    # 旗舰面（had）相对 crs 派生边际是否把平局定更高——Δ_D<0 ⇔ had(d)>π_crs→D
    # ⇔ 旗舰面平局更高 = 与本地预设同向；Δ_D>0 = 文献（低估）方向 = 异常读数记录。
    print("\n-- 平局方向本地反向预设注记（§5：本地预设=平局带高估；文献低估方向=异常读数）--")
    for name, lab in (("had↔crs:D", "π_crs→D − π_had(d)"),
                      ("传递:ttg→D", "π_ttg×P_crs(D|·) − π_had(d)")):
        if name in headline and headline[name]["n"]:
            med = headline[name]["p50"] * 100
            if med < 0:
                note = "had 侧平局更高——与本地预设同向（高估在更贴人群面），结构读数记录"
            else:
                note = "had 侧平局更低——与本地预设反向（文献低估方向）→ 按异常读数记录，不翻案"
            print(f"  {name} [{lab}]: p50={med:+.3f}pp → {note}")

    quant = {n: {q: headline[n][q] for q in ("mean", "p50", "p90", "p95", "n")}
             for n in names if headline[n]["n"]}
    quant["_shin"] = {n: {q: shin_head[n][q] for q in ("mean", "p50", "p95", "n")}
                      for n in shin_head if shin_head[n]["n"]}
    with open("u2_quantiles.json", "w") as f:
        json.dump(quant, f, ensure_ascii=False, indent=1)
    print("\nu2_quantiles.json 已导出（U1 底座对照 δ₀ 分位带）")


if __name__ == "__main__":
    main()
