#!/usr/bin/env python3
"""E-45 probe3：corpus match_features 面（联赛/赛季/avgc 覆盖）只读。"""
import duckdb

DUCK = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
con = duckdb.connect(DUCK, read_only=True)

print("== match_features 联赛分布（有进球+非排除+有 avgc 三向）==")
rows = con.sql("""
    select league, count(*) n,
           sum(case when avgc_home is not null and avgc_draw is not null and avgc_away is not null then 1 else 0 end) n_avgc
    from match_features
    where home_goals is not null and admin_excluded = 0
    group by league order by n desc
""").fetchall()
for lg, n, na in rows:
    print(f"  {lg}: n={n} avgc={na}")

print("\n== season 分布（英超示例）==")
rows = con.sql("""
    select season, count(*), min(kickoff)::date, max(kickoff)::date
    from match_features where league='英超' and home_goals is not null and admin_excluded=0
    group by season order by season
""").fetchall()
for r in rows:
    print(" ", r)

print("\n== kickoff 范围与 timezone 类型 ==")
print(con.sql("select min(kickoff), max(kickoff), typeof(kickoff) from match_features where kickoff is not null").fetchone())
con.close()
