"""探查 T1：竞彩 HAD 轨迹 vs 源T 页面「竞彩官方」轨迹（同一 SP 的两个转录，顺序可能互换）。"""

import math
import sys
from collections import Counter
from datetime import timedelta

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_catalog, load_jc  # noqa: E402

cat = load_catalog()
jc = load_jc()
books = load_books()
LO = "srct:1x2:1129"

n_rows = 0
stat = Counter()
examples = {"forward": [], "reverse": [], "both": [], "neither": [], "no_lo": [], "lo_no_jc": []}
per_row = {}
for mid, c in cat.items():
    sid = c["sid"]
    bl = books.get(sid)
    if not bl:
        stat["no_srct_1x2"] += 1
        continue
    j = jc.get(mid)
    if not j or not j["had_t"]:
        stat["no_jc_had"] += 1
        continue
    n_rows += 1
    lo = [b for b in bl if b["book"] == LO]
    if not lo:
        stat["no_lo"] += 1
        continue
    # 需要整条轨迹：这里只有 opening/last_seen 两点，先粗比
    votes = Counter()
    detail = []
    for b in lo:
        for k in ("opening", "last_seen"):
            trip = b[k]
            if not trip:
                continue
            H, D, A, p = trip
            # JC 在该时刻的状态
            state = None
            for ts, h, d, a in j["had_t"]:
                if ts <= p + timedelta(minutes=2):
                    state = (h, d, a, ts)
            if state is None:
                # 源T 观测早于 JC 轨迹起点：用 JC 首笔
                ts0, h, d, a = j["had_t"][0]
                state = (h, d, a, ts0)
                tag = "first"
            else:
                tag = "asof"
            h, d, a, ts = state
            f = (abs(h - H) < 1e-6 and abs(d - D) < 1e-6 and abs(a - A) < 1e-6)
            r = (abs(a - H) < 1e-6 and abs(d - D) < 1e-6 and abs(h - A) < 1e-6)
            key = "both" if (f and r) else "forward" if f else "reverse" if r else "neither"
            votes[key] += 1
            detail.append((str(p)[:16], tag, (h, d, a), (H, D, A), key))
    per_row[mid] = (votes, detail, c, j)
    top = max(votes, key=votes.get)
    stat["row_" + top] += 1
    if len(examples[top]) < 6:
        examples[top].append((mid, c["league_jc"], c["home_jc"], c["away_jc"], c["home_srct"], c["away_srct"], dict(votes), detail[:6], j["score"]))

print("rows with both sides:", n_rows)
print(dict(stat))
for k, v in examples.items():
    print("=" * 30, k)
    for e in v:
        print(e)
