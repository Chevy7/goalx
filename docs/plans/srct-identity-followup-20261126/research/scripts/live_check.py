"""在售/实盘面核对（运行库快照 + JC bronze 副本 + 源T silver，全只读）。

逐场：fixtures 主客（来自竞彩在售名单） vs 竞彩 SP 帧（odds_snapshots / bronze HAD），以独立赔率为参照：
  - 源T 1x2 as-of（同 T2：竞彩末笔时刻书商共识，经赔付曲线 g）；
  - 源T 亚盘线 as-of（同 T3）；
  - 账面 p_sharp（price_deviation_ledger，srct_1x2_asof）与 jc_odds 同时刻并排；
以及赛果并排：uniform（竞彩帧） vs draw_results（fixtures 帧） vs 源T goals。
"""

import json
import math
import pickle
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import pyarrow.parquet as pq
import duckdb

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import TMP, load_jc, norm  # noqa: E402
from goalx_backend.data.duck_limits import apply_resource_limits  # noqa: E402

TAU_LO, TAU_HI = 0.15, 0.30
T3_LINE = 1.25
gx, gy = pickle.load(open(TMP / "out/g_fit.pkl", "rb"))


def g(sT):
    if sT <= gx[0]:
        return gy[0] + (sT - gx[0]) * (gy[1] - gy[0]) / (gx[1] - gx[0])
    if sT >= gx[-1]:
        return gy[-1] + (sT - gx[-1]) * (gy[-1] - gy[-2]) / (gx[-1] - gx[-2])
    lo_i, hi_i = 0, len(gx) - 1
    while hi_i - lo_i > 1:
        mid = (lo_i + hi_i) // 2
        if gx[mid] <= sT:
            lo_i = mid
        else:
            hi_i = mid
    return gy[lo_i] + (sT - gx[lo_i]) * (gy[hi_i] - gy[lo_i]) / (gx[hi_i] - gx[lo_i])


def verdict(sJC, sT):
    e_f, e_r = abs(sJC - g(sT)), abs(sJC + g(sT))
    if e_f <= TAU_LO and e_r >= TAU_HI:
        return "forward", round(e_f, 3), round(e_r, 3)
    if e_r <= TAU_LO and e_f >= TAU_HI:
        return "reverse", round(e_f, 3), round(e_r, 3)
    if e_f >= TAU_HI and e_r >= TAU_HI:
        return "neither", round(e_f, 3), round(e_r, 3)
    return "undec", round(e_f, 3), round(e_r, 3)


def s_of(h, d, a):
    p = norm(h, d, a)
    return math.log(p[0] / p[2])


con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
jc = load_jc()

fixtures = {}
for r in con.execute(
    """
    SELECT f.id fixture_id, f.kickoff_utc, c.name competition, th.canonical_name home, ta.canonical_name away,
           mc.source_match_id jc_mid, mc.code, mc.business_date
    FROM match_codes mc JOIN fixtures f ON f.id = mc.fixture_id JOIN competitions c ON c.id = f.competition_id
    JOIN teams th ON th.id = f.home_team_id JOIN teams ta ON ta.id = f.away_team_id
    WHERE mc.kind='jingcai' AND mc.source_match_id IS NOT NULL
    """
):
    fixtures[str(r["jc_mid"])] = dict(r)
print("live fixtures with jingcai matchId:", len(fixtures))
sids = {str(r[0]): str(r[1]) for r in con.execute("SELECT mc.source_match_id, l.source_match_id FROM match_codes mc JOIN source_match_links l ON l.fixture_id=mc.fixture_id AND l.source='srct' AND l.status='linked' WHERE mc.kind='jingcai'")}
print("with srct link:", len(sids))
# 账面 p_sharp（同 observed_at 的 h/d/a）
psharp = defaultdict(dict)
for r in con.execute("SELECT fixture_id, selection_code, observed_at, jc_odds, p_sharp_h, p_sharp_d, p_sharp_a, anchor_ref FROM price_deviation_ledger WHERE market_code='had'"):
    psharp[(r["fixture_id"], r["observed_at"])][r["selection_code"]] = (r["jc_odds"], r["p_sharp_h"], r["p_sharp_d"], r["p_sharp_a"], r["anchor_ref"])
print("p_sharp (fixture,obs) pairs:", len(psharp), "with sharp:", sum(1 for v in psharp.values() if v["h"][1] is not None))
# uniform 最新带比分的观测 + draw_results
uni = {}
for r in con.execute("SELECT match_id, fixture_id, home_goals, away_goals, result_status, observed_at, odds_h, odds_d, odds_a, goal_line, full_score_raw FROM uniform_result_observations ORDER BY observed_at"):
    if r["home_goals"] is not None and r["fixture_id"] is not None:
        uni[str(r["match_id"])] = dict(r)
