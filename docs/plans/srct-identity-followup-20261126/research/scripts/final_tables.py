"""汇总：研究面全量按「可核性」分类（源T 赔率对齐 / 足彩名单序 / 非对称比分），出 CSV 三份 + 汇总表。"""

import csv
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict

import pyarrow.parquet as pq

OUT = "/tmp/goalx-ticket01"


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


rows = [dec(r) for r in pq.read_table(f"{OUT}/out/census_rows_real.parquet").to_pylist()]
by_mid = {r["jc_match_id"]: r for r in rows}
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


def settled(r):
    return r["score_check"] in ("ok", "mismatch") and r["score_rel"] in ("equal", "mirror")


for r in rows:
    mid = r["jc_match_id"]
    r["t4"] = "no_pool"
    r["t4_names"] = None
    if mid in pool and len(pool[mid]) == 1:
        h, a = next(iter(pool[mid]))
        r["t4"] = name_rel(h, a, r["home_jc"], r["away_jc"])
        r["t4_names"] = [h, a]


def classify(r):
    """帧相对源T 的方向结论 + 依据。"""
    n, f = r["n_name"], r["F"]
    sym = r["score_sym"]
    rel = r["score_rel"]
    st = settled(r)
    if f == "forward":
        return ("正向", "源T赔率对齐")
    if f == "reverse":
        return ("反向", "源T赔率对齐")
    if n == "reversed":
        if r["t4"] == "reversed":
            return ("待核", "名字反向但足彩名单序与SP名字相反")
        if st and rel == "mirror" and not sym:
            return ("反向(名字反向·比分自洽)", "名字规则+比分")
        return ("反向(名字规则)", "名字规则")
    if r["t4"] == "reversed":
        return ("反向(帧反转·名字字段反)", "足彩名单序")
    if st and rel == "mirror" and not sym:
        return ("反向或改判(比分镜像)", "比分镜像")
    if st and rel == "equal" and not sym:
        return ("正向", "非对称比分相符")
    if n == "same" and r["t4"] == "same":
        return ("正向", "足彩名单序=SP名字(比分不可测)")
    return ("未核", "比分对称或无比分，且无赔率/名单旁证")


for r in rows:
    r["cls"], r["cls_by"] = classify(r)

print("== 研究面已链行 依据分类 ==")
c = Counter((r["cls"], r["cls_by"]) for r in rows)
for k, n in sorted(c.items(), key=lambda kv: -kv[1]):
    print("  ", k, n)
print("total:", len(rows))

CUPS = {"日天皇杯", "亚洲杯", "奥运女足", "奥运男足", "世预赛", "德超杯", "意超杯", "亚运女足", "亚运男足", "世界杯", "世界杯20",
        "女世界杯", "欧洲杯", "欧国联", "欧预赛", "亚预赛", "非预赛", "美洲杯", "非洲杯", "金杯赛", "东南亚锦", "东亚锦", "女东亚锦",
        "女亚洲杯", "女欧洲杯", "联合会杯", "俱世界杯", "国冠杯", "俱乐部赛", "国际赛", "中国杯", "麒麟杯", "中美洲杯", "波罗杯",
        "智利甲级联赛附加赛", "Copa America Qualification", "Concacaf Nations League", "Play-offs 1/2", "杯赛", "J.League Asia Challenge"}


def group(lg):
    if lg in CUPS:
        return "国家队/洲际/中立场杯赛"
    if any(k in lg for k in ("杯", "超杯", "社区盾", "锦标赛", "Shield")) or lg in ("英联赛杯", "苏联赛杯", "葡联赛杯", "法联赛杯"):
        return "国内杯赛/超级杯"
    return "联赛/附"


print("== 未核 行按联赛组 ==")
for k, n in sorted(Counter((group(r["league_jc"]), r["cls"], r["n_name"], r["score_rel"], r["score_sym"]) for r in rows if r["cls"] == "未核").items()):
    print("  ", k, n)
