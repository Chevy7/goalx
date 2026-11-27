"""运行库快照探查（在售/实盘面）：快照来源、玩法、赛程来源、与竞彩 matchId 的连接。"""

import sqlite3
from collections import Counter

con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row


def q(sql, *a):
    return con.execute(sql, a).fetchall()


print("== competitions ==")
for r in q("SELECT id, name, tier, odds_api_sport_key FROM competitions ORDER BY id"):
    print("  ", tuple(r))
print("== odds_snapshots by source/market/purpose ==")
for r in q("SELECT source, market_code, purpose, count(*) n, count(DISTINCT fixture_id) f, min(captured_at) mn, max(captured_at) mx FROM odds_snapshots GROUP BY 1,2,3 ORDER BY 1,2,3"):
    print("  ", tuple(r))
print("== selections ==")
print([tuple(r) for r in q("SELECT * FROM selections ORDER BY 1,2")][:40])
print("== fixtures by competition / join_method ==")
for r in q("SELECT c.name, f.join_method, count(*) n, min(f.kickoff_utc) mn, max(f.kickoff_utc) mx FROM fixtures f JOIN competitions c ON c.id=f.competition_id GROUP BY 1,2 ORDER BY 3 DESC"):
    print("  ", tuple(r))
print("== match_codes by kind ==")
for r in q("SELECT kind, count(*), count(source_match_id), min(business_date), max(business_date) FROM match_codes GROUP BY 1"):
    print("  ", tuple(r))
print("== source_match_links by source/status/method ==")
for r in q("SELECT source, status, method, count(*) n FROM source_match_links GROUP BY 1,2,3 ORDER BY 1,2,3"):
    print("  ", tuple(r))
print("== draw_results by source/void ==")
for r in q("SELECT source, void, count(*) n FROM draw_results GROUP BY 1,2"):
    print("  ", tuple(r))
print("== quote_observations by source/endpoint ==")
for r in q("SELECT source, purpose, endpoint, parse_version, count(*) n, min(observed_at) mn, max(observed_at) mx FROM quote_observations GROUP BY 1,2,3,4 ORDER BY 1,3"):
    print("  ", tuple(r))
print("== market_baseline_snapshots by source/market/anchor ==")
for r in q("SELECT source, market, anchor_label, count(*) n, count(DISTINCT fixture_id) f FROM market_baseline_snapshots GROUP BY 1,2,3 ORDER BY 1,2,3"):
    print("  ", tuple(r))
print("== price_deviation_ledger by anchor/market ==")
for r in q("SELECT anchor_ref, market_code, count(*) n, count(DISTINCT fixture_id) f FROM price_deviation_ledger GROUP BY 1,2"):
    print("  ", tuple(r))
print("== uniform_result_observations: latest per match with goals ==")
print(q("SELECT count(DISTINCT match_id), sum(home_goals IS NOT NULL), min(match_date), max(match_date), count(DISTINCT fixture_id) FROM uniform_result_observations").fetchone()[:])
print("== fixtures with jingcai code and srct link ==", q("SELECT count(DISTINCT mc.fixture_id) FROM match_codes mc JOIN source_match_links l ON l.fixture_id=mc.fixture_id AND l.source='srct' AND l.status='linked' WHERE mc.kind='jingcai' AND mc.source_match_id IS NOT NULL").fetchone()[:])
con.close()
