"""校验：N（现行名字规则离线重建）对齐离线复算报告的数字；T1/T2 分布。"""

import math
from collections import Counter

import pyarrow.parquet as pq

tbl = pq.read_table("/tmp/goalx-ticket01/out/census_features.parquet").to_pylist()

print("== N 重建 vs 报告 ==")
c = Counter((r["v6_swap"], r["n_name"]) for r in tbl)
for k, n in sorted(c.items(), key=lambda kv: (kv[0][0], kv[0][1])):
    print(k, n)
print("v6_swap total:", sum(1 for r in tbl if r["v6_swap"]))
print("n_name unknown total:", sum(1 for r in tbl if r["n_name"] == "unknown"))
six = [r for r in tbl if r["v6_swap"] and r["n_name"] == "same"]
print("v6_swap & N=same:", [(r["jc_match_id"], r["league_jc"], r["home_jc"], r["away_jc"], r["score_rel"], r["strict"], r["tier"]) for r in six])
print("unknown rows sample:", [(r["jc_match_id"], r["league_jc"], r["home_jc"], r["away_jc"], r["home_srct"], r["away_srct"], r["tier"]) for r in tbl if r["n_name"] == "unknown"][:25])

print("== 覆盖 ==")
cov = [r for r in tbl if r["has_srct_1x2"]]
print("has_srct_1x2:", len(cov), "with JC HAD:", sum(1 for r in cov if r["n_had"] > 0))
print("by competition:", Counter(r["srct_comp"] for r in cov).most_common())
print("== T1 ==")
print(Counter(r["t1"] for r in cov))
print("== T1 x lit names ==")
print(Counter((r["t1"], r["lit"]) for r in cov).most_common())
print("== T1 x n_name ==")
print(Counter((r["t1"], r["n_name"]) for r in cov).most_common())
print("== T1 x v6_swap ==")
print(Counter((r["t1"], r["v6_swap"]) for r in cov).most_common())
print("== covered rows with v6_swap:", [(r["jc_match_id"], r["league_jc"], r["home_jc"], r["away_jc"], r["home_srct"], r["away_srct"], r["lit"], r["n_name"], r["t1"], r["score_rel"], r["jc_score"], r["tier"]) for r in cov if r["v6_swap"]][:40])
