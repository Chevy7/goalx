"""只读：解析运行库里的竞彩计算器原始观测（data/observations/sporttery/*.json.gz，只读），
得每个观测时点每场在售行的「名字 + 同条赔率」，落 parquet。"""

import gzip
import json
import sqlite3
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

D = Path("/Users/chevy/Desktop/code/goalx/data/observations/sporttery")
OUT = Path("/tmp/goalx-ticket01/out/live_calc_rows.parquet")
t0 = time.time()
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
obs = {str(r[0]): str(r[1]) for r in con.execute("SELECT raw_ref, observed_at FROM quote_observations WHERE source='sporttery' AND raw_ref IS NOT NULL")}
con.close()
print("calculator observations with raw_ref:", len(obs))


def num(x):
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


rows = []
missing = 0
bad = 0
for ref, observed_at in obs.items():
    p = D / ref.split("/", 1)[1]
    if not p.exists():
        missing += 1
        continue
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            obj = json.load(fh)
    except Exception:  # noqa: BLE001
        bad += 1
        continue
    v = obj.get("value") if isinstance(obj, dict) else None
    if not isinstance(v, dict):
        bad += 1
        continue
    for day in v.get("matchInfoList") or []:
        for r in day.get("subMatchList") or []:
            had = r.get("had") if isinstance(r.get("had"), dict) else {}
            hhad = r.get("hhad") if isinstance(r.get("hhad"), dict) else {}
            rows.append({
                "observed_at": observed_at, "match_id": str(r.get("matchId")), "code": r.get("matchNumStr"),
                "league": r.get("leagueAbbName"), "home": r.get("homeTeamAbbName"), "away": r.get("awayTeamAbbName"),
                "home_all": r.get("homeTeamAllName"), "away_all": r.get("awayTeamAllName"),
                "match_date": r.get("matchDate"), "match_time": r.get("matchTime"),
                "had_h": num(had.get("h")), "had_d": num(had.get("d")), "had_a": num(had.get("a")),
                "hhad_gl": num(hhad.get("goalLine")), "hhad_h": num(hhad.get("h")), "hhad_d": num(hhad.get("d")), "hhad_a": num(hhad.get("a")),
                "sell_status": r.get("sellStatus"), "match_status": r.get("matchStatus"),
                "home_rank": r.get("homeRank"), "away_rank": r.get("awayRank"), "match_name": r.get("matchName"),
            })
print("rows:", len(rows), "missing files:", missing, "bad:", bad, "seconds:", round(time.time() - t0, 1))
keys = list(rows[0].keys())
STR_KEYS = {"observed_at", "match_id", "code", "league", "home", "away", "home_all", "away_all", "match_date", "match_time", "sell_status", "match_status", "home_rank", "away_rank", "match_name"}
tbl = pa.table({
    k: pa.array([None if r.get(k) is None else str(r.get(k)) for r in rows], pa.string()) if k in STR_KEYS
    else pa.array([r.get(k) for r in rows], pa.float64())
    for k in keys
})
pq.write_table(tbl, OUT)
import duckdb  # noqa: E402

d = duckdb.connect()
d.register("t", tbl)
print(d.execute("SELECT count(DISTINCT match_id), count(DISTINCT observed_at), min(observed_at), max(observed_at) FROM t").fetchone()[:])
print(d.execute("SELECT league, count(DISTINCT match_id) FROM t GROUP BY 1 ORDER BY 2 DESC").fetchall()[:60])
print(d.execute("SELECT count(*) FROM (SELECT match_id, count(DISTINCT home || '|' || away) c FROM t GROUP BY 1) WHERE c > 1").fetchone()[:], "(matchIds whose on-sale name order changed across observations)")
print(d.execute("SELECT count(*) FROM (SELECT match_id, count(DISTINCT home_all || '|' || away_all) c FROM t GROUP BY 1) WHERE c > 1").fetchone()[:], "(same for AllName)")
