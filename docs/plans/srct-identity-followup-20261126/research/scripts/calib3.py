"""T2 标定 v3：拟合竞彩赔付曲线 g(sT)→sJC（干净正向总体），看残差收缩与判别产出。"""

import json
import math
import pickle
import statistics
import sys
from collections import Counter, defaultdict

import pyarrow.parquet as pq

detail = pickle.load(open("/tmp/goalx-ticket01/out/t2_detail.pkl", "rb"))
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
clean = []
for mid, d in detail.items():
    r = rows[mid]
    if r["t1"] in ("forward", "forward_conflict") and d.get("A_asof_all"):
        clean.append((d["A_asof_all"][0], r["sJC_close"], mid))
print("clean:", len(clean))


def pava(xs, ys):
    """按 x 升序的保序回归（池相邻违规者，等权）；返回与 xs 对齐的拟合值。"""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    vals = [ys[i] for i in order]
    wts = [1.0] * len(vals)
    cnts = [1] * len(vals)
    i = 0
    while i < len(vals) - 1:
        if vals[i] > vals[i + 1]:
            w = wts[i] + wts[i + 1]
            v = (vals[i] * wts[i] + vals[i + 1] * wts[i + 1]) / w
            vals[i], wts[i], cnts[i] = v, w, cnts[i] + cnts[i + 1]
            del vals[i + 1], wts[i + 1], cnts[i + 1]
            if i > 0:
                i -= 1
        else:
            i += 1
    fit = []
    for v, c in zip(vals, cnts, strict=True):
        fit.extend([v] * c)
    out = [0.0] * len(xs)
    for pos, i in enumerate(order):
        out[i] = fit[pos]
    return out


# 分箱中位数 → 保序
NB = 60
xs_all = sorted(x[0] for x in clean)
edges = [xs_all[int(k * (len(xs_all) - 1) / NB)] for k in range(NB + 1)]
bins = defaultdict(list)
for sT, sJC, _ in clean:
    k = min(NB - 1, max(0, int((sT - edges[0]) / (edges[-1] - edges[0] + 1e-12) * NB)))
    bins[k].append((sT, sJC))
bk = sorted(bins)
bx = [statistics.median([a for a, _ in bins[k]]) for k in bk]
by = [statistics.median([b for _, b in bins[k]]) for k in bk]
fit = pava(bx, by)
print("bin medians (sT → sJC) before/after isotonic:")
for i in range(0, len(bk), 4):
    print(f"   {bx[i]:+.3f} → {by[i]:+.3f} / {fit[i]:+.3f}")
gx, gy = bx, fit


def g(sT):
    if sT <= gx[0]:
        return gy[0] + (sT - gx[0]) * (gy[1] - gy[0]) / (gx[1] - gx[0])
    if sT >= gx[-1]:
        return gy[-1] + (sT - gx[-1]) * (gy[-1] - gy[-2]) / (gx[-1] - gx[-2])
    lo, hi = 0, len(gx) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if gx[mid] <= sT:
            lo = mid
        else:
            hi = mid
    return gy[lo] + (sT - gx[lo]) * (gy[hi] - gy[lo]) / (gx[hi] - gx[lo])


pickle.dump((gx, gy), open("/tmp/goalx-ticket01/out/g_fit.pkl", "wb"))
res = [sJC - g(sT) for sT, sJC, _ in clean]
raw = [sJC - sT for sT, sJC, _ in clean]


def q(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 3) for p in xs and ps]


PS = [0.001, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.999]
print("raw |d| q:", q([abs(x) for x in raw], PS))
print("fitted |r| q:", q([abs(x) for x in res], PS))
print("fitted r signed q:", q(res, PS))
for t_lo, t_hi in ((0.12, 0.24), (0.15, 0.30), (0.18, 0.36), (0.20, 0.40), (0.15, 0.25), (0.12, 0.20)):
    c = Counter()
    for sT, sJC, _ in clean:
        a_, b_ = abs(sJC - g(sT)), abs(sJC + g(sT))
        c["forward" if (a_ <= t_lo and b_ >= t_hi) else "reverse" if (b_ <= t_lo and a_ >= t_hi) else "neither" if (a_ >= t_hi and b_ >= t_hi) else "undec"] += 1
    print(f"t_lo={t_lo} t_hi={t_hi}:", dict(c))
# 按赛季看残差稳定性（赔付曲线是否随年份漂移）
byseason = defaultdict(list)
for sT, sJC, mid in clean:
    byseason[rows[mid]["season"]].append(sJC - g(sT))
for s in sorted(byseason):
    xs = byseason[s]
    print(f"  season {s}: n={len(xs)} med={statistics.median(xs):+.3f} p1={q(xs, [0.01])[0]:+.3f} p99={q(xs, [0.99])[0]:+.3f} |r|>0.3: {sum(1 for x in xs if abs(x) > 0.3)}")
bycomp = defaultdict(list)
for sT, sJC, mid in clean:
    bycomp[rows[mid]["srct_comp"]].append(sJC - g(sT))
for s in sorted(bycomp, key=lambda k: -len(bycomp[k])):
    xs = bycomp[s]
    print(f"  comp {s}: n={len(xs)} med={statistics.median(xs):+.3f} p1={q(xs, [0.01])[0]:+.3f} p99={q(xs, [0.99])[0]:+.3f} |r|>0.3: {sum(1 for x in xs if abs(x) > 0.3)}")
