"""只读：运行库快照里与本票相关的表结构、行数、样例。"""

import sqlite3
import sys

con = sqlite3.connect("/tmp/goalx-ticket01/run.db")
con.row_factory = sqlite3.Row
TABLES = sys.argv[1:] or [
    "fixtures", "teams", "markets", "odds_snapshots", "quote_observations", "match_codes", "source_match_links",
    "draw_results", "draw_result_revisions", "srcb_change_rows", "had_quote_confirmations", "market_baseline_snapshots",
    "uniform_result_observations", "hist_matches", "sale_statuses", "pool_matches", "competitions", "book_close_alignment",
    "team_aliases", "schema_migrations", "price_deviation_ledger", "settlements", "bet_price_timeline", "clv_records",
]
for t in TABLES:
    print("=" * 100)
    r = con.execute("SELECT sql FROM sqlite_master WHERE name=?", (t,)).fetchone()
    print(t, "|", (r[0] if r else "<missing>"))
    if not r:
        continue
    n = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    print("rows:", n)
    for row in con.execute(f"SELECT * FROM {t} LIMIT 2"):
        d = dict(row)
        print("  sample:", {k: (v if not isinstance(v, (bytes, str)) or len(str(v)) < 160 else str(v)[:160] + "…") for k, v in d.items()})
print("=" * 100)
print("schema_migrations max:", con.execute("SELECT max(version), count(*) FROM schema_migrations").fetchone()[:])
con.close()
