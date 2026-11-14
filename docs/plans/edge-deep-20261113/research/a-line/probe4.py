#!/usr/bin/env python3
"""E-45 probe4：JC 比利时联赛存在性 + kickoff tz + 2026-27 + 重复 sid singleList 一致性。"""
import gzip, json, duckdb
from collections import Counter

BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"

bel = Counter()
majors = Counter()
dup_single_mismatch = 0
seen_single = {}
dup_score_mismatch = 0
seen_score = {}
era = Counter()

with gzip.open(BRONZE, "rt") as f:
    for line in f:
        r = json.loads(line)
        p = r["payload"]
        if p.get("isCancel"):
            continue
        oh = p.get("oddsHistory") or {}
        ln = oh.get("leagueAllName") or ""
        if "比利时" in ln or "比甲" in ln:
            bel[ln] += 1
        hl = oh.get("hadList") or []
        if hl:
            d = str(hl[-1].get("updateDate") or "")
            if d:
                era[d[:7]] += 1
        sg = {e.get("poolCode"): e.get("single") for e in oh.get("singleList") or []}
        sc = p.get("sectionsNo999")
        sid = r["sid"]
        if sid in seen_single:
            if seen_single[sid] != sg:
                dup_single_mismatch += 1
        else:
            seen_single[sid] = sg
        if sid in seen_score:
            if seen_score[sid] != sc:
                dup_score_mismatch += 1
        else:
            seen_score[sid] = sc

print("JC 比利时联赛名:", dict(bel.most_common(5)) or "无")
print(f"重复 sid singleList 不一致: {dup_single_mismatch}; sectionsNo999 不一致: {dup_score_mismatch}")
print(f"月度场次首末: {min(era)} → {max(era)}")

con = duckdb.connect("/Users/chevy/goalx-data/duckdb/corpus.duckdb", read_only=True)
print("kickoff:", con.sql("select min(kickoff) mn, max(kickoff) mx from match_features where kickoff is not null").fetchone())
print("avgc 三向联合覆盖(10联赛):", con.sql("""
    select count(*) from match_features
    where home_goals is not null and admin_excluded=0 and kickoff >= '2016-01-01'
      and avgc_home is not null and avgc_draw is not null and avgc_away is not null
      and league in ('英超','英冠','西甲','意甲','法甲','德甲','荷甲','葡超','土超','苏超','比甲')
""").fetchone())
con.close()
