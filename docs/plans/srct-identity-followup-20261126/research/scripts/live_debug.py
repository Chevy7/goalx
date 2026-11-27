"""调试：运行库 live sid 的源T 行、1x2 轨迹在场情况、p_sharp 并排样例。"""

import math
import sqlite3
import sys

import duckdb
import pyarrow as pa

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import TMP, norm  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
rows = con.execute(
    "SELECT mc.source_match_id mid, l.source_match_id sid, f.id fid, th.canonical_name h, ta.canonical_name a FROM match_codes mc JOIN source_match_links l ON l.fixture_id=mc.fixture_id AND l.source='srct' AND l.status='linked' JOIN fixtures f ON f.id=mc.fixture_id JOIN teams th ON th.id=f.home_team_id JOIN teams ta ON ta.id=f.away_team_id WHERE mc.kind='jingcai' ORDER BY mc.source_match_id LIMIT 6"
).fetchall()
for r in rows:
    print(dict(r))
sids = [str(r["sid"]) for r in rows]
ps = con.execute("SELECT * FROM price_deviation_ledger WHERE market_code='had' ORDER BY observed_at DESC LIMIT 6").fetchall()
for r in ps:
    print(dict(r))
con.close()
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, TMP / "duck-tmp")
root = "/Users/chevy/goalx-data/silver/srct"
duck.execute(f"CREATE VIEW day_catalog AS SELECT * FROM read_parquet('{root}/day_catalog/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root}/odds_change_event/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW mq AS SELECT * FROM read_parquet('{root}/market_quote/**/*.parquet', hive_partitioning=true)")
duck.register("want", pa.table({"sid": pa.array(sids, pa.string())}))
print("day_catalog:", duck.execute("SELECT sid, league, home, away, home_goals, away_goals, kickoff, day FROM day_catalog WHERE sid IN (SELECT sid FROM want)").fetchall())
print("oce rows for want:", duck.execute("SELECT sid, competition, season, market, count(*) FROM oce WHERE sid IN (SELECT sid FROM want) GROUP BY 1,2,3,4").fetchall())
print("mq rows for want:", duck.execute("SELECT sid, competition, season, market, count(*) FROM mq WHERE sid IN (SELECT sid FROM want) GROUP BY 1,2,3,4").fetchall())
print("oce max kickoff:", duck.execute("SELECT max(kickoff), max(published_at) FROM oce WHERE market='1x2'").fetchone())
print("oce 2026-09 onwards sids:", duck.execute("SELECT count(DISTINCT sid) FROM oce WHERE market='1x2' AND kickoff >= '2026-09-01'").fetchone())
duck.close()
