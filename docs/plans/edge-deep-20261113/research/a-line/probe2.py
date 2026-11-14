#!/usr/bin/env python3
"""E-45 probe2：f 键值语义 + era/season 分布 + corpus U3 面（只读）。"""
import gzip, json
from collections import Counter

BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"

f_vals = Counter()
f_ttg_vals = Counter()
update_time_sample = None
multi_quote = 0
n_rows = 0
single_had_by_year = Counter()
single_ttg_by_year = Counter()
league_major = Counter()

with gzip.open(BRONZE, "rt") as f:
    for line in f:
        r = json.loads(line)
        p = r["payload"]
        if p.get("isCancel"):
            continue
        oh = p.get("oddsHistory") or {}
        n_rows += 1
        hl = oh.get("hadList") or []
        if not hl:
            continue
        last = hl[-1]
        year = str(last.get("updateDate") or "")[:4]
        sg = {e.get("poolCode"): e.get("single") for e in oh.get("singleList") or []}
        single_had_by_year[(year, sg.get("HAD"))] += 1
        single_ttg_by_year[(year, sg.get("TTG"))] += 1
        if len(hl) > 1:
            multi_quote += 1
        if update_time_sample is None and hl:
            update_time_sample = {k: last.get(k) for k in last}
        for row in oh.get("crsList") or []:
            for k, v in row.items():
                if k.endswith("f") and k != "goalLine":
                    f_vals[repr(v)] += 1
            break
        for row in oh.get("ttgList") or []:
            for k, v in row.items():
                if k in ("s0f", "s1f", "s2f"):
                    f_ttg_vals[repr(v)] += 1
            break
        ln = oh.get("leagueAllName") or ""
        if ln in ("世界杯", "欧洲杯", "美洲杯", "亚洲杯", "非洲杯"):
            league_major[ln] += 1

print("crs f-键值分布:", dict(f_vals.most_common(8)))
print("ttg f-键值分布:", dict(f_ttg_vals.most_common(8)))
print("had 末笔样例:", update_time_sample)
print(f"多笔 had 场次: {multi_quote}/{n_rows}")
print("HAD single=1 占比按年:")
for y in sorted({y for y, _ in single_had_by_year}):
    n0 = single_had_by_year.get((y, 0), 0) + single_had_by_year.get((y, None), 0)
    n1 = single_had_by_year[(y, 1)]
    nt = single_ttg_by_year.get((y, 1), 0)
    nttot = sum(v for (yy, _), v in single_ttg_by_year.items() if yy == y)
    print(f"  {y}: HAD single=1 {n1}/{n0+n1} ({100*n1/(n0+n1):.1f}%) | TTG single=1 {nt}/{nttot}")
print("大赛联赛场次（JC 面全部行数口径）:", dict(league_major))
