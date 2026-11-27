"""在售面 T4：fixtures 主客（来自竞彩在售名单）vs 足彩官方名单序（同 matchId）；并按组汇总完场镜像情况。"""

import json
import re
import sqlite3
from collections import Counter, defaultdict

import pyarrow.parquet as pq

rows = [json.loads(v) if isinstance(v, str) else v for v in []]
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


CUPS = {"欧国联", "国际赛", "亚冠精英", "亚冠乙", "亚运女足", "亚运男足", "日联赛杯", "英联赛杯", "解放者杯", "德国杯", "巴西杯", "荷兰杯", "英锦标赛"}
c = Counter()
for r in live:
    r["t4"] = "no_pool"
    if r["jc_mid"] in pool and len(pool[r["jc_mid"]]) == 1:
        h, a = next(iter(pool[r["jc_mid"]]))
        r["t4"] = name_rel(h, a, r["fx_home"], r["fx_away"])
    grp = "杯赛/国家队" if r["competition"] in CUPS else "联赛"
    r["grp"] = grp
    c[(grp, "n")] += 1
    c[(grp, "t4_" + r["t4"])] += 1
    c[(grp, "t2_" + r["t2"])] += 1
    c[(grp, "psharp_" + str(r["psharp"]))] += 1
    c[(grp, "t3open_" + r["t3_open"])] += 1
    if r["uni_vs_dres"] == "equal":
        c[(grp, "完场比分相符" + ("·对称" if r.get("uni_vs_dres_sym") else "·非对称"))] += 1
    elif r["uni_vs_dres"] == "mirror":
        c[(grp, "完场比分镜像" + ("·对称" if r.get("uni_vs_dres_sym") else "·非对称"))] += 1
    elif r["uni_vs_dres"] == "diff":
        c[(grp, "完场比分不符")] += 1
for k in sorted(c, key=lambda x: (x[0], x[1])):
    print("  ", k, c[k])
print("T4 reversed rows:", [(r["jc_mid"], r["competition"], r["fx_home"], r["fx_away"], pool[r["jc_mid"]]) for r in live if r["t4"] == "reversed"])
print("T4 by competition (pool-covered):", dict(Counter(r["competition"] for r in live if r["t4"] != "no_pool")))
