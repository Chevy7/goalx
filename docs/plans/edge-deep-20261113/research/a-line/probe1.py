#!/usr/bin/env python3
"""E-45 A 线 probe1：bronze 键形/覆盖/singleList/结算位探查（只读）。"""
import gzip, json
from collections import Counter

BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"

n_lines = 0
sids = set()
cancel = 0
list_keys = Counter()
crs_key_shapes = Counter()
ttg_key_shapes = Counter()
had_key_shapes = Counter()
single_poolcodes = Counter()
score_present = 0
date_range = [None, None]
play_present = Counter()
league_names = Counter()
dup_sid = Counter()

# 取前 3000 行详细探查键形；全文件只做计数级扫描（sid 去重/取消）
with gzip.open(BRONZE, "rt") as f:
    for i, line in enumerate(f):
        r = json.loads(line)
        n_lines += 1
        sid = r["sid"]
        if sid in sids:
            dup_sid[sid] += 1
        sids.add(sid)
        p = r["payload"]
        if p.get("isCancel"):
            cancel += 1
            continue
        oh = p.get("oddsHistory") or {}
        for k in oh:
            list_keys[k] += 1
        if i < 3000:
            for row in oh.get("crsList") or []:
                for key in row:
                    if key.startswith("s"):
                        crs_key_shapes[key] += 1
            for row in oh.get("ttgList") or []:
                for key in row:
                    if key.startswith("s") and key not in ("singleList",):
                        ttg_key_shapes[key] += 1
            for row in oh.get("hadList") or []:
                for key in row:
                    had_key_shapes[key] += 1
            for e in oh.get("singleList") or []:
                single_poolcodes[(e.get("poolCode"), e.get("single"))] += 1
            ln = oh.get("leagueAllName") or ""
            league_names[ln] += 1
        if p.get("sectionsNo999"):
            score_present += 1
        for play in ("hadList", "hhadList", "ttgList", "crsList", "hafuList"):
            if oh.get(play):
                play_present[play] += 1
        d = (oh.get("hadList") or [{}])[-1].get("updateDate") if oh.get("hadList") else None
        if d:
            if date_range[0] is None or d < date_range[0]:
                date_range[0] = d
            if date_range[1] is None or d > date_range[1]:
                date_range[1] = d

print(f"lines={n_lines} unique_sids={len(sids)} cancel={cancel} dup_sid_rows={sum(dup_sid.values())}")
print(f"had close date range: {date_range}")
print("oddsHistory keys:", dict(list_keys.most_common(20)))
print("play presence:", dict(play_present))
print(f"sectionsNo999 present: {score_present}")
print("\n-- crs row keys (first 3000 lines) --")
print(sorted(crs_key_shapes))
print("\n-- ttg row keys --")
print(sorted(ttg_key_shapes))
print("\n-- had row keys --")
print(sorted(had_key_shapes))
print("\n-- singleList (poolCode, single) --")
print(dict(single_poolcodes))
print("\n-- top league names (first 3000) --")
for ln, c in league_names.most_common(15):
    print(f"  {ln!r}: {c}")
