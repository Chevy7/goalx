"""只读：书商字典 + 「竞彩官方」行在已链 sid 上的在场情况。"""

import sqlite3
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from goalx_backend.data.duck_limits import apply_resource_limits

con = sqlite3.connect("/tmp/goalx-ticket01/research.db")
linked = [(str(r[0]), str(r[1])) for r in con.execute("SELECT jc_match_id, sid FROM jc_srct_catalog WHERE status='linked' AND sid IS NOT NULL")]
con.close()

bk = pq.read_table("/Users/chevy/goalx-data/silver/srct/bookmaker/data.parquet").to_pylist()
print("bookmaker rows:", len(bk))
for b in bk:
    if b["space"] == "1x2" and b["cid"] in {"1129", "281", "115", "82", "177", "545", "80", "8", "3", "18", "16", "90"}:
        print("   ", b["bookmaker_id"], b["cid"], b["name_en"], b["name_zh_masked"], b["match_count"])

duck = duckdb.connect(":memory:")
apply_resource_limits(duck, Path("/tmp/goalx-ticket01/duck-tmp"))
root = Path("/Users/chevy/goalx-data/silver/srct")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root.as_posix()}/odds_change_event/**/*.parquet', hive_partitioning=true)")
tbl = pa.table({"jc_match_id": pa.array([a for a, _ in linked], pa.string()), "sid": pa.array([b for _, b in linked], pa.string())})
duck.register("linked_tbl", tbl)
duck.execute("CREATE TABLE linked AS SELECT * FROM linked_tbl")
print("linked rows:", duck.execute("SELECT count(*), count(DISTINCT sid) FROM linked").fetchone())
rows = duck.execute(
    """
    SELECT competition, count(DISTINCT sid) sids, count(*) events
    FROM oce WHERE market = '1x2' AND sid IN (SELECT sid FROM linked) GROUP BY 1 ORDER BY 2 DESC
    """
).fetchall()
print("1x2 coverage of linked sids by competition:")
for r in rows:
    print("   ", r)
tot = duck.execute("SELECT count(DISTINCT sid) FROM oce WHERE market='1x2' AND sid IN (SELECT sid FROM linked)").fetchone()
print("linked sids with any 1x2:", tot)
rows = duck.execute(
    """
    SELECT bookmaker_id, count(DISTINCT sid) sids, count(*) events FROM oce
    WHERE sid IN (SELECT sid FROM linked) AND market='1x2'
      AND bookmaker_id IN ('srct:1x2:1129','srct:1x2:281','srct:1x2:115','srct:1x2:82','srct:1x2:177','srct:1x2:545','srct:1x2:80','srct:1x2:8','srct:1x2:3','srct:1x2:18','srct:1x2:16','srct:1x2:90')
    GROUP BY 1 ORDER BY 2 DESC
    """
).fetchall()
print("selected books presence among linked sids:")
for r in rows:
    print("   ", r)
duck.close()
