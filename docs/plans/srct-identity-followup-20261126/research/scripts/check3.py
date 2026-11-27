"""细看两行 T1=reverse：JC 全轨迹、源T 竞彩官方轨迹、书商收盘、裁决账原因。"""

import json
import sqlite3
import sys
from datetime import timedelta

import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_jc, norm  # noqa: E402

WANT = {"1004579": "1877425", "104839": "1433017"}
jc = load_jc()
books = load_books()
lo = {}
for r in pq.read_table("/tmp/goalx-ticket01/out/srct_lo_traj.parquet").to_pylist():
    if r["sid"] in WANT.values():
        lo.setdefault(r["sid"], []).append(r)

con = sqlite3.connect("file:/tmp/goalx-ticket01/research.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
for mid, sid in WANT.items():
    print("=" * 100)
    print("JC", mid, jc[mid]["league_jc"], jc[mid]["home"], "-", jc[mid]["away"], "score", jc[mid]["score"], "results", jc[mid]["results_l"])
    print("  JC HAD traj:")
    for ts, h, d, a in jc[mid]["had_t"]:
        print("    ", str(ts)[:16], (h, d, a))
    print("  JC HHAD traj:")
    for x in jc[mid]["hhad_t"]:
        print("    ", str(x[0])[:16], x[1:])
    print("  源T LO traj (源T 主/客顺序):")
    for r in lo.get(sid, []):
        print("    ", str(r["published_at"])[:16], (r["odds_home"], r["odds_draw"], r["odds_away"]))
    bl = books[sid]
    print("  源T books closing (H,D,A) — top books:")
    for b in bl:
        if b["book"] in ("srct:1x2:281", "srct:1x2:115", "srct:1x2:82", "srct:1x2:545", "srct:1x2:177", "srct:1x2:80", "srct:1x2:8", "srct:1x2:3", "srct:1x2:1129"):
            print("    ", b["book"], b["competition"], "kickoff", str(b["kickoff"])[:16], "open", b["opening"] and b["opening"][:3], "close", b["closing"] and b["closing"][:3], "last", b["last_seen"] and b["last_seen"][:3])
    closings = [b["closing"] or b["last_seen"] for b in bl if (b["closing"] or b["last_seen"])]
    print("  n books:", len(closings))
    for r in con.execute("SELECT * FROM jc_srct_catalog WHERE jc_match_id=?", (mid,)):
        print("  catalog:", dict(r))
    for r in con.execute("SELECT id, kind, decision, sid, reason, decided_by, decided_at FROM jc_identity_adjudications WHERE subject=?", (mid,)):
        print("  adjudication:", dict(r))
con.close()
