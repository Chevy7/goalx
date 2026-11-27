"""细看一场大残差比赛的源T 1x2 逐书轨迹（收盘口径为何离散）。"""

import json
import sys

import duckdb
import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_catalog, load_jc  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

MID = sys.argv[1] if len(sys.argv) > 1 else "93616"
cat = load_catalog()
sid = cat[MID]["sid"]
jc = load_jc()
print("JC", MID, cat[MID]["league_jc"], cat[MID]["home_jc"], cat[MID]["away_jc"], "sid", sid, "kickoff_date", cat[MID]["kickoff_date"])
for x in jc[MID]["had_t"]:
    print("   JC had", str(x[0])[:16], x[1:])

duck = duckdb.connect(":memory:")
apply_resource_limits(duck, __import__("pathlib").Path("/tmp/goalx-ticket01/duck-tmp"))
root = "/Users/chevy/goalx-data/silver/srct"
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root}/odds_change_event/**/*.parquet', hive_partitioning=true)")
rows = duck.execute(
    "SELECT bookmaker_id, published_at, kickoff, observed_at, source_order, odds_home, odds_draw, odds_away, status FROM oce"
    " WHERE sid=? AND market='1x2' AND bookmaker_id IN ('srct:1x2:281','srct:1x2:115','srct:1x2:177','srct:1x2:1129','srct:1x2:82','srct:1x2:80','srct:1x2:16')"
    " ORDER BY bookmaker_id, published_at, source_order",
    [sid],
).fetchall()
print("kickoff:", rows[0][2] if rows else None, "events:", len(rows))
cur = None
for r in rows:
    if r[0] != cur:
        cur = r[0]
        print("---", cur)
    print("   ", str(r[1])[:16], "obs", str(r[3])[:16], "so", r[4], (r[5], r[6], r[7]), r[8])
duck.close()
