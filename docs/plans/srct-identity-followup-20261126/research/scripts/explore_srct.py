"""只读探查：15 行已知样本的源T 1x2 赔率（各书商首/末笔）与竞彩 HAD 首/末笔并排。"""

import json
import sqlite3
from pathlib import Path

import duckdb

from goalx_backend.data.duck_limits import apply_resource_limits

KNOWN = ["1027133", "1027027", "1026098", "1026099", "1023054", "1008208", "1008036", "1007360", "1007363",
         "1007289", "1001244", "116262", "96788", "86994", "83544", "1024339", "1026306"]

con = sqlite3.connect("/tmp/goalx-ticket01/research.db")
con.row_factory = sqlite3.Row
cat = {}
for r in con.execute("SELECT * FROM jc_srct_catalog WHERE status='linked'"):
    cat[str(r["jc_match_id"])] = dict(r)
con.close()

jc = {}
import pyarrow.parquet as pq  # noqa: E402

tbl = pq.read_table("/tmp/goalx-ticket01/out/jc_compact.parquet")
for b in tbl.to_pylist():
    jc[b["sid"]] = b

duck = duckdb.connect(":memory:")
apply_resource_limits(duck, Path("/tmp/goalx-ticket01/duck-tmp"))
root = Path("/Users/chevy/goalx-data/silver/srct")
duck.execute(f"CREATE VIEW day_catalog AS SELECT * FROM read_parquet('{root.as_posix()}/day_catalog/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root.as_posix()}/odds_change_event/**/*.parquet', hive_partitioning=true)")
print(duck.execute("DESCRIBE day_catalog").fetchall())
print(duck.execute("DESCRIBE oce").fetchall())
print("day_catalog sample:", duck.execute("SELECT * FROM day_catalog LIMIT 2").fetchall())

sids = [cat[k]["sid"] for k in KNOWN if k in cat and cat[k]["sid"]]
print("sids:", dict(zip([k for k in KNOWN if k in cat and cat[k]["sid"]], sids, strict=False)))
rows = duck.execute(
    "SELECT sid, bookmaker_id, count(*) n, min(published_at) first_p, max(published_at) last_p, any_value(kickoff) kickoff,"
    " arg_min(odds_home, published_at) h0, arg_min(odds_draw, published_at) d0, arg_min(odds_away, published_at) a0,"
    " arg_max(odds_home, published_at) h1, arg_max(odds_draw, published_at) d1, arg_max(odds_away, published_at) a1"
    " FROM oce WHERE market='1x2' AND sid IN (" + ",".join("?" for _ in sids) + ") GROUP BY 1,2 ORDER BY 1,2",
    sids,
).fetchall()
import collections  # noqa: E402

by = collections.defaultdict(list)
for r in rows:
    by[r[0]].append(r)
for k in KNOWN:
    c = cat.get(k)
    if not c or not c["sid"]:
        print(k, "not linked in catalog:", c and (c["status"], c["cause"]))
        continue
    sid = c["sid"]
    print("=" * 100)
    print(k, c["league_jc"], "|", c["kickoff_date"], "| JC names:", c["home_jc"], "-", c["away_jc"], "| 源T names:", c["home_srct"], "-", c["away_srct"],
          "| tier", c["tier"], c["method"], "| score_check", c["score_check"], "| meta", c["meta"])
    j = jc[k]
    print("  JC score:", j["score"], "results:", json.loads(j["results"])[:2], "had n=", len(json.loads(j["had"])), "hhad n=", len(json.loads(j["hhad"])))
    print("  JC had first:", json.loads(j["had"])[0], "last:", json.loads(j["had"])[-1])
    print("  JC hhad first:", (json.loads(j["hhad"]) or [None])[0], "last:", (json.loads(j["hhad"]) or [None])[-1])
    dc = duck.execute("SELECT sid, league, home, away, home_goals, away_goals, kickoff FROM day_catalog WHERE sid = ?", [sid]).fetchall()
    print("  源T day_catalog:", dc)
    print("  源T books:", len(by[sid]))
    for r in by[sid][:400]:
        print("   ", r[1], "n=", r[2], "first", str(r[3])[:16], (r[6], r[7], r[8]), "last", str(r[4])[:16], (r[9], r[10], r[11]), "kickoff", str(r[5])[:16])
    if len(by[sid]) > 400:
        print("   ... more", len(by[sid]) - 400)
duck.close()
