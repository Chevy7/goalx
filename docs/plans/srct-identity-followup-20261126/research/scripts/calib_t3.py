"""T3 标定：竞彩 HHAD goalLine（末笔） vs 源T 亚盘收盘线（主要书商中位/符号一致度）的列联表。"""

import json
import pickle
import sys
from collections import Counter, defaultdict

import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_jc, norm  # noqa: E402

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
jc = load_jc()
ah = defaultdict(list)
for r in pq.read_table("/tmp/goalx-ticket01/out/srct_ah_close.parquet").to_pylist():
    c = r["close"]
    if c["line"] is None:
        continue
    ah[r["sid"]].append((c["line"], c["hw"], c["aw"], r["bookmaker_id"], r["multi"]))

cov = [r for r in rows if r["has_srct_1x2"]]
print("covered:", len(cov), "with AH data:", sum(1 for r in cov if ah.get(r["sid"])), "with JC HHAD:", sum(1 for r in cov if r["n_hhad"] > 0))
ct = Counter()
ct_nohad = Counter()
for r in cov:
    lst = ah.get(r["sid"])
    if not lst or not r["n_hhad"]:
        continue
    # 只取盘1（主流盘）的收盘线
    lines = [x[0] for x in lst if x[4] == "盘1"]
    if not lines:
        continue
    med = sorted(lines)[len(lines) // 2]
    sgn = (sum(1 for x in lines if x > 0.26), sum(1 for x in lines if x < -0.26), sum(1 for x in lines if abs(x) <= 0.26))
    gl = r["jc_hhad_close"][3]
    key = (round(med * 4) / 4, gl)
    if r["t1"] in ("forward", "forward_conflict"):
        ct[key] += 1
    if r["n_had"] == 0:
        ct_nohad[(round(med * 4) / 4, gl)] += 1
print("== clean forward: AH line (median, 盘1) x JC goalLine ==")
lines = sorted({k[0] for k in ct})
gls = sorted({k[1] for k in ct})
print("AH\\GL", * [f"{g:>6}" for g in gls])
for ln in lines:
    print(f"{ln:+6.2f}", *[f"{ct.get((ln, g), 0):>6}" for g in gls])
print("== no-HAD rows: AH line x JC goalLine ==")
lines = sorted({k[0] for k in ct_nohad})
gls = sorted({k[1] for k in ct_nohad})
print("AH\\GL", *[f"{g:>6}" for g in gls])
for ln in lines:
    print(f"{ln:+6.2f}", *[f"{ct_nohad.get((ln, g), 0):>6}" for g in gls])
