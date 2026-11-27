"""T2 标定 v2：as-of（竞彩末笔时刻）+ 新鲜度感知的书商共识；比较三种共识的离散度与判别产出。"""

import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import timedelta

import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_jc, norm  # noqa: E402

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


rows = [dec(r) for r in tbl]
by = {r["jc_match_id"]: r for r in rows}
jc = load_jc()
books = load_books()

asof = defaultdict(list)
for r in pq.read_table("/tmp/goalx-ticket01/out/srct_asof_close.parquet").to_pylist():
    q = r["q"]
    if q["odds_home"] is None:
        continue
    age = (r["q"]["published_at"] and None)
    asof[r["sid"]].append({"book": r["bookmaker_id"], "t": (float(q["odds_home"]), float(q["odds_draw"]), float(q["odds_away"])), "p": q["published_at"], "t_c": None})


def med(xs):
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return statistics.median(xs) if xs else None


def consensus(booklist, key_age, max_age_h=None, k=None):
    ps = []
    items = []
    for b in booklist:
        age = key_age(b)
        if age is None:
            continue
        items.append((age, b))
    if max_age_h is not None:
        items = [x for x in items if x[0] <= max_age_h]
    if k is not None:
        items = sorted(items, key=lambda x: x[0])[:k]
    for _, b in items:
        ps.append(norm(*b["t"]))
    if len(ps) < 3:
        return None, len(ps)
    ph, pd, pa_ = med([p[0] for p in ps]), med([p[1] for p in ps]), med([p[2] for p in ps])
    s = ph + pd + pa_
    return (math.log(ph / pa_), (ph / s, pd / s, pa_ / s)), len(ps)


def q(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 3) for p in ps]


PS = [0.001, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.999]
res = defaultdict(list)
dec_yield = defaultdict(Counter)
detail = {}
for mid, r in by.items():
    if not (r["has_srct_1x2"] and r["sJC_close"] is not None):
        continue
    sid = r["sid"]
    t_c = jc[mid]["had_t"][-1][0]
    ko = books[sid][0]["kickoff"]
    asof_items = []
    for x in asof.get(sid, []):
        age = (t_c - x["p"]).total_seconds() / 3600
        asof_items.append({"t": x["t"], "age": age})
    close_items = []
    for b in books[sid]:
        if b["book"].endswith(":1129"):
            continue
        t = b["closing"] or b["last_seen"]
        if not t:
            continue
        age = (ko - t[3]).total_seconds() / 3600
        close_items.append({"t": t[:3], "age": age, "age_c": (t_c - t[3]).total_seconds() / 3600})
    variants = {
        "A_asof_all": consensus(asof_items, lambda b: b["age"]),
        "B_asof_fresh12": consensus(asof_items, lambda b: b["age"], max_age_h=48, k=12),
        "C_close_all": consensus(close_items, lambda b: b["age"]),
        "D_close_fresh3h": consensus(close_items, lambda b: b["age"], max_age_h=3),
        "E_close_atc_fresh6h": consensus(close_items, lambda b: b["age_c"], max_age_h=6),
    }
    clean = r["t1"] in ("forward", "forward_conflict")
    out = {}
    for name, (c, n) in variants.items():
        if c is None:
            out[name] = None
            continue
        sT = c[0]
        d = r["sJC_close"] - sT
        out[name] = (round(sT, 4), round(d, 4), n)
        if clean:
            res[name].append(abs(d))
            a_, b_ = abs(d), abs(r["sJC_close"] + sT)
            key = "forward" if (a_ <= 0.12 and b_ >= 0.24) else "reverse" if (b_ <= 0.12 and a_ >= 0.24) else "neither" if (a_ >= 0.24 and b_ >= 0.24) else "undec"
            dec_yield[name][key] += 1
    detail[mid] = out
for name in variants:
    xs = res[name]
    print(f"{name}: n={len(xs)} |d| q(0.1,1,5,25,50,75,95,99,99.9)={q(xs, PS)}  yield(t_lo=.12,t_hi=.24)={dict(dec_yield[name])}")
import pickle  # noqa: E402

pickle.dump(detail, open("/tmp/goalx-ticket01/out/t2_detail.pkl", "wb"))
