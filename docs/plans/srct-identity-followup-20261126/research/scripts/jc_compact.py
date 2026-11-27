"""只读：JC latest 副本的载荷键集普查 + 压成紧凑特征表（parquet/jsonl），后续分析只读紧凑表。"""

import json
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

SRC = Path("/tmp/goalx-ticket01/out/jc_latest.jsonl")
OUT = Path("/tmp/goalx-ticket01/out/jc_compact.parquet")

payload_keys = Counter()
odds_keys = Counter()
had_keys = Counter()
hhad_keys = Counter()
res_keys = Counter()
rows = []
for line in SRC.open(encoding="utf-8"):
    row = json.loads(line)
    p = row.get("payload")
    if not isinstance(p, dict):
        payload_keys["<not-dict>"] += 1
        continue
    for k, v in p.items():
        payload_keys[k] += 1
    o = p.get("oddsHistory") if isinstance(p.get("oddsHistory"), dict) else {}
    for k, v in o.items():
        odds_keys[k] += 1
    had = o.get("hadList") if isinstance(o.get("hadList"), list) else []
    hhad = o.get("hhadList") if isinstance(o.get("hhadList"), list) else []
    for e in had:
        if isinstance(e, dict):
            for k in e:
                had_keys[k] += 1
    for e in hhad:
        if isinstance(e, dict):
            for k in e:
                hhad_keys[k] += 1
    res = p.get("matchResultList") if isinstance(p.get("matchResultList"), list) else []
    for e in res:
        if isinstance(e, dict):
            for k in e:
                res_keys[k] += 1

    def st(e, k):
        v = e.get(k)
        return v if isinstance(v, str) else None

    rows.append(
        {
            "sid": row["sid"],
            "fetched_at": row.get("fetched_at"),
            "league_jc": o.get("leagueAbbName") if isinstance(o.get("leagueAbbName"), str) else None,
            "league_all": o.get("leagueAllName") if isinstance(o.get("leagueAllName"), str) else None,
            "league_id": o.get("leagueId") if isinstance(o.get("leagueId"), str) else None,
            "match_num": o.get("matchId"),
            "match_date": o.get("matchDate") if isinstance(o.get("matchDate"), str) else None,
            "match_time": o.get("matchTime") if isinstance(o.get("matchTime"), str) else None,
            "home": o.get("homeTeamAllName") if isinstance(o.get("homeTeamAllName"), str) else None,
            "away": o.get("awayTeamAllName") if isinstance(o.get("awayTeamAllName"), str) else None,
            "home_id": o.get("homeTeamId") if isinstance(o.get("homeTeamId"), int) else None,
            "away_id": o.get("awayTeamId") if isinstance(o.get("awayTeamId"), int) else None,
            "score": p.get("sectionsNo999") if isinstance(p.get("sectionsNo999"), str) else None,
            "is_cancel": p.get("isCancel") if isinstance(p.get("isCancel"), int) else None,
            "had": [[st(e, "updateDate"), st(e, "updateTime"), st(e, "h"), st(e, "d"), st(e, "a")] for e in had if isinstance(e, dict)],
            "hhad": [[st(e, "updateDate"), st(e, "updateTime"), st(e, "h"), st(e, "d"), st(e, "a"), st(e, "goalLine")] for e in hhad if isinstance(e, dict)],
            "results": [[st(e, "code"), st(e, "combination"), st(e, "goalLine"), st(e, "odds")] for e in res if isinstance(e, dict)],
        }
    )

print("payload keys:", dict(payload_keys.most_common()))
print("oddsHistory keys:", dict(odds_keys.most_common()))
print("had entry keys:", dict(had_keys.most_common()))
print("hhad entry keys:", dict(hhad_keys.most_common()))
print("matchResult entry keys:", dict(res_keys.most_common()))
print("rows:", len(rows))
tbl = pa.table(
    {
        "sid": pa.array([r["sid"] for r in rows], pa.string()),
        "fetched_at": pa.array([r["fetched_at"] for r in rows], pa.string()),
        "league_jc": pa.array([r["league_jc"] for r in rows], pa.string()),
        "league_all": pa.array([r["league_all"] for r in rows], pa.string()),
        "league_id": pa.array([r["league_id"] for r in rows], pa.string()),
        "match_num": pa.array([r["match_num"] for r in rows], pa.int64()),
        "match_date": pa.array([r["match_date"] for r in rows], pa.string()),
        "match_time": pa.array([r["match_time"] for r in rows], pa.string()),
        "home": pa.array([r["home"] for r in rows], pa.string()),
        "away": pa.array([r["away"] for r in rows], pa.string()),
        "home_id": pa.array([r["home_id"] for r in rows], pa.int64()),
        "away_id": pa.array([r["away_id"] for r in rows], pa.int64()),
        "score": pa.array([r["score"] for r in rows], pa.string()),
        "is_cancel": pa.array([r["is_cancel"] for r in rows], pa.int64()),
        "had": pa.array([json.dumps(r["had"], ensure_ascii=False) for r in rows], pa.string()),
        "hhad": pa.array([json.dumps(r["hhad"], ensure_ascii=False) for r in rows], pa.string()),
        "results": pa.array([json.dumps(r["results"], ensure_ascii=False) for r in rows], pa.string()),
    }
)
pq.write_table(tbl, OUT)
print("wrote", OUT, OUT.stat().st_size)
