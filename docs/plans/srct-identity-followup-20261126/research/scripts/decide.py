"""方向判别（不依赖比分、不依赖名字）+ 普查逐行裁决。

三件套（优先级 T1 > T2 > T3，全部有判决余量，判不出标「不可判」）：

- T1 精确转录比对：源T 欧赔页里的「竞彩官方」行（同一竞彩 SP 在源T 主/客顺序下的转录）
  vs 竞彩自己的 HAD 轨迹。同一时刻（源T 观测时点 ±20 分钟内竞彩所处状态）三元组逐位相等
  = 正向；主客对调后相等 = 反向。带时间门（源T 观测须落在竞彩本场销售窗内）。
- T2 赔率对齐：竞彩末笔 SP vs 书商共识「as-of 竞彩末笔时刻」的归一隐含概率；
  经竞彩赔付曲线 g（2.4 万正向样本拟合）折到同一尺度后比 |sJC−g(sT)| 与 |sJC+g(sT)|。
  判决余量 τ_lo=0.15 / τ_hi=0.30（干净正向总体残差 99.9 分位 0.31，反向误判 0）。
- T3 让球线符号：竞彩 HHAD goalLine vs 源T 亚盘收盘线（主队视角，主让为正）。
  |线|≥1.25 才判（干净总体零例外）。

--synthetic：把竞彩 HAD 的 h/a、HHAD 的 h/a 与 goalLine 人为对调（模拟帧反转），检验判别是否对称翻转。
"""

import json
import math
import pickle
import statistics
import sys
from collections import Counter, defaultdict
from datetime import timedelta, timezone

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, "/tmp/goalx-ticket01/scripts")
from lib import TMP, load_books, load_catalog, load_jc, norm  # noqa: E402

SYNTHETIC = "--synthetic" in sys.argv
TAG = "syn" if SYNTHETIC else "real"
TAU_LO, TAU_HI = 0.15, 0.30
T3_LINE = 1.25
FRESH_SALE_DAYS = 10
LO_TOL = timedelta(minutes=20)
LO_WINDOW_BEFORE = timedelta(hours=36)
LO_WINDOW_AFTER = timedelta(hours=2)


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


features = {dec(r)["jc_match_id"]: dec(r) for r in pq.read_table(TMP / "out/census_features.parquet").to_pylist()}
jc = load_jc()
books = load_books()
if SYNTHETIC:
    jc = {k: {**v, "had_t": [(ts, a, d, h) for ts, h, d, a in v["had_t"]],
              "hhad_t": [(ts, a, d, h, None if gl is None else -gl) for ts, h, d, a, gl in v["hhad_t"]]} for k, v in jc.items()}
lo = defaultdict(list)
for r in pq.read_table(TMP / "out/srct_lo_traj.parquet").to_pylist():
    lo[r["sid"]].append((r["published_at"], float(r["odds_home"]), float(r["odds_draw"]), float(r["odds_away"])))


def load_asof(name):
    out = defaultdict(list)
    for r in pq.read_table(TMP / f"out/{name}.parquet").to_pylist():
        q = r["q"]
        if q["odds_home"] is not None:
            out[r["sid"]].append((float(q["odds_home"]), float(q["odds_draw"]), float(q["odds_away"]), q["published_at"]))
    return out


asof_close = load_asof("srct_asof_close")
asof_open = load_asof("srct_asof_open")
ah = defaultdict(list)
for r in pq.read_table(TMP / "out/srct_ah_close.parquet").to_pylist():
    c = r["close"]
    if c["line"] is not None and r["multi"] == "盘1":
        ah[r["sid"]].append(c["line"])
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


def s_of(triple):
    p = norm(*triple)
    return math.log(p[0] / p[2])


def consensus_s(asof_list, t_ref, min_books=10):
    ps = []
    for h, d, a, p in asof_list:
        ps.append(norm(h, d, a))
    if len(ps) < min_books:
        return None, len(ps)
    ph = statistics.median([p[0] for p in ps])
    pd = statistics.median([p[1] for p in ps])
    pa_ = statistics.median([p[2] for p in ps])
    s = ph + pd + pa_
    return math.log(ph / pa_), len(ps)


