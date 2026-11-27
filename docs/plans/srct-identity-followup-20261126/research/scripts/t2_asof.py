"""T2 噪声归因：残差 sJC−sT 与「竞彩末笔距开球的时间差」的关系；并提取 as-of 共识。"""

import json
import math
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import load_books, load_jc, norm  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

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


rows = {dec(r)["jc_match_id"]: dec(r) for r in tbl}
jc = load_jc()
books = load_books()


def parse_ts(s):
    # parquet 来的字符串形如 2021-03-11 02:00:00+08:00（DuckDB TIMESTAMPTZ → Asia/Shanghai）
    s = s.replace(" ", "T")
    if "+" not in s[10:] and "-" not in s[10:]:
        s += "+00:00"
    return datetime.fromisoformat(s)


def q(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 3) for p in ps]


PS = [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]
gaps = defaultdict(list)
bad = 0
for mid, r in rows.items():
    if not (r["has_srct_1x2"] and r["sJC_close"] is not None and r["sT_closing"] is not None and r["t1"] in ("forward", "forward_conflict")):
        continue
    j = jc[mid]
    t_c = j["had_t"][-1][0]
    ko = books[r["sid"]][0]["kickoff"]
    if ko is None:
        bad += 1
        continue
    gap_h = (ko - t_c).total_seconds() / 3600
    d = r["sJC_close"] - r["sT_closing"]
    b = 0 if gap_h < 3 else 1 if gap_h < 12 else 2 if gap_h < 30 else 3 if gap_h < 72 else 4 if gap_h < 24 * 10 else 5
    gaps[b].append((d, r, gap_h))
print("kickoff None:", bad)
for b in sorted(gaps):
    ds = [x[0] for x in gaps[b]]
    print(f"gap bin {b}: n={len(ds)} d quantiles (1,5,25,50,75,95,99)={q(ds, PS)} |d|>0.3: {sum(1 for x in ds if abs(x) > 0.3)} ({sum(1 for x in ds if abs(x) > 0.3) / len(ds):.3%})")

# 提取 as-of 共识：各书在 t_c（竞彩末笔时刻，+10 分钟容差）生效的报价
CIDS = [281, 115, 82, 545, 177, 16, 18, 104, 474, 81, 1047, 800, 517, 386, 88, 255, 2, 482, 527, 791, 90, 422, 520, 110, 80, 73, 499, 798, 616, 826, 167, 173, 146, 659, 976]
BOOKS = [f"srct:1x2:{c}" for c in CIDS]
sids_t = []
for mid, r in rows.items():
    if r["has_srct_1x2"] and jc[mid]["had_t"]:
        sids_t.append((r["sid"], jc[mid]["had_t"][-1][0].replace(tzinfo=timezone.utc), jc[mid]["had_t"][0][0].replace(tzinfo=timezone.utc)))
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, __import__("pathlib").Path("/tmp/goalx-ticket01/duck-tmp"))
root = "/Users/chevy/goalx-data/silver/srct"
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root}/odds_change_event/**/*.parquet', hive_partitioning=true)")
jt = pa.table({"sid": pa.array([s for s, _, _ in sids_t], pa.string()),
               "t_close": pa.array([t + timedelta(minutes=10) for _, t, _ in sids_t], pa.timestamp("us", tz="UTC")),
               "t_open": pa.array([t + timedelta(minutes=10) for _, _, t in sids_t], pa.timestamp("us", tz="UTC"))})
duck.register("jt", jt)
duck.register("bk", pa.table({"bookmaker_id": pa.array(BOOKS, pa.string())}))
sql = """
SELECT j.sid, j.t_close, e.bookmaker_id, e.odds_home, e.odds_draw, e.odds_away, e.published_at
FROM jt j ASOF LEFT JOIN oce e
  ON e.sid = j.sid AND e.bookmaker_id IN (SELECT bookmaker_id FROM bk) AND e.market = '1x2'
 AND e.odds_home > 1 AND e.odds_draw > 1 AND e.odds_away > 1 AND e.published_at <= j.t_close
"""
t1 = duck.execute(sql).to_arrow_table()
print("asof close rows:", t1.num_rows)
pq.write_table(t1, "/tmp/goalx-ticket01/out/srct_asof_close.parquet")
sql2 = """
SELECT j.sid, j.t_open, e.bookmaker_id, e.odds_home, e.odds_draw, e.odds_away, e.published_at
FROM jt j ASOF LEFT JOIN oce e
  ON e.sid = j.sid AND e.bookmaker_id IN (SELECT bookmaker_id FROM bk) AND e.market = '1x2'
 AND e.odds_home > 1 AND e.odds_draw > 1 AND e.odds_away > 1 AND e.published_at <= j.t_open
"""
t2 = duck.execute(sql2).to_arrow_table()
print("asof open rows:", t2.num_rows)
pq.write_table(t2, "/tmp/goalx-ticket01/out/srct_asof_open.parquet")
duck.close()
