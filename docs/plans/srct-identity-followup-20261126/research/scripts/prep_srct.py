"""只读：为已链 sid 提取源T 1x2 的开盘/收盘（选主要书商 + 竞彩官方行），落 parquet。

收盘 = 开球前最后一笔（published_at < kickoff）；开盘 = 轨迹第一笔。
"""

import json
import sqlite3
import time
from pathlib import Path

import duckdb
import pyarrow as pa

from goalx_backend.data.duck_limits import apply_resource_limits

OUT = Path("/tmp/goalx-ticket01/out/srct_1x2_books.parquet")
# 主要书商（cid）+ 源T 页面里的「竞彩官方」行（cid 1129）
CIDS = [281, 115, 82, 545, 177, 16, 18, 104, 474, 81, 1047, 800, 517, 386, 88, 255, 2, 482, 527, 791, 90, 422, 520,
        110, 80, 73, 499, 798, 616, 826, 167, 173, 146, 659, 976, 1129]
BOOKS = [f"srct:1x2:{c}" for c in CIDS]

con = sqlite3.connect("/tmp/goalx-ticket01/research.db")
linked = [str(r[0]) for r in con.execute("SELECT sid FROM jc_srct_catalog WHERE status='linked' AND sid IS NOT NULL")]
con.close()

t0 = time.time()
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, Path("/tmp/goalx-ticket01/duck-tmp"))
root = Path("/Users/chevy/goalx-data/silver/srct")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root.as_posix()}/odds_change_event/**/*.parquet', hive_partitioning=true)")
duck.register("linked_tbl", pa.table({"sid": pa.array(linked, pa.string())}))
duck.execute("CREATE TABLE linked AS SELECT DISTINCT sid FROM linked_tbl")
duck.register("books_tbl", pa.table({"bookmaker_id": pa.array(BOOKS, pa.string())}))

sql = """
WITH ev AS (
    SELECT o.sid, o.bookmaker_id, o.published_at, o.kickoff, o.competition,
           o.odds_home, o.odds_draw, o.odds_away, o.observed_at, o.source_order
    FROM oce o
    WHERE o.market = '1x2' AND o.sid IN (SELECT sid FROM linked) AND o.bookmaker_id IN (SELECT bookmaker_id FROM books_tbl)
      AND o.odds_home > 1 AND o.odds_draw > 1 AND o.odds_away > 1
)
SELECT sid, bookmaker_id, any_value(competition) AS competition, any_value(kickoff) AS kickoff,
       count(*) AS n_events,
       arg_min(struct_pack(odds_home, odds_draw, odds_away, published_at), published_at) AS opening,
       arg_max(struct_pack(odds_home, odds_draw, odds_away, published_at), published_at) FILTER (WHERE published_at < kickoff) AS closing,
       arg_max(struct_pack(odds_home, odds_draw, odds_away, published_at), published_at) AS last_seen
FROM ev
GROUP BY 1, 2
"""
res = duck.execute(sql)
tbl = res.fetch_arrow_table()
print("pairs:", tbl.num_rows, "seconds:", round(time.time() - t0, 1))
pq_write = __import__("pyarrow.parquet", fromlist=["write_table"])
pq_write.write_table(tbl, OUT)
print("wrote", OUT, OUT.stat().st_size)
print(duck.execute("SELECT count(DISTINCT sid), count(DISTINCT bookmaker_id) FROM (SELECT DISTINCT sid, bookmaker_id FROM oce WHERE market='1x2' AND sid IN (SELECT sid FROM linked))").fetchone())
duck.close()
