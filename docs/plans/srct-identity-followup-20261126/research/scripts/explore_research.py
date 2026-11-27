"""只读探查：研究库快照的迁移版本、裁决账、研究面旗分布。"""

import json
import sqlite3
from collections import Counter

con = sqlite3.connect("/tmp/goalx-ticket01/research.db")
con.row_factory = sqlite3.Row

print("== schema_migrations ==")
for r in con.execute("SELECT * FROM schema_migrations ORDER BY 1"):
    print(tuple(r))

print("== adjudications schema ==")
print(con.execute("SELECT sql FROM sqlite_master WHERE name='jc_identity_adjudications'").fetchone()[0])

print("== adjudications kinds ==")
for r in con.execute("SELECT kind, decision, count(*) n, min(id), max(id) FROM jc_identity_adjudications GROUP BY 1,2 ORDER BY 1,2"):
    print(dict(r))

print("== adjudications max id ==")
print(con.execute("SELECT max(id), count(*) FROM jc_identity_adjudications").fetchone()[:])

print("== adjudications 1420-1430 ==")
for r in con.execute("SELECT * FROM jc_identity_adjudications WHERE id BETWEEN 1415 AND 1435 ORDER BY id"):
    print(json.dumps(dict(r), ensure_ascii=False, default=str))

print("== catalog flags ==")
rows = con.execute("SELECT status, score_check, strict, meta, tier, home_jc, away_jc, home_srct, away_srct FROM jc_srct_catalog").fetchall()
c = Counter()
keys = Counter()
for r in rows:
    meta = json.loads(r["meta"])
    for k in meta:
        keys[k] += 1
    c[(r["status"], r["score_check"], r["strict"], r["tier"])] += 1
print("meta keys:", dict(keys))
for k, n in sorted(c.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), str(kv[0][2]), str(kv[0][3]))):
    print(k, n)

print("== orientation_swap rows: name order vs srct ==")
cc = Counter()
for r in rows:
    meta = json.loads(r["meta"])
    if meta.get("orientation_swap"):
        if (r["home_jc"], r["away_jc"]) == (r["home_srct"], r["away_srct"]):
            cc["same"] += 1
        elif (r["home_jc"], r["away_jc"]) == (r["away_srct"], r["home_srct"]):
            cc["reversed"] += 1
        else:
            cc["other"] += 1
print(dict(cc))

print("== name order over all linked ==")
cc = Counter()
for r in rows:
    if r["status"] != "linked":
        cc[("notlinked", r["status"])] += 1
        continue
    if (r["home_jc"], r["away_jc"]) == (r["home_srct"], r["away_srct"]):
        cc["same"] += 1
    elif (r["home_jc"], r["away_jc"]) == (r["away_srct"], r["home_srct"]):
        cc["reversed"] += 1
    else:
        cc["other"] += 1
print(dict(cc))
print("== by season ==")
for r in con.execute("SELECT season, count(*) n, sum(status='linked') l FROM jc_srct_catalog GROUP BY 1 ORDER BY 1"):
    print(tuple(r))
con.close()
