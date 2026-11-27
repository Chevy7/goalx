"""T2 噪声归因：残差 sJC−sT 与「竞彩末笔距开球的时间差」的关系。"""

import json
import sys
from collections import defaultdict

import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_jc  # noqa: E402

tbl = pq.read_table("/tmp/goalx-ticket01/out/census_features.parquet").to_pylist()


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


rows = {dec(r)["jc_match_id"]: dec(r) for r in tbl}
jc = load_jc()
books = load_books()


def q(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 3) for p in ps]


PS = [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]
gaps = defaultdict(list)
bad = 0
for mid, r in rows.items():
    if not (r["has_srct_1x2"] and r["sJC_close"] is not None and r["sT_closing"] is not None and r["t1"] in ("forward", "forward_conflict")):
        continue
    t_c = jc[mid]["had_t"][-1][0]
    ko = books[r["sid"]][0]["kickoff"]
    if ko is None:
        bad += 1
        continue
    gap_h = (ko - t_c).total_seconds() / 3600
    d = r["sJC_close"] - r["sT_closing"]
    b = 0 if gap_h < 3 else 1 if gap_h < 12 else 2 if gap_h < 30 else 3 if gap_h < 72 else 4 if gap_h < 24 * 10 else 5
    gaps[b].append((d, r, gap_h))
print("kickoff None:", bad)
for b in sorted(gaps):
    ds = [x[0] for x in gaps[b]]
    print(f"gap bin {b}: n={len(ds)} d quantiles (1,5,25,50,75,95,99)={q(ds, PS)} |d|>0.3: {sum(1 for x in ds if abs(x) > 0.3)} ({sum(1 for x in ds if abs(x) > 0.3) / len(ds):.3%}) |d|>0.5: {sum(1 for x in ds if abs(x) > 0.5)}")
# 逐书：同一书上 s_b（书）vs s_JC 的差，看是否「书中位」本身离散
ex = sorted(gaps[0], key=lambda x: -abs(x[0]))[:8]
for d, r, g in ex:
    print("  big-residual example:", r["jc_match_id"], r["league_jc"], r["home_jc"], r["away_jc"], "jc", r["jc_had_close"], "sJC", round(r["sJC_close"], 3), "sT", round(r["sT_closing"], 3), "n_books", r["n_books_closing"], "gap_h", round(g, 1))
    for b in books[r["sid"]]:
        if b["book"] in ("srct:1x2:281", "srct:1x2:115", "srct:1x2:82", "srct:1x2:545", "srct:1x2:177", "srct:1x2:80", "srct:1x2:1129", "srct:1x2:16", "srct:1x2:18"):
            print("      ", b["book"], "close", b["closing"] and tuple(round(x, 2) for x in b["closing"][:3]), "open", b["opening"] and tuple(round(x, 2) for x in b["opening"][:3]))
