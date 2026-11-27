"""在售面收尾：精确计数（按组 × 比分对称性）+ 落 CSV。"""

import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict

import pyarrow.parquet as pq

tbl = pq.read_table("/tmp/goalx-ticket01/out/live_rows.parquet")
live = []
for r in tbl.to_pylist():
    d = {}
    for k, v in r.items():
        if isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except Exception:  # noqa: BLE001
                d[k] = v
        else:
            d[k] = v
    live.append(d)
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
pool = defaultdict(set)
for r in con.execute("SELECT source_match_id mid, home_team, away_team FROM pool_matches WHERE source_match_id IS NOT NULL"):
    pool[str(r["mid"])].add((r["home_team"], r["away_team"]))
con.close()


def norm(s):
    return re.sub(r"[\s·\-\.()（）]", "", s or "")


def name_rel(h, a, hj, aj):
    hp, ap, hjn, ajn = norm(h), norm(a), norm(hj), norm(aj)
    if not (hp and ap and hjn and ajn):
        return "other"

    def hit(x, y):
        return x == y or (len(x) >= 2 and x in y) or (len(y) >= 2 and y in x)

    same = hit(hp, hjn) and hit(ap, ajn)
    rev = hit(hp, ajn) and hit(ap, hjn)
    if same and rev:
        return "ambiguous"
    return "same" if same else "reversed" if rev else "other"


CUPS = {"欧国联", "国际赛", "亚冠精英", "亚冠乙", "亚运女足", "亚运男足", "日联赛杯", "英联赛杯", "解放者杯", "德国杯", "巴西杯", "荷兰杯", "英锦标赛", "欧协联"}
c = Counter()
for r in live:
    if r["jc_mid"] in pool and len(pool[r["jc_mid"]]) == 1:
        h, a = next(iter(pool[r["jc_mid"]]))
        r["t4"] = name_rel(h, a, r["fx_home"], r["fx_away"])
        r["t4_names"] = [h, a]
    else:
        r["t4"] = "no_pool"
    r["grp"] = "杯赛/国家队" if r["competition"] in CUPS else "联赛"
    u = r.get("uni")
    r["uni_sym"] = (u[0] == u[1]) if u else None
    if u and r["uni_vs_dres"] == "equal":
        c[(r["grp"], "完场·非对称相符" if not r["uni_sym"] else "完场·对称相符")] += 1
    elif r["uni_vs_dres"] == "mirror":
        c[(r["grp"], "完场·镜像")] += 1
    elif r["uni_vs_dres"] == "diff":
        c[(r["grp"], "完场·不符")] += 1
    elif u:
        c[(r["grp"], "仅uniform有比分")] += 1
    else:
        c[(r["grp"], "未完场/无比分")] += 1
for k in sorted(c):
    print("  ", k, c[k])
cols = ["jc_mid", "fixture_id", "code", "competition", "grp", "kickoff_utc", "fx_home", "fx_away", "sid", "n_vs_srct", "srct_home", "srct_away",
        "sp_src", "sp_close", "t2", "t2_e", "t2_n", "t3", "t3_open", "ah_open", "psharp", "psharp_e", "psharp_n", "t4", "t4_names",
        "uni", "dres", "uni_vs_dres", "uni_sym", "uni_vs_srct", "jc_bronze_score"]
live.sort(key=lambda r: (r["grp"] != "杯赛/国家队", r["kickoff_utc"] or ""))
with open("/tmp/goalx-ticket01/live_on_sale_check.csv", "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.writer(fh)
    w.writerow(cols)
    for r in live:
        w.writerow([json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), (list, dict)) else r.get(k) for k in cols])
print("live rows:", len(live), "written live_on_sale_check.csv")