print("== 未核 行 Top 联赛 ==")
for k, n in sorted(Counter(r["league_jc"] for r in rows if r["cls"] == "未核").items(), key=lambda kv: -kv[1])[:30]:
    print("  ", k, n)

# ---- CSV 1：疑似帧反向/需人工看的完整清单 ----
cols1 = ["jc_match_id", "cls", "cls_by", "league_jc", "season", "kickoff_date", "home_jc", "away_jc", "home_srct", "away_srct", "n_name", "lit",
         "t4", "t4_names", "jc_score", "srct_hg", "srct_ag", "score_rel", "score_sym", "v6_swap", "score_check", "tier", "method", "strict",
         "jc_had_close", "jc_hhad_close", "has_srct_1x2", "F", "t1", "t2_close", "t3", "adjudication_id"]
cand = [r for r in rows if r["cls"].startswith("反向") or r["cls"] == "待核" or r["F"] in ("undecidable", "inconclusive") and r["score_sym"] is not False]
order = {"反向(帧反转·名字字段反)": 0, "反向或改判(比分镜像)": 1, "待核": 2, "反向(名字反向·比分自洽)": 3, "反向(名字规则)": 4}
cand.sort(key=lambda r: (order.get(r["cls"], 9), r["kickoff_date"] or ""))
with open(f"{OUT}/frame_reversed_candidates.csv", "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.writer(fh)
    w.writerow(cols1)
    for r in cand:
        w.writerow([json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), (list, dict)) else r.get(k) for k in cols1])
print("CSV1 frame_reversed_candidates.csv rows:", len(cand), dict(Counter(r["cls"] for r in cand)))

# ---- CSV 2：覆盖内逐行裁决 ----
cols2 = ["jc_match_id", "sid", "srct_comp", "league_jc", "season", "kickoff_date", "home_jc", "away_jc", "n_name", "v6_swap", "score_check", "jc_score",
         "srct_hg", "srct_ag", "score_rel", "score_sym", "tier", "method", "strict", "jc_had_close", "jc_hhad_close", "F", "F_by", "F_gap_days",
         "t1", "t1_votes", "t2_close", "t2_close_e", "t2_open", "t3", "ah_line", "cls", "cls_by"]
with open(f"{OUT}/census_covered_rows.csv", "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.writer(fh)
    w.writerow(cols2)
    for r in sorted([x for x in rows if x["has_srct_1x2"]], key=lambda x: (x["F"] != "forward", x["srct_comp"] or "", x["kickoff_date"] or "")):
        w.writerow([json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), (list, dict)) else r.get(k) for k in cols2])
print("CSV2 census_covered_rows.csv rows:", sum(1 for r in rows if r["has_srct_1x2"]))

# ---- CSV 3：未核（对称比分/无比分且无旁证）的未覆盖行——暴露面清单 ----
cols3 = ["jc_match_id", "sid", "league_jc", "season", "kickoff_date", "home_jc", "away_jc", "home_srct", "away_srct", "n_name", "lit", "t4",
         "jc_score", "srct_hg", "srct_ag", "score_rel", "score_sym", "score_check", "v6_swap", "tier", "method", "strict", "jc_had_close", "jc_hhad_close"]
un = [r for r in rows if r["cls"] == "未核"]
cup_first = sorted(un, key=lambda r: (0 if group(r["league_jc"]).startswith("国家队") else 1 if group(r["league_jc"]).startswith("国内杯") else 2, r["league_jc"], r["kickoff_date"] or ""))
with open(f"{OUT}/census_unverified_rows.csv", "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.writer(fh)
    w.writerow(cols3)
    for r in cup_first:
        w.writerow([json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), (list, dict)) else r.get(k) for k in cols3])
print("CSV3 census_unverified_rows.csv rows:", len(un), dict(Counter(group(r["league_jc"]) for r in un)))
