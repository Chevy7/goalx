"""一致性：以 T1（时间门精确转录比对）为金标准，看 T2/T3/T4 的吻合与产出。"""

import json
import re
import sqlite3
from collections import Counter, defaultdict

import pyarrow.parquet as pq


def dec(r):
    out = {}
    for k, v in r.items():
        if isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except Exception:  # noqa: BLE001
                out[k] = v
        else:
            out[k] = v
    return out


rows = [dec(r) for r in pq.read_table("/tmp/goalx-ticket01/out/census_rows_real.parquet").to_pylist()]
cov = [r for r in rows if r["has_srct_1x2"]]
gold = [r for r in cov if r["t1"] == "forward"]
print("gold (T1=forward):", len(gold))
print("  T2 close:", dict(Counter(r["t2_close"] for r in gold)))
print("  T3:", dict(Counter(r["t3"] for r in gold)))
print("  T4 (pool):", dict(Counter(r.get("t4") for r in gold)))
# 足彩 T4
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
pool = defaultdict(set)
for mid, h, a in con.execute("SELECT source_match_id, home_team, away_team FROM pool_matches WHERE source_match_id IS NOT NULL"):
    pool[str(mid)].add((h, a))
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


t4 = {}
for r in rows:
    m = pool.get(r["jc_match_id"])
    t4[r["jc_match_id"]] = name_rel(*next(iter(m)), r["home_jc"], r["away_jc"]) if m and len(m) == 1 else "no_pool"
print("T4 vs T1(forward gold):", dict(Counter(t4[r["jc_match_id"]] for r in gold)))
print("T4 vs F (all covered):", dict(Counter((t4[r["jc_match_id"]], r["F"]) for r in cov)))
print("T4 overall:", dict(Counter(t4.values())))
print("T4 x n_name (all):", dict(Counter((t4[r["jc_match_id"]], r["n_name"]) for r in rows)))
print("T4 x has_srct (all):", dict(Counter((t4[r["jc_match_id"]], r["has_srct_1x2"]) for r in rows)))
# 已知 17 行
KNOWN = ["1026098", "1023054", "1008208", "1008036", "1007360", "1007363", "1007289", "1001244", "116262", "96788", "86994",
         "1027133", "1026099", "1027027", "1024339", "1026306", "83544"]
by = {r["jc_match_id"]: r for r in rows}
print("== 已知 17 行 ==")
for m in KNOWN:
    r = by[m]
    print("  ", m, r["league_jc"], r["kickoff_date"], f"{r['home_jc']}-{r['away_jc']}", "| 源T", f"{r['home_srct']}-{r['away_srct']}", "| lit", r["lit"], "N", r["n_name"],
          "| 源T1x2", r["has_srct_1x2"], "F", r["F"], "| T4", t4[m], pool.get(m), "| jc", r["jc_score"], "srct", f"{r['srct_hg']}:{r['srct_ag']}", r["score_rel"], "sym", r["score_sym"],
          "| had", r["jc_had_close"], "hhad", r["jc_hhad_close"], "| tier", r["tier"], "strict", r["strict"])
