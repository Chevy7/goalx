"""只读：各书在「竞彩末笔时刻 t_c」生效的报价（as-of），按 (sid, book) 聚合（哈希连接 + 过滤，轻量）。"""

import json
import sys
from datetime import timedelta, timezone
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import TMP, load_books, load_catalog, load_jc  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

import time  # noqa: E402

t0 = time.time()
cat = load_catalog()
jc = load_jc()
books = load_books()
CIDS = [281, 115, 82, 545, 177, 16, 18, 104, 474, 81, 1047, 800, 517, 386, 88, 255, 2, 482, 527, 791, 90, 422, 520, 110, 80, 73, 499, 798, 616, 826, 167, 173, 146, 659, 976]
BOOKS = [f"srct:1x2:{c}" for c in CIDS]
sids, tcs = [], []
for mid, c in cat.items():
    if c["sid"] in books and jc[mid]["had_t"]:
        sids.append(c["sid"])
        tcs.append(jc[mid]["had_t"][-1][0].replace(tzinfo=timezone.utc) + timedelta(minutes=5))
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, TMP / "duck-tmp")
root = "/Users/chevy/goalx-data/silver/srct"
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root}/odds_change_event/**/*.parquet', hive_partitioning=true)")
duck.register("jt", pa.table({"sid": pa.array(sids, pa.string()), "t_close": pa.array(tcs, pa.timestamp("us", tz="UTC"))}))
duck.register("bk", pa.table({"bookmaker_id": pa.array(BOOKS, pa.string())}))
tbl = duck.execute(
    """
    WITH ev AS (
        SELECT o.sid, o.bookmaker_id, o.published_at, o.odds_home, o.odds_draw, o.odds_away
        FROM oce o JOIN jt j ON o.sid = j.sid
        WHERE o.market = '1x2' AND o.bookmaker_id IN (SELECT bookmaker_id FROM bk)
          AND o.published_at <= j.t_close AND o.odds_home > 1 AND o.odds_draw > 1 AND o.odds_away > 1
    )
    SELECT sid, bookmaker_id, count(*) AS n,
           arg_max(struct_pack(odds_home, odds_draw, odds_away, published_at), published_at) AS q
    FROM ev GROUP BY 1, 2
    """
).to_arrow_table()
print("asof pairs:", tbl.num_rows, "seconds:", round(time.time() - t0, 1))
pq.write_table(tbl, TMP / "out/srct_asof_close.parquet")
duck.close()