dr = {str(r["fixture_id"]): dict(r) for r in con.execute("SELECT fixture_id, home_goals, away_goals, void, source FROM draw_results")}
con.close()
print("uniform with goals:", len(uni), "draw_results:", len(dr))

# odds_snapshots sporttery had 末笔
con = sqlite3.connect("file:/tmp/goalx-ticket01/run.db?mode=ro", uri=True)
snap = defaultdict(list)
for fixture_id, sel, odds, captured_at in con.execute("SELECT fixture_id, selection_code, odds, captured_at FROM odds_snapshots WHERE source='sporttery' AND market_code='had' ORDER BY captured_at, id"):
    snap[fixture_id].append((captured_at, sel, odds))
con.close()

# 源T：day_catalog + 1x2 轨迹 + AH（as-of 取数走 duckdb）
want_sids = sorted(set(sids.values()))
duck = duckdb.connect(":memory:")
apply_resource_limits(duck, TMP / "duck-tmp")
root = "/Users/chevy/goalx-data/silver/srct"
duck.execute(f"CREATE VIEW day_catalog AS SELECT * FROM read_parquet('{root}/day_catalog/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW oce AS SELECT * FROM read_parquet('{root}/odds_change_event/**/*.parquet', hive_partitioning=true)")
duck.execute(f"CREATE VIEW mq AS SELECT * FROM read_parquet('{root}/market_quote/**/*.parquet', hive_partitioning=true)")
import pyarrow as pa  # noqa: E402

BOOKS = [f"srct:1x2:{c}" for c in (281, 115, 82, 545, 177, 16, 18, 104, 474, 81, 1047, 800, 517, 386, 88, 255, 2, 482, 527, 791, 90, 422, 520, 110, 80, 73, 499, 798, 616, 826, 167, 173, 146, 659, 976)]
duck.register("want", pa.table({"sid": pa.array(want_sids, pa.string())}))
duck.register("bk", pa.table({"bookmaker_id": pa.array(BOOKS, pa.string())}))
dc = {}
for r in duck.execute("SELECT sid, league, home, away, home_goals, away_goals, kickoff FROM day_catalog WHERE sid IN (SELECT sid FROM want)").fetchall():
    dc[str(r[0])] = r
traj = defaultdict(list)
for r in duck.execute(
    "SELECT o.sid, o.bookmaker_id, o.published_at, o.odds_home, o.odds_draw, o.odds_away FROM oce o WHERE o.market='1x2' AND o.sid IN (SELECT sid FROM want)"
    " AND o.bookmaker_id IN (SELECT bookmaker_id FROM bk) AND o.odds_home>1 AND o.odds_draw>1 AND o.odds_away>1"
).fetchall():
    traj[str(r[0])].append((r[2], r[1], float(r[3]), float(r[4]), float(r[5])))
ahq = defaultdict(list)
for r in duck.execute(
    "SELECT sid, bookmaker_id, observed_at, open_at, open_line, latest_line, latest_home_water, latest_away_water, close_line, kickoff FROM mq WHERE market='ah' AND multi='盘1' AND sid IN (SELECT sid FROM want)"
).fetchall():
    ahq[str(r[0])].append(r)
have_odds = {s for s, t in traj.items() if t}
print("live sids with 源T 1x2:", len(have_odds), "with AH:", len(ahq))
duck.close()


def asof_consensus(sid, t):
    quotes = {}
    for p, b, h, d, a in traj.get(sid, []):
        if p <= t:
            quotes[b] = (h, d, a)
    ps = [norm(*q) for q in quotes.values()]
    if len(ps) < 10:
        return None, len(ps)
    ph, pd, pa_ = (statistics.median([x[i] for x in ps]) for i in range(3))
    return math.log(ph / pa_), len(ps)


