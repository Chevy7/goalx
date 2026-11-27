"""普查特征表：每个已链行一行的全部判别特征（只读 /tmp 副本）。落 parquet。"""

import json
import math
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import TMP, load_books, load_catalog, load_jc, norm  # noqa: E402

LO = "srct:1x2:1129"


# ---------- N：现行名字规则（orientation_of）离线重建 ----------
def load_manual():
    con = sqlite3.connect(f"file:{TMP / 'research.db'}?mode=ro", uri=True)
    m = defaultdict(set)
    for jc_name, srct_name in con.execute("SELECT jc_name, srct_name FROM jc_srct_manual_variants"):
        m[str(jc_name)].add(str(srct_name))
    con.close()
    return m


HARVEST_METHODS = {"name_day", "name_window", "derive_home_exact", "derive_away_exact"}


def orientation_name(row, jrow, manual, harvest):
    """复刻 orientation_of：同向/反序/未知。"""
    hj, aj = row["home_jc"], row["away_jc"]
    hs, as_ = row["home_srct"], row["away_srct"]
    home_ids = {hj, *manual.get(hj, ()), *harvest.get((jrow["home_id"], hj), ())}
    away_ids = {aj, *manual.get(aj, ()), *harvest.get((jrow["away_id"], aj), ())}
    same = hs in home_ids or as_ in away_ids
    rev = as_ in home_ids or hs in away_ids
    if same == rev:
        return "unknown"
    return "same" if same else "reversed"


# ---------- 源T day_catalog（名字/比分/开球） ----------
def load_srct_cat(sids):
    import duckdb

    from goalx_backend.data.duck_limits import apply_resource_limits

    duck = duckdb.connect(":memory:")
    apply_resource_limits(duck, TMP / "duck-tmp")
    root = Path("/Users/chevy/goalx-data/silver/srct")
    duck.execute(f"CREATE VIEW day_catalog AS SELECT * FROM read_parquet('{root.as_posix()}/day_catalog/**/*.parquet', hive_partitioning=true)")
    duck.register("want", pa.table({"sid": pa.array(sorted(sids), pa.string())}))
    rows = duck.execute(
        "SELECT d.sid, d.league, d.home, d.away, d.home_goals, d.away_goals, d.kickoff, d.day, d.appearances"
        " FROM day_catalog d SEMI JOIN want w ON d.sid = w.sid ORDER BY d.sid, d.day"
    ).fetchall()
    duck.close()
    out = {}
    for sid, league, home, away, hg, ag, kickoff, day, app in rows:
        # 多次日页：取最后一天那一行（比分回填后的终值）
        out[str(sid)] = {"league": league, "home": home, "away": away, "hg": None if hg is None else int(hg), "ag": None if ag is None else int(ag),
                         "kickoff": str(kickoff)[:16] if kickoff else None, "day": day, "app": app}
    return out


def load_lo():
    t = pq.read_table(TMP / "out/srct_lo_traj.parquet")
    out = defaultdict(list)
    for r in t.to_pylist():
        out[r["sid"]].append((r["published_at"], float(r["odds_home"]), float(r["odds_draw"]), float(r["odds_away"])))
    return out


def load_ah():
    t = pq.read_table(TMP / "out/srct_ah_close.parquet")
    out = defaultdict(list)
    for r in t.to_pylist():
        c = r["close"]
        out[r["sid"]].append({"book": r["bookmaker_id"], "multi": r["multi"], "line": c["line"], "hw": c["hw"], "aw": c["aw"], "kickoff": r["kickoff"]})
    return out


def median(xs):
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return statistics.median(xs) if xs else None


