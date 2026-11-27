"""在售面收尾 v2：对无独立证据的场，用研究面已有的源T 链接（日页全赛事覆盖）补独立核对——
名字序 + uniform（竞彩帧）对源T goals。重写 live_on_sale_check.csv。"""

import csv
import json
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


census = {dec(r)["jc_match_id"]: dec(r) for r in pq.read_table("/tmp/goalx-ticket01/out/census_rows_real.parquet").to_pylist()}
rows = [dec(r) if not isinstance(r, dict) else r for r in []]
live = []
for r in pq.read_table("/tmp/goalx-ticket01/out/live_rows.parquet").to_pylist():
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
CUPS = {"欧国联", "国际赛", "亚冠精英", "亚冠乙", "亚运女足", "亚运男足", "日联赛杯", "英联赛杯", "解放者杯", "德国杯", "巴西杯", "荷兰杯", "英锦标赛", "欧协联"}
import re, sqlite3  # noqa: E402
from collections import defaultdict  # noqa: E402
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
dr = {str(r["fixture_id"]): dict(r) for r in con.execute("SELECT fixture_id, home_goals, away_goals, void, source FROM draw_results")}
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
    hit = lambda x, y: x == y or (len(x) >= 2 and x in y) or (len(y) >= 2 and y in x)
    same, rev = hit(hp, hjn) and hit(ap, ajn), hit(hp, ajn) and hit(ap, hjn)
    if same and rev:
        return "ambiguous"
    return "same" if same else "reversed" if rev else "other"


c = Counter()
out = []
for r in live:
    grp = "杯赛/国家队" if r["competition"] in CUPS else "联赛"
    fid = str(r["fixture_id"])
    uni = r.get("uni")
    d = dr.get(fid)
    indep_res = None
    res_src = None
    if uni and d and not d["void"] and d["source"] != "sporttery.cn":
        y = (d["home_goals"], d["away_goals"])
        indep_res = "相符" if tuple(uni) == y else "镜像" if tuple(uni) == (y[1], y[0]) else "不符"
        res_src = d["source"]
    if r["uni_vs_srct"] in ("equal", "mirror", "diff"):
        indep_res = {"equal": "相符", "mirror": "镜像", "diff": "不符"}[r["uni_vs_srct"]]
        res_src = "srct(run库链接)"
    # 研究面链接补核
    cr = census.get(r["jc_mid"])
    res_n = None
    if cr and cr["n_name"] in ("same", "reversed"):
        res_n = cr["n_name"]
        if uni and cr["srct_hg"] is not None:
            y = (cr["srct_hg"], cr["srct_ag"])
            rel2 = "相符" if tuple(uni) == y else "镜像" if tuple(uni) == (y[1], y[0]) else "不符"
            if indep_res is None:
                indep_res = rel2
                res_src = "源T日页(研究面链接)"
    t4 = "no_pool"
    if r["jc_mid"] in pool and len(pool[r["jc_mid"]]) == 1:
        t4 = name_rel(*next(iter(pool[r["jc_mid"]])), r["fx_home"], r["fx_away"])
    odds = "正向" if (r["t2"] == "forward" or r["psharp"] == "forward" or r["t3_open"] == "forward") else ("反向" if (r["t2"] == "reverse" or r["psharp"] == "reverse" or r["t3_open"] == "reverse") else None)
    nonsym = bool(uni) and uni[0] != uni[1]
    names_rev = (r["n_vs_srct"] == "reversed") or res_n == "reversed"
    bad = odds == "反向" or t4 == "reversed" or indep_res == "镜像" or names_rev
    verified = odds == "正向" or t4 == "same" or (indep_res == "相符" and nonsym)
    if bad:
        cls = "反向信号"
    elif verified:
        cls = "独立证据核为正向"
    elif indep_res == "相符":
        cls = "无独立证据·比分对称"
    elif uni is None:
        cls = "无独立证据·未完场/无比分"
    else:
        cls = "无独立证据·仅竞彩自家赛果"
    c[(grp, cls)] += 1
    if cls.startswith("无独立证据"):
        c[(grp, "未核·有研究面链接" if cr else "未核·无研究面链接", "名字序 " + str(res_n), "比分 " + str(indep_res), "对称" if not nonsym else "非对称")] += 1
    out.append({**r, "grp": grp, "indep_result": indep_res, "indep_result_src": res_src, "research_link_names": res_n, "t4": t4, "odds": odds, "verified": verified, "bad": bad, "cls": cls})
for k in sorted(c, key=str):
    print("  ", k, c[k])
cols = ["jc_mid", "fixture_id", "code", "competition", "grp", "kickoff_utc", "fx_home", "fx_away", "cls", "bad", "verified", "n_vs_srct", "research_link_names", "srct_home", "srct_away", "sp_close", "t2", "t2_e", "psharp", "psharp_e", "t3_open", "t4", "indep_result", "indep_result_src", "uni", "dres", "uni_vs_dres", "uni_vs_srct", "jc_bronze_score", "sid"]
out.sort(key=lambda r: (r["grp"] != "杯赛/国家队", not r["cls"].startswith("无独立证据"), r["kickoff_utc"] or ""))
with open("/tmp/goalx-ticket01/live_on_sale_check.csv", "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in out:
        w.writerow({k: (json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), (list, dict)) else r.get(k)) for k in cols})
print("bad rows:", [(r["jc_mid"], r["competition"], r["cls"]) for r in out if r["bad"]])
print("unverified comps:", dict(Counter(r["competition"] for r in out if r["cls"].startswith("无独立证据")).most_common()))
