"""只读：补提 (a) 源T 页面「竞彩官方」行全轨迹；(b) 源T 亚盘收盘（主要书商），落 parquet。"""

import sqlite3
import time
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from goalx_backend.data.duck_limits import apply_resource_limits

con = sqlite3.connect("/tmp/goalx-ticket01/research.db")
linked = [str(r[0]) for r in con.execute("SELECT sid FROM jc_srct_catalog WHERE status='linked' AND sid IS NOT NULL")]
con.close()

t0 = time.time()
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, Path("/tmp/goalx-ticket01/duck-tmp"))
root = Path("/Users/chevy/goalx-data/silver/srct")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root.as_posix()}/odds_change_event/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW mq AS SELECT * FROM read_parquet('{root.as_posix()}/market_quote/**/*.parquet', hive_partitioning=true)")
duck.register("linked_tbl", pa.table({"sid": pa.array(linked, pa.string())}))
duck.execute("CREATE TABLE linked AS SELECT DISTINCT sid FROM linked_tbl")

# (a) 竞彩官方行全轨迹
tbl = duck.execute(
    """
    SELECT sid, published_at, odds_home, odds_draw, odds_away, kickoff, observed_at
    FROM oce WHERE market='1x2' AND bookmaker_id='srct:1x2:1129' AND sid IN (SELECT sid FROM linked)
      AND odds_home > 1 AND odds_draw > 1 AND odds_away > 1
    ORDER BY sid, published_at
    """
).to_arrow_table()
pq.write_table(tbl, Path("/tmp/goalx-ticket01/out/srct_lo_traj.parquet"))
print("LO traj rows:", tbl.num_rows, "sids:", duck.execute("SELECT count(DISTINCT sid) FROM (SELECT DISTINCT sid FROM tbl)").fetchone())

# (b) 亚盘收盘：主要书商
ah_books = [f"srct:ah:{c}" for c in (8, 31, 3, 24, 35, 12, 42, 14, 17, 1, 47, 22, 19, 48, 9, 4, 50)]
duck.register("ah_tbl", pa.table({"bookmaker_id": pa.array(ah_books, pa.string())}))
tbl2 = duck.execute(
    """
    SELECT sid, bookmaker_id, multi, count(*) AS n, any_value(kickoff) AS kickoff, any_value(competition) AS competition,
           arg_max(struct_pack(line := close_line, hw := close_home_water, aw := close_away_water, ph := latest_phase), observed_at) AS close,
           arg_min(struct_pack(line := open_line, hw := open_home_water, aw := open_away_water, ph := NULL::VARCHAR), observed_at) AS open
    FROM mq WHERE market='ah' AND sid IN (SELECT sid FROM linked) AND bookmaker_id IN (SELECT bookmaker_id FROM ah_tbl)
      AND close_line IS NOT NULL
    GROUP BY 1,2,3
    """
).to_arrow_table()
pq.write_table(tbl2, Path("/tmp/goalx-ticket01/out/srct_ah_close.parquet"))
print("AH pairs:", tbl2.num_rows, "seconds:", round(time.time() - t0, 1))
print(tbl2.slice(0, 3).to_pylist())
duck.close()