def t2_verdict(sJC, sT):
    e_f, e_r = abs(sJC - g(sT)), abs(sJC + g(sT))
    if e_f <= TAU_LO and e_r >= TAU_HI:
        v = "forward"
    elif e_r <= TAU_LO and e_f >= TAU_HI:
        v = "reverse"
    elif e_f >= TAU_HI and e_r >= TAU_HI:
        v = "neither"
    else:
        v = "undec"
    return v, round(e_f, 4), round(e_r, 4)


def asof_state(traj, p):
    """竞彩轨迹在时刻 p 的状态（末笔 ≤ p；无则首笔）。"""
    state = None
    for ts, h, d, a in traj:
        if ts <= p:
            state = (h, d, a)
    if state is None:
        state = traj[0][1:4]
    return state


out_rows = []
for mid, r in features.items():
    sid = r["sid"]
    o = {"jc_match_id": mid, "sid": sid, "league_jc": r["league_jc"], "season": r["season"], "kickoff_date": r["kickoff_date"],
         "home_jc": r["home_jc"], "away_jc": r["away_jc"], "home_srct": r["home_srct"], "away_srct": r["away_srct"],
         "tier": r["tier"], "method": r["method"], "strict": r["strict"], "score_check": r["score_check"],
         "lit": r["lit"], "n_name": r["n_name"], "v6_swap": r["v6_swap"], "jc_score": r["jc_score"],
         "score_rel": r["score_rel"], "score_sym": r["score_sym"], "srct_hg": r["srct_hg"], "srct_ag": r["srct_ag"],
         "has_srct_1x2": r["has_srct_1x2"], "srct_comp": r["srct_comp"], "n_had": r["n_had"], "n_hhad": r["n_hhad"],
         "jc_had_close": r["jc_had_close"], "jc_hhad_close": r["jc_hhad_close"],
         "t1": None, "t1_votes": None, "t2_close": None, "t2_close_e": None, "t2_open": None, "t2_open_e": None, "t2": None,
         "t3": None, "ah_line": None, "F": None, "F_by": None, "F_gap_days": None, "F_note": None}
    if not r["has_srct_1x2"]:
        o["F"] = "uncovered"
        out_rows.append(o)
        continue
    j = jc[mid]
    had = j["had_t"]
    hh = j["hhad_t"]
    traj = had or [(x[0], x[1], x[2], x[3]) for x in hh]
    bl = books.get(sid)
    kickoff = bl[0]["kickoff"] if bl and bl[0]["kickoff"] else None
    t_first, t_last = traj[0][0], traj[-1][0]
    gap_days = (kickoff - t_last).total_seconds() / 86400 if kickoff else None
    o["F_gap_days"] = round(gap_days, 2) if gap_days is not None else None
    fresh = gap_days is not None and -1 <= gap_days <= FRESH_SALE_DAYS
    if kickoff is not None:
        kickoff = kickoff.astimezone(timezone.utc)
    # ---- T1 ----
    votes = Counter()
    t1 = None
    if not fresh:
        t1 = "stale"
    elif not had:
        t1 = "no_had"
    elif not lo.get(sid):
        t1 = "no_lo"
    else:
        jcset = {(h, d, a) for _, h, d, a in had}
        for p, H, D, A in lo[sid]:
            p = p.astimezone(timezone.utc)
            if not (t_first - LO_WINDOW_BEFORE <= p <= kickoff + LO_WINDOW_AFTER):
                votes["out_of_window"] += 1
                continue
            if abs(H - A) < 1e-9:
                votes["sym"] += 1
                continue
            h, d, a = asof_state(had, p + LO_TOL)
            f = abs(h - H) < 1e-9 and abs(d - D) < 1e-9 and abs(a - A) < 1e-9
            rv = abs(a - H) < 1e-9 and abs(d - D) < 1e-9 and abs(h - A) < 1e-9
            if not f and not rv:
                f = (H, D, A) in jcset
                rv = (A, D, H) in jcset
                if f or rv:
                    votes["weak"] += 1
            if f and rv:
                votes["both"] += 1
            elif f:
                votes["forward"] += 1
            elif rv:
                votes["reverse"] += 1
            else:
                votes["none"] += 1
        nf, nr = votes["forward"], votes["reverse"]
        if nf and nr:
            t1 = "conflict"
        elif nf:
            t1 = "forward"
        elif nr:
            t1 = "reverse"
        elif votes["none"]:
            t1 = "nomatch"
        else:
            t1 = "symmetric" if votes["sym"] else "no_lo_in_window"
    o["t1"], o["t1_votes"] = t1, dict(votes)
    # ---- T2 ----
    if had:
        sJC_c, sJC_o = s_of(had[-1][1:4]), s_of(had[0][1:4])
        for tag, asof, t_ref, sJC in (("close", asof_close, t_last, sJC_c), ("open", asof_open, t_first, sJC_o)):
            sT, nb = consensus_s(asof.get(sid, []), t_ref)
            if sT is None:
                o[f"t2_{tag}"], o[f"t2_{tag}_e"] = "no_books", (None, None, nb)
                continue
            v, e_f, e_r = t2_verdict(sJC, sT)
            o[f"t2_{tag}"], o[f"t2_{tag}_e"] = v, (e_f, e_r, nb)
        vc, vo = o["t2_close"], o["t2_open"]
        # 判决只认收盘对齐（开盘对齐假反向 7/24,226，只作旁证记在 t2_open）
        if vc in ("forward", "reverse"):
            o["t2"] = vc
        elif vc == "neither":
            o["t2"] = "neither"
        else:
            o["t2"] = "undec"
    else:
        o["t2_close"] = o["t2_open"] = o["t2"] = "no_had"
    # ---- T3 ----
    lines = ah.get(sid, [])
    gl = hh[-1][4] if hh else None
    if lines and gl is not None and fresh:
        med = statistics.median(lines)
        o["ah_line"] = med
        if med <= -T3_LINE:
            o["t3"] = "forward" if gl >= 1 else "reverse" if gl <= -1 else "undec"
        elif med >= T3_LINE:
            o["t3"] = "forward" if gl <= -1 else "reverse" if gl >= 1 else "undec"
        else:
            o["t3"] = "undec"
    else:
        o["t3"] = "n/a"
    # ---- F ----
    if not fresh:
        o["F"], o["F_by"] = "not_comparable", "stale_sp"
    else:
        by = None
        for name in ("t1", "t2", "t3"):
            if o[name] in ("forward", "reverse"):
                by = name
                break
        if by is None:
            # 三件套均无定论：看是否有「neither/conflict」类异常
            if any(o[n] in ("neither", "conflict", "nomatch") for n in ("t1", "t2", "t3")):
                o["F"], o["F_by"] = "inconclusive", None
            else:
                o["F"], o["F_by"] = "undecidable", None
        else:
            vals = {n: o[n] for n in ("t1", "t2", "t3") if o[n] in ("forward", "reverse")}
            if len(set(vals.values())) == 1:
                o["F"], o["F_by"] = o[by], by
            else:
                o["F"], o["F_by"] = "disagree", json.dumps(vals)
    out_rows.append(o)

