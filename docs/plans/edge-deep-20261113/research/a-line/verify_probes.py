#!/usr/bin/env python3
"""E-45 正确性探针（票 16 §5 先例：独立路径复算+边界探查）。"""
import json
from collections import Counter
import numpy as np
import e45_lib as L

cache = L.load_cache()
recs = cache["recs"]

# 探针1：无 score 的全玩法场次按年分布（U1 帧排除项）
ns = Counter()
for r in recs:
    if r["had"] and r["ttg"] and r["crs"] and r["score"] is None:
        ns[r["date"][:7]] += 1
print("探针1 无score全玩法场（按月）:", dict(sorted(ns.items())) or "0")

# 探针2：U2 单场手工复算（独立路径：直接从缓存行重算 π 与 Δ）
r = next(x for x in recs if x["had"] and x["ttg"] and x["crs"] and x["score"])
pi = L.pi_faces(r["had"], r["ttg"], r["crs"])
inv_crs = {k: 1.0/o for k, o in r["crs"].items()}
z = sum(inv_crs.values())
h_mass = sum(v for k, v in inv_crs.items() if k in ("s-1sh","s01s00","s02s00","s02s01","s03s00","s03s01","s03s02","s04s00","s04s01","s04s02","s05s00","s05s01","s05s02"))
inv_had = {k: 1.0/r["had"][k] for k in ("h","d","a")}
zh = sum(inv_had.values())
print(f"探针2: π_crs→H 手工={h_mass/z:.6f} vs 脚本={pi['crs_dir']['H']:.6f}; "
      f"π_had(h) 手工={inv_had['h']/zh:.6f} vs 脚本={pi['had']['h']:.6f}; "
      f"Δ_H={pi['crs_dir']['H']-pi['had']['h']:+.6f}")

# 探针3：U1 单场手工复算（s01s00=1:0，B=600）
from e45_step2_u1 import BASKET, CELL_NAME, replay_pair, basket_stakes
r2 = next(x for x in recs if x["score"] == (1, 0) and x["had"] and x["ttg"] and x["crs"] and x["single"].get("HAD") == 1)
d, b = BASKET["s01s00"]
od, ot = r2["had"]["h"], r2["ttg"]["s1"]
st = basket_stakes([od, ot], 600)
prize = st[0]*od + st[1]*ot   # 1:0 → H 命中 + band1 命中（两腿全中）
exp_net = L.net_after_ticket_tax(prize, 600)
exp_net_d = L.net_after_ticket_tax(600*r2["crs"]["s01s00"], 600)
got = replay_pair(r2["had"], r2["ttg"], r2["crs"], (1,0), "s01s00", 600)
print(f"探针3 sid={r2['sid']} 1:0格: 手工 net_basket={exp_net:.2f} vs {got['net_basket']:.2f}; "
      f"手工 net_direct={exp_net_d:.2f} vs {got['net_direct']:.2f}; Δ={got['net_basket']-got['net_direct']:+.2f}")

# 探针4：hhad 方向惯例核验（goalLine=-1 时 hhad h 赔率应显著高于 had h 赔率）
diffs = []
for x in recs[:20000]:
    if x["hhad"] and x["hhad_line"] is not None and abs(x["hhad_line"] + 1.0) < 1e-9 and x["had"]:
        diffs.append(x["hhad"]["h"] - x["had"]["h"])
print(f"探针4 goalLine=-1 场 hhad(h)−had(h) 均值={np.mean(diffs):+.3f}（n={len(diffs)}；"
      f"正=让球后主胜赔率更高，惯例 sign(hg−ag+goalLine) 成立的间接佐证）")

# 探针5：U2 带边际 7+ 含尾格后 Σband=1 内检（逐场断言抽样）
rng = np.random.default_rng(45)
sample = rng.choice(len(recs), 2000, replace=False)
bad = 0
for i in sample:
    x = recs[i]
    if not x["crs"]:
        continue
    pi2 = L.pi_faces(x["had"], x["ttg"], x["crs"])
    if pi2 is None or pi2["crs_band"] is None:
        continue
    if abs(sum(pi2["crs_band"].values()) - 1.0) > 1e-12 or abs(sum(pi2["crs_dir"].values()) - 1.0) > 1e-12:
        bad += 1
print(f"探针5 crs 带/向边际 Σ=1 抽检违例 {bad}（抽样内全玩法场）")
