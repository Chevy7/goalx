"""新线索：足彩（胜负彩/任九/进球）官方名单也按竞彩 matchId 列主客——与竞彩 SP 历史载荷的名字字段并排。

若「SP 载荷名字序 ≠ 足彩名单序」而赔率/赛果帧跟随足彩名单序，则这是竞彩自家的第三份转录，
可不依赖比分、不依赖源T 赔率地检出「名字字段与帧相反」的场次。先在研究面全量并排统计。
"""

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
by_mid = {r["jc_match_id"]: r for r in rows}
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
pool = defaultdict(list)
for r in con.execute("SELECT source_match_id mid, league, kickoff_utc, home_team, away_team, euro_odds_h, euro_odds_d, euro_odds_a, pool_period_id, match_seq FROM pool_matches WHERE source_match_id IS NOT NULL"):
    pool[str(r["mid"])].append(dict(r))
con.close()
print("pool matchIds:", len(pool), "of which in research linked face:", sum(1 for m in pool if m in by_mid))


def norm(s):
    return re.sub(r"[\s·\-\.()（）]", "", s or "")


def name_rel(a_pool, b_pool, a_jc, b_jc):
    """足彩名单 (a,b) vs 竞彩 SP 载荷名字 (a,b)：same / reversed / other。"""
    ap, bp, aj, bj = norm(a_pool), norm(b_pool), norm(a_jc), norm(b_jc)
    if not (ap and bp and aj and bj):
        return "other"

    def hit(x, y):
        return x == y or (len(x) >= 2 and x in y) or (len(y) >= 2 and y in x)

    same = hit(ap, aj) and hit(bp, bj)
    rev = hit(ap, bj) and hit(bp, aj)
    if same and rev:
        return "ambiguous"
    return "same" if same else "reversed" if rev else "other"


stat = Counter()
detail = []
pool_order_flip = 0
for mid, lst in pool.items():
    if mid not in by_mid:
        continue
    orders = {(x["home_team"], x["away_team"]) for x in lst}
    if len(orders) > 1:
        pool_order_flip += 1
    h, a = sorted(orders)[0]
    r = by_mid[mid]
    rel = name_rel(h, a, r["home_jc"], r["away_jc"])
    stat[rel] += 1
    if rel in ("reversed", "ambiguous"):
        detail.append((mid, r["league_jc"], r["season"], r["kickoff_date"], r["home_jc"], r["away_jc"], "|", h, a, "| 源T", r["home_srct"], r["away_srct"], "| n_name", r["n_name"], "score_rel", r["score_rel"], "jc", r["jc_score"], "v6_swap", r["v6_swap"], "F", r["F"], "odds_cov", r["has_srct_1x2"], "hhad", r["jc_hhad_close"], "had", r["jc_had_close"]))
print("pool order flips across periods:", pool_order_flip)
print("SP 载荷名字 vs 足彩名单序（研究面已链行）:", dict(stat))
print("== reversed / ambiguous 明细 ==")
for d in sorted(detail, key=lambda x: x[3]):
    print("  ", d)
# 交叉：same 的行里按 N / 比分
c2 = Counter()
for mid, lst in pool.items():
    r = by_mid.get(mid)
    if not r:
        continue
    orders = {(x["home_team"], x["away_team"]) for x in lst}
    h, a = sorted(orders)[0]
    rel = name_rel(h, a, r["home_jc"], r["away_jc"])
    c2[(rel, r["n_name"], r["score_rel"], r["score_sym"])] += 1
print("== (名单关系, 名字方向N, 比分关系, 对称) ==")
for k, n in sorted(c2.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]), str(kv[0][3]))):
    print("  ", k, n)