keys = []
for o in out_rows:
    for k in o:
        if k not in keys:
            keys.append(k)
cols = {}
for k in keys:
    vals = [o.get(k) for o in out_rows]
    nn = [v for v in vals if v is not None]
    if not nn:
        cols[k] = pa.array(vals, pa.null())
        continue
    v0 = nn[0]
    if isinstance(v0, bool):
        cols[k] = pa.array([None if v is None else bool(v) for v in vals], pa.bool_())
    elif isinstance(v0, int):
        cols[k] = pa.array([None if v is None else int(v) for v in vals], pa.int64())
    elif isinstance(v0, float):
        cols[k] = pa.array([None if v is None else float(v) for v in vals], pa.float64())
    else:
        cols[k] = pa.array([None if v is None else json.dumps(v, ensure_ascii=False, default=str) for v in vals], pa.string())
pq.write_table(pa.table(cols), TMP / f"out/census_rows_{TAG}.parquet")
cov = [o for o in out_rows if o["has_srct_1x2"]]
print(f"[{TAG}] covered rows:", len(cov))
print("  T1:", dict(Counter(o["t1"] for o in cov)))
print("  T2 close:", dict(Counter(o["t2_close"] for o in cov)))
print("  T2 open:", dict(Counter(o["t2_open"] for o in cov)))
print("  T2:", dict(Counter(o["t2"] for o in cov)))
print("  T3:", dict(Counter(o["t3"] for o in cov)))
print("  F:", dict(Counter(o["F"] for o in cov)))
print("  F_by:", dict(Counter(o["F_by"] for o in cov)))
print("  F x n_name:", dict(Counter((o["F"], o["n_name"]) for o in cov)))