def main():
    cat = load_catalog()
    jc = load_jc()
    books = load_books()
    lo = load_lo()
    ah = load_ah()
    manual = load_manual()
    harvest = defaultdict(set)
    for c in cat.values():
        if c["method"] in HARVEST_METHODS and c["sid"]:
            j = jc[c["jc_match_id"]]
            harvest[(j["home_id"], c["home_jc"])].add(c["home_srct"])
            harvest[(j["away_id"], c["away_jc"])].add(c["away_srct"])
    src = load_srct_cat({c["sid"] for c in cat.values() if c["sid"]})
    print("harvest keys:", len(harvest), "srct cat rows:", len(src))

    rows = []
    for mid, c in cat.items():
        sid = c["sid"]
        j = jc[mid]
        m = c["meta_d"]
        s = src.get(sid)
        r = {
            "jc_match_id": mid, "sid": sid, "league_jc": c["league_jc"], "league_srct": c["league_srct"], "season": c["season"],
            "home_jc": c["home_jc"], "away_jc": c["away_jc"], "home_srct": c["home_srct"], "away_srct": c["away_srct"],
            "kickoff_date": c["kickoff_date"], "method": c["method"], "tier": c["tier"], "strict": c["strict"],
            "score_check": c["score_check"], "v6_swap": bool(m.get("orientation_swap")), "alias_matched": bool(m.get("alias_matched")),
            "league_free": bool(m.get("league_free")), "settle_evidence": m.get("settle_evidence"), "adjudication_id": m.get("adjudication_id"),
            "home_id": j["home_id"], "away_id": j["away_id"],
            "jc_score": j["score"], "jc_cancel": j["is_cancel"],
            "jc_settled": any(x[1] for x in j["results_l"]),
            "had_result": next((x[1] for x in j["results_l"] if x[0] == "HAD"), None),
            "n_had": len(j["had_t"]), "n_hhad": len(j["hhad_t"]),
        }
        # 字面名字序
        if (c["home_jc"], c["away_jc"]) == (c["home_srct"], c["away_srct"]):
            r["lit"] = "same"
        elif (c["home_jc"], c["away_jc"]) == (c["away_srct"], c["home_srct"]):
            r["lit"] = "reversed"
        else:
            r["lit"] = "other"
        r["n_name"] = orientation_name(c, j, manual, harvest)
        # 比分
        hg = s["hg"] if s else None
        ag = s["ag"] if s else None
        r["srct_hg"], r["srct_ag"] = hg, ag
        jcsc = None
        if j["score"] and ":" in j["score"]:
            try:
                a_, b_ = j["score"].split(":")[:2]
                jcsc = (int(a_), int(b_))
            except ValueError:
                jcsc = None
        r["jc_hg"], r["jc_ag"] = (jcsc if jcsc else (None, None))
        if jcsc and hg is not None and ag is not None:
            r["score_rel"] = "equal" if jcsc == (hg, ag) else "mirror" if jcsc == (ag, hg) else "diff"
            r["score_sym"] = jcsc[0] == jcsc[1]
        else:
            r["score_rel"] = "none"
            r["score_sym"] = None
        # JC HAD 首末
        had = j["had_t"]
        if had:
            r["jc_had_open"] = had[0][1:4]
            r["jc_had_close"] = had[-1][1:4]
            r["jc_had_close_ts"] = str(had[-1][0])[:16]
            r["jc_set"] = sorted({(h, d, a) for _, h, d, a in had})
        else:
            r["jc_had_open"] = r["jc_had_close"] = None
            r["jc_had_close_ts"] = None
            r["jc_set"] = []
        hh = j["hhad_t"]
        if hh:
            r["jc_hhad_close"] = hh[-1][1:6]
            r["jc_hhad_goalLines"] = sorted({x[4] for x in hh})
        else:
            r["jc_hhad_close"] = None
            r["jc_hhad_goalLines"] = []
        # 源T 侧
        bl = books.get(sid)
        r["has_srct_1x2"] = bool(bl)
        r["srct_comp"] = bl[0]["competition"] if bl else None
        r["srct_kickoff"] = str(bl[0]["kickoff"])[:16] if bl and bl[0]["kickoff"] else None
        # T1：竞彩官方行 vs 竞彩 HAD 集合
        votes = Counter()
        lo_t = lo.get(sid, [])
        r["n_lo"] = len(lo_t)
        jcset = set(r["jc_set"])
        for p, H, D, A in lo_t:
            if abs(H - A) < 1e-9:
                votes["sym"] += 1
                continue
            in_f = (H, D, A) in jcset
            in_r = (A, D, H) in jcset
            votes["forward" if in_f and not in_r else "reverse" if in_r and not in_f else "conflict" if in_f and in_r else "nomatch"] += 1
        r["lo_votes"] = dict(votes)
        if not lo_t:
            r["t1"] = "no_lo"
        elif votes["reverse"] and not votes["forward"]:
            r["t1"] = "reverse_conflict" if votes["conflict"] else "reverse"
        elif votes["forward"] and not votes["reverse"]:
            r["t1"] = "forward_conflict" if votes["conflict"] else "forward"
        elif votes["conflict"]:
            r["t1"] = "conflict"
        elif votes["nomatch"]:
            r["t1"] = "nomatch"
        else:
            r["t1"] = "symmetric"
        # T2：书商共识（收盘；缺收盘用末次可见）
        for phase in ("closing", "last_seen", "opening"):
            ps = []
            for b in bl or []:
                if b["book"] == LO:
                    continue
                t = b[phase] or (b["last_seen"] if phase == "closing" else None)
                if t:
                    ps.append(norm(t[0], t[1], t[2]))
            if ps:
                ph = median([p[0] for p in ps])
                pd = median([p[1] for p in ps])
                pa_ = median([p[2] for p in ps])
                ssum = ph + pd + pa_
                r[f"n_books_{phase}"] = len(ps)
                r[f"sT_{phase}"] = math.log(ph / pa_)
                r[f"Tprobs_{phase}"] = (ph / ssum, pd / ssum, pa_ / ssum)
            else:
                r[f"n_books_{phase}"] = 0
                r[f"sT_{phase}"] = None
                r[f"Tprobs_{phase}"] = None
        if r["jc_had_close"]:
            q = norm(*r["jc_had_close"])
            r["sJC_close"] = math.log(q[0] / q[2])
        else:
            r["sJC_close"] = None
        if r["jc_had_open"]:
            q = norm(*r["jc_had_open"])
            r["sJC_open"] = math.log(q[0] / q[2])
        else:
            r["sJC_open"] = None
        # 逐书投票（收盘）
        if r["sJC_close"] is not None and bl:
            fw = rv = 0
            for b in bl:
                if b["book"] == LO:
                    continue
                t = b["closing"] or b["last_seen"]
                if not t:
                    continue
                p = norm(t[0], t[1], t[2])
                sb = math.log(p[0] / p[2])
                if abs(sb) < 1e-9:
                    continue
                if (sb > 0) == (r["sJC_close"] > 0):
                    fw += 1
                else:
                    rv += 1
            r["vote_fw"], r["vote_rv"] = fw, rv
        else:
            r["vote_fw"] = r["vote_rv"] = 0
        # AH 收盘（主要书商中位）
        ahl = ah.get(sid, [])
        lines = [x["line"] for x in ahl if x["line"] is not None]
        r["ah_n"] = len(lines)
        r["ah_line_med"] = median(lines)
        r["ah_line_min"] = min(lines) if lines else None
        r["ah_line_max"] = max(lines) if lines else None
        rows.append(r)
    cols = {}
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    for k in keys:
        vals = [r.get(k) for r in rows]
        nonnull = [v for v in vals if v is not None]
        if not nonnull:
            cols[k] = pa.array(vals, pa.null())
            continue
        v0 = nonnull[0]
        if isinstance(v0, bool):
            cols[k] = pa.array([None if v is None else bool(v) for v in vals], pa.bool_())
        elif isinstance(v0, int):
            cols[k] = pa.array([None if v is None else int(v) for v in vals], pa.int64())
        elif isinstance(v0, float):
            cols[k] = pa.array([None if v is None else float(v) for v in vals], pa.float64())
        else:
            cols[k] = pa.array([None if v is None else json.dumps(v, ensure_ascii=False, default=str) for v in vals], pa.string())
    tbl = pa.table(cols)
    out = TMP / "out/census_features.parquet"
    pq.write_table(tbl, out)
    print("rows:", len(rows), "wrote", out, out.stat().st_size)


if __name__ == "__main__":
    main()