out = []
for mid, f in fixtures.items():
    row = {"jc_mid": mid, "fixture_id": f["fixture_id"], "code": f["code"], "competition": f["competition"], "kickoff_utc": f["kickoff_utc"],
           "fx_home": f["home"], "fx_away": f["away"], "sid": sids.get(mid)}
    j = jc.get(mid)
    row["jc_home"], row["jc_away"] = (j["home"], j["away"]) if j else (None, None)
    had = j["had_t"] if j else []
    hh = j["hhad_t"] if j else []
    row["n_had_traj"] = len(had)
    row["jc_names_eq_fixture"] = (row["jc_home"] == row["fx_home"] and row["jc_away"] == row["fx_away"]) if j else None
    # 源T 名字序
    s = dc.get(row["sid"]) if row["sid"] else None
    if s:
        row["srct_home"], row["srct_away"], row["srct_hg"], row["srct_ag"] = s[2], s[3], s[4], s[5]
        if (row["jc_home"], row["jc_away"]) == (s[2], s[3]):
            row["n_vs_srct"] = "same"
        elif (row["jc_home"], row["jc_away"]) == (s[3], s[2]):
            row["n_vs_srct"] = "reversed"
        else:
            row["n_vs_srct"] = "other"
    else:
        row["n_vs_srct"] = "no_srct_link"
    # 竞彩末笔 SP（优先 bronze 轨迹，其次 odds_snapshots）
    if had:
        t_last = had[-1][0]
        h, d, a = had[-1][1:4]
        row["sp_src"] = "bronze"
    else:
        ss = snap.get(f["fixture_id"])
        last = {}
        for captured_at, sel, odds in ss or []:
            last[sel] = (captured_at, odds)
        if len(last) == 3:
            t_last = datetime.fromisoformat(max(v[0] for v in last.values())).replace(tzinfo=timezone.utc)
            h, d, a = last["h"][1], last["d"][1], last["a"][1]
            row["sp_src"] = "odds_snapshots"
        else:
            t_last, h, d, a = None, None, None, None
            row["sp_src"] = "none"
    row["sp_close"] = (h, d, a)
    # T2：源T 1x2 as-of
    if h and row["sid"] in have_odds:
        sT, nb = asof_consensus(row["sid"], t_last + timedelta(minutes=5))
        if sT is None:
            row["t2"], row["t2_e"], row["t2_n"] = "no_books", None, nb
        else:
            v, e_f, e_r = verdict(s_of(h, d, a), sT)
            row["t2"], row["t2_e"], row["t2_n"] = v, (e_f, e_r), nb
    else:
        row["t2"] = "no_srct_1x2" if h else "no_sp"
    # T3：亚盘 as-of（竞彩末笔时刻之前最近一次观测的 latest_line，多书中位）
    if hh and t_last is not None and row["sid"] in ahq:
        lines = []
        ko_utc = datetime.fromisoformat(f["kickoff_utc"]).replace(tzinfo=timezone.utc) if f["kickoff_utc"] else None
        for r in ahq[row["sid"]]:
            if r[4] is not None and r[2] <= ko_utc:
                lines.append(float(r[4]))
        med = statistics.median(lines) if len(lines) >= 5 else None
        gl = hh[-1][4]
        row["ah_line"] = med
        if med is None or gl is None:
            row["t3"] = "no_ah"
        elif med <= -T3_LINE:
            row["t3"] = "forward" if gl >= 1 else "reverse" if gl <= -1 else "undec"
        elif med >= T3_LINE:
            row["t3"] = "forward" if gl <= -1 else "reverse" if gl >= 1 else "undec"
        else:
            row["t3"] = "undec"
        row["t3"] = row["t3"]
    else:
        row["t3"] = "no_ah" if row["sid"] else "no_srct_link"
    # T3-open：竞彩首笔 HHAD goalLine vs 源T 开盘亚盘线（多书中位；开盘对开盘）
    if hh and row["sid"] in ahq:
        opens = [float(r[4]) for r in ahq[row["sid"]] if r[4] is not None]
        gl_o = hh[0][4]
        if len(opens) >= 5 and gl_o is not None:
            mo = statistics.median(opens)
            row["ah_open"] = mo
            if mo <= -T3_LINE:
                row["t3_open"] = "forward" if gl_o >= 1 else "reverse" if gl_o <= -1 else "undec"
            elif mo >= T3_LINE:
                row["t3_open"] = "forward" if gl_o <= -1 else "reverse" if gl_o >= 1 else "undec"
            else:
                row["t3_open"] = "undec"
        else:
            row["t3_open"] = "no_ah"
    else:
        row["t3_open"] = "no_ah" if row["sid"] else "no_srct_link"
    # 账面 p_sharp：同一 observed_at 下 JC 隐含概率 vs p_sharp（取最新一笔带 sharp 的；并统计各时点判别）
    _items = sorted(
        (
            (k[1], v)
            for k, v in psharp.items()
            if k[0] == f["fixture_id"] and all(sel in v and v[sel][1] is not None for sel in "hda")
        ),
        key=lambda kv: kv[0],
    )
    if _items:
        vs = Counter()
        for _, vv in _items:
            sJC_i = s_of(vv["h"][0], vv["d"][0], vv["a"][0])
            sS_i = math.log(vv["h"][1] / vv["h"][3])
            vs[verdict(sJC_i, sS_i)[0]] += 1
        last = _items[-1][1]
        sJC = s_of(last["h"][0], last["d"][0], last["a"][0])
        sS = math.log(last["h"][1] / last["h"][3])
        v, e_f, e_r = verdict(sJC, sS)
        row["psharp"], row["psharp_e"], row["psharp_n"] = v, (e_f, e_r), len(_items)
        row["psharp_votes"] = dict(vs)
    else:
        row["psharp"] = "none"
    # 赛果并排
    u = uni.get(mid)
    dres = dr.get(str(f["fixture_id"]))
    row["uni"] = (u["home_goals"], u["away_goals"]) if u else None
    row["dres"] = (dres["home_goals"], dres["away_goals"], dres["source"], dres["void"]) if dres else None
    row["uni_vs_dres"] = None
    if u and dres and not dres["void"]:
        x, y = (u["home_goals"], u["away_goals"]), (dres["home_goals"], dres["away_goals"])
        row["uni_vs_dres"] = "equal" if x == y else "mirror" if x == (y[1], y[0]) else "diff"
        row["uni_vs_dres_sym"] = x[0] == x[1]
    row["uni_vs_srct"] = None
    if u and s and s[4] is not None:
        x, y = (u["home_goals"], u["away_goals"]), (s[4], s[5])
        row["uni_vs_srct"] = "equal" if x == y else "mirror" if x == (y[1], y[0]) else "diff"
        row["uni_vs_srct_sym"] = x[0] == x[1]
    row["jc_bronze_score"] = j["score"] if j else None
    out.append(row)

