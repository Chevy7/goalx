"""T2 标定：在 T1=forward 的干净总体上看 e_f/e_r 的分布，并看压缩偏差。"""

import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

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


rows = [dec(r) for r in tbl]
cov = [r for r in rows if r["has_srct_1x2"] and r["sJC_close"] is not None]
print("covered with JC HAD closing & sT:", len(cov), "with sT_closing:", sum(1 for r in cov if r["sT_closing"] is not None))


def q(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 4) for p in ps]


PS = [0.001, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.999]
clean = [r for r in cov if r["t1"] in ("forward", "forward_conflict") and r["sT_closing"] is not None and r["n_books_closing"] >= 10]
print("clean forward (T1):", len(clean))
ef = [abs(r["sJC_close"] - r["sT_closing"]) for r in clean]
er = [abs(r["sJC_close"] + r["sT_closing"]) for r in clean]
print("e_f quantiles:", q(ef, PS))
print("e_r quantiles:", q(er, PS))
# 分层：|sT| 越大压缩偏差越大？
bins = defaultdict(list)
for r in clean:
    x = abs(r["sT_closing"])
    b = 0 if x < 0.15 else 1 if x < 0.35 else 2 if x < 0.7 else 3 if x < 1.2 else 4 if x < 2.0 else 5
    bins[b].append(r)
for b in sorted(bins):
    rs = bins[b]
    d = [r["sJC_close"] - r["sT_closing"] for r in rs]
    ratio = [r["sJC_close"] / r["sT_closing"] for r in rs if abs(r["sT_closing"]) > 0.05]
    print(f"|sT| bin {b}: n={len(rs)} d=q{q(d, [0.001, 0.01, 0.05, 0.5, 0.95, 0.99, 0.999])} ratio med={statistics.median(ratio) if ratio else None:.3f} ratio q=[{q(ratio, [0.01, 0.99])}]")
# 判别力：按 e_f<=t_lo & e_r>=t_hi
for t_lo, t_hi in ((0.08, 0.16), (0.10, 0.20), (0.12, 0.24), (0.15, 0.30), (0.10, 0.15), (0.15, 0.20), (0.06, 0.12), (0.05, 0.10)):
    c = Counter()
    for r in clean:
        a, b = abs(r["sJC_close"] - r["sT_closing"]), abs(r["sJC_close"] + r["sT_closing"])
        c["forward" if (a <= t_lo and b >= t_hi) else "reverse" if (b <= t_lo and a >= t_hi) else "neither" if (a >= t_hi and b >= t_hi) else "undec"] += 1
    print(f"t_lo={t_lo} t_hi={t_hi}:", dict(c))
