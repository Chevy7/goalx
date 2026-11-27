"""收尾核对：不可比 57 行的票面状态；T1 conflict/nomatch 行的势均力敌程度；覆盖内各赛事 F 分布；隐藏规模估计。"""

import json
import math
from collections import Counter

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
nc = [r for r in cov if r["F"] == "not_comparable"]
print("not_comparable:", len(nc), "jc_score:", dict(Counter(r["jc_score"] for r in nc)), "tier:", dict(Counter(r["tier"] for r in nc)), "gap days min/max:", min(r["F_gap_days"] for r in nc), max(r["F_gap_days"] for r in nc))
for name in ("conflict", "nomatch", "symmetric", "no_lo"):
    rs = [r for r in cov if r["t1"] == name]
    if rs and rs[0]["jc_had_close"]:
        s = [abs(math.log((1 / r["jc_had_close"][2]) / (1 / r["jc_had_close"][0]))) for r in rs if r["jc_had_close"]]
        print(f"T1={name}: n={len(rs)} |ln(h/a)| max={max(s):.3f} median={sorted(s)[len(s)//2]:.3f}  F:", dict(Counter(r['F'] for r in rs)))
print("covered by competition × F:")
comps = sorted({r["srct_comp"] for r in cov})
print("comp, total, forward, undecidable, inconclusive, not_comparable, no_had_rows")
for c in comps:
    rs = [r for r in cov if r["srct_comp"] == c]
    print("  ", c, len(rs), sum(1 for r in rs if r["F"] == "forward"), sum(1 for r in rs if r["F"] == "undecidable"), sum(1 for r in rs if r["F"] == "inconclusive"), sum(1 for r in rs if r["F"] == "not_comparable"), sum(1 for r in rs if r["n_had"] == 0))
print("v6_swap in covered:", sum(1 for r in cov if r["v6_swap"]), "| score mirror in covered:", sum(1 for r in cov if r["score_rel"] == "mirror"), "| n_name reversed in covered:", sum(1 for r in cov if r["n_name"] == "reversed"))
print("score_check mismatch in covered:", [(r["jc_match_id"], r["jc_score"], r["srct_hg"], r["srct_ag"], r["F"]) for r in cov if r["score_check"] == "mismatch"])
# 覆盖内 unresolved 的明细汇总
un = [r for r in cov if r["F"] in ("undecidable", "inconclusive")]
print("covered unresolved:", len(un), "score:", dict(Counter((r["score_rel"], r["score_sym"]) for r in un)))
# 隐藏规模估计
import re, sqlite3
from collections import defaultdict
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
pool = defaultdict(set)
for mid, h, a in con.execute("SELECT source_match_id, home_team, away_team FROM pool_matches WHERE source_match_id IS NOT NULL"):
    pool[str(mid)].add((h, a))
con.close()
def norm(s): return re.sub(r"[\s·\-\.()（）]", "", s or "")
def name_rel(h, a, hj, aj):
    hp, ap, hjn, ajn = norm(h), norm(a), norm(hj), norm(aj)
    hit = lambda x, y: x == y or (len(x) >= 2 and x in y) or (len(y) >= 2 and y in x)
    same, rev = hit(hp, hjn) and hit(ap, ajn), hit(hp, ajn) and hit(ap, hjn)
    if same and rev: return "ambiguous"
    return "same" if same else "reversed" if rev else "other"
def t4(r):
    m = pool.get(r["jc_match_id"])
    return name_rel(*next(iter(m)), r["home_jc"], r["away_jc"]) if m and len(m) == 1 else "no_pool"
def informative(r):
    if r["F"] in ("forward", "reverse"): return True
    if r["score_check"] in ("ok", "mismatch") and r["score_rel"] in ("equal", "mirror") and not r["score_sym"]: return True
    if t4(r) in ("same", "reversed"): return True
    return False
same_rows = [r for r in rows if r["n_name"] == "same"]
det = [r for r in same_rows if r["score_rel"] == "mirror" and r["score_check"] in ("ok", "mismatch") and not r["score_sym"] and r["F"] != "forward"]
inf = [r for r in same_rows if informative(r)]
hidden = [r for r in same_rows if not informative(r)]
print(f"N=same rows={len(same_rows)} 可测={len(inf)} 不可测={len(hidden)} 检出(镜像非对称,含改判)={len(det)}")
print("不可测 按联赛组:", dict(Counter(('国家队/洲际' if r['league_jc'] in {'日天皇杯','亚洲杯','奥运女足','奥运男足','世预赛','德超杯','意超杯','亚运女足','亚运男足','世界杯','世界杯20','女世界杯','欧洲杯','欧国联','欧预赛','亚预赛','非预赛','美洲杯','非洲杯','金杯赛','东南亚锦','东亚锦','女东亚锦','女亚洲杯','女欧洲杯','联合会杯','俱世界杯','国冠杯','俱乐部赛','国际赛','中国杯','麒麟杯','中美洲杯','波罗杯','智利甲级联赛附加赛','Copa America Qualification','Concacaf Nations League','Play-offs 1/2','杯赛','J.League Asia Challenge'} else '联赛/其它') for r in hidden)))
# 按联赛加权估计
by_lg_inf, by_lg_hid, by_lg_det = Counter(), Counter(), Counter()
for r in inf: by_lg_inf[r["league_jc"]] += 1
for r in hidden: by_lg_hid[r["league_jc"]] += 1
for r in det:
    if r["jc_match_id"] != "83544": by_lg_det[r["league_jc"]] += 1
est = sum(by_lg_hid[l] * by_lg_det[l] / by_lg_inf[l] for l in by_lg_hid)
print(f"按联赛加权隐藏估计={est:.2f}; 池化估计={len(hidden) * (len([r for r in det if r['jc_match_id'] != '83544']) / len(inf)):.2f}")