pq.write_table(pa.table({k: pa.array([json.dumps(r.get(k), ensure_ascii=False, default=str) if not isinstance(r.get(k), (int, float)) and r.get(k) is not None else r.get(k) for r in out]) for k in out[0]}), TMP / "out/live_rows.parquet")
print("rows:", len(out))
C = Counter
print("sp_src:", dict(C(r["sp_src"] for r in out)))
print("jc_names_eq_fixture:", dict(C(r["jc_names_eq_fixture"] for r in out)))
print("n_vs_srct:", dict(C(r["n_vs_srct"] for r in out)))
print("t2:", dict(C(r["t2"] for r in out)))
print("t3:", dict(C(r["t3"] for r in out)))
print("psharp:", dict(C(r["psharp"] for r in out)))
print("t2 x t3:", dict(C((r["t2"], r["t3"]) for r in out)))
print("t2 x psharp:", dict(C((r["t2"], r["psharp"]) for r in out)))
print("uni_vs_dres:", dict(C((r["uni_vs_dres"], r.get("uni_vs_dres_sym")) for r in out)))
print("uni_vs_srct:", dict(C(r["uni_vs_srct"] for r in out)))
print("t3_open:", dict(C(r["t3_open"] for r in out)))
print("t2 x t3_open:", dict(C((r["t2"], r["t3_open"]) for r in out)))
print("uni_vs_dres x sym:", dict(C((r["uni_vs_dres"], r.get("uni_vs_dres_sym")) for r in out)))
print("uni_vs_srct x sym:", dict(C((r["uni_vs_srct"], r.get("uni_vs_srct_sym")) for r in out)))
print("n_vs_srct x uni_vs_srct:", dict(C((r["n_vs_srct"], r["uni_vs_srct"]) for r in out)))
print("== by competition ==")
for comp in sorted({r["competition"] for r in out}):
    rs = [r for r in out if r["competition"] == comp]
    print(f"   {comp:8s} n={len(rs):3d} srct链接={sum(1 for r in rs if r['sid']) - sum(1 for r in rs if r['n_vs_srct'] == 'no_srct_link') and sum(1 for r in rs if r['n_vs_srct'] != 'no_srct_link'):3d}"
          f" 名字同向={sum(1 for r in rs if r['n_vs_srct'] == 'same')} 反向={sum(1 for r in rs if r['n_vs_srct'] == 'reversed')} 异名={sum(1 for r in rs if r['n_vs_srct'] == 'other')}"
          f" | T2 正向={sum(1 for r in rs if r['t2'] == 'forward')} 不可判={sum(1 for r in rs if r['t2'] == 'undec')} 反向={sum(1 for r in rs if r['t2'] == 'reverse')} 无源T赔率={sum(1 for r in rs if r['t2'] == 'no_srct_1x2')}"
          f" | p_sharp 正向={sum(1 for r in rs if r['psharp'] == 'forward')} 不可判={sum(1 for r in rs if r['psharp'] == 'undec')} 反向={sum(1 for r in rs if r['psharp'] == 'reverse')}"
          f" | 完场 uniform={sum(1 for r in rs if r['uni'])} 镜像={sum(1 for r in rs if r['uni_vs_dres'] == 'mirror' or r['uni_vs_srct'] == 'mirror')}")
