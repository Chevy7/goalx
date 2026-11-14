#!/usr/bin/env python3
"""E-45 A 线共享解析层（reports-only，只读）。

票 16 先例（bronze sp_history 一场一响应全玩法、latest-row-wins、末笔行
任一档位无效弃锚）+ 票 22 先例（round_stakes 2 元整数化 / 单票税口径 /
_lib.bh_family）适配 U2/U1/U3。零生产改动。

归一化协议（prereg §2.2 冻结）：简单 1/o 同侧归一为主锚；Shin（Štrumbelj
2014 iterated，报告 27 同式）为复读敏感性（只报不判）。
"""

from __future__ import annotations

import datetime as dt
import math
import pickle
from typing import Sequence

import numpy as np

BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"
CACHE = "/Users/chevy/Desktop/code/goalx/.scratch/edge-deep-20261113/research/a-line/e45_cache.pkl"

HAD_KEYS = ("h", "d", "a")
TTG_KEYS = tuple(f"s{i}" for i in range(8))
HAFU_KEYS = ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa")
CRS_KEYS = (
    "s-1sh", "s-1sd", "s-1sa",
    "s00s00", "s00s01", "s00s02", "s00s03", "s00s04", "s00s05",
    "s01s00", "s01s01", "s01s02", "s01s03", "s01s04", "s01s05",
    "s02s00", "s02s01", "s02s02", "s02s03", "s02s04", "s02s05",
    "s03s00", "s03s01", "s03s02", "s03s03",
    "s04s00", "s04s01", "s04s02",
    "s05s00", "s05s01", "s05s02",
)
KEYS_BY_PLAY = {"had": HAD_KEYS, "hhad": HAD_KEYS, "ttg": TTG_KEYS,
                "crs": CRS_KEYS, "hafu": HAFU_KEYS}

# crs 细格 (h,a) ↔ 31 键映射（含三尾格）
CRS_HOME_EXPLICIT = {(1, 0), (2, 0), (2, 1), (3, 0), (3, 1), (3, 2),
                     (4, 0), (4, 1), (4, 2), (5, 0), (5, 1), (5, 2)}
CRS_AWAY_EXPLICIT = {(0, 1), (1, 2), (0, 2), (1, 3), (2, 3), (0, 3),
                     (1, 4), (2, 4), (0, 4), (1, 5), (2, 5), (0, 5)}
CRS_DRAW_EXPLICIT = {(k, k) for k in range(4)}
CELL_TO_KEY = {}
for h, a in CRS_HOME_EXPLICIT:
    CELL_TO_KEY[(h, a)] = f"s{h:02d}s{a:02d}"
for h, a in CRS_AWAY_EXPLICIT:
    CELL_TO_KEY[(h, a)] = f"s{h:02d}s{a:02d}"
for k in range(4):
    CELL_TO_KEY[(k, k)] = f"s{k:02d}s{k:02d}"
KEY_TO_CELL = {v: k for k, v in CELL_TO_KEY.items()}
KEY_TO_CELL["s-1sh"] = ("H",)  # 胜其他（非单一比分格）
KEY_TO_CELL["s-1sd"] = ("D",)
KEY_TO_CELL["s-1sa"] = ("A",)

# U1 复制完备率结构账（prereg §3.3）：(dir, band) 粗格 ↔ crs 细格的解析度
DIR_OF_CELL = {}
for h, a in list(CRS_HOME_EXPLICIT):
    DIR_OF_CELL[(h, a)] = "H"
for h, a in list(CRS_AWAY_EXPLICIT):
    DIR_OF_CELL[(h, a)] = "A"
for k in range(4):
    DIR_OF_CELL[(k, k)] = "D"
BAND_OF_CELL = {(h, a): min(h + a, 7) for (h, a) in DIR_OF_CELL}
DIR_SETS = {"H": CRS_HOME_EXPLICIT, "D": CRS_DRAW_EXPLICIT, "A": CRS_AWAY_EXPLICIT}


def crs_cell_key(hg: int, ag: int) -> str:
    """终盘比分 → crs 31 格结算键。"""
    if hg > ag:
        return CELL_TO_KEY.get((hg, ag), "s-1sh")
    if hg < ag:
        return CELL_TO_KEY.get((hg, ag), "s-1sa")
    return CELL_TO_KEY.get((hg, ag), "s-1sd")


def had_dir(hg: int, ag: int) -> str:
    return "h" if hg > ag else ("a" if hg < ag else "d")


def ttg_band(total: int) -> int:
    return min(total, 7)


def hhad_dir(hg: int, ag: int, goal_line: float) -> str:
    """让球胜平负结算：sign(hg − ag + goalLine)（goalLine 负=主让）。"""
    m = hg - ag + goal_line
    return "h" if m > 1e-9 else ("a" if m < -1e-9 else "d")


def coarse_scores(d: str, b: int, hi: int = 15) -> list[tuple[int, int]]:
    """(dir, band) 粗格的比分集：b≤6 为 h+a=b 的该向比分；b=7 为 h+a≥7。"""
    if d == "H":
        allc = [(h, a) for h in range(hi + 1) for a in range(hi + 1) if h > a]
    elif d == "A":
        allc = [(h, a) for h in range(hi + 1) for a in range(hi + 1) if a > h]
    else:
        allc = [(k, k) for k in range(hi + 1)]
    if b <= 6:
        return [(h, a) for h, a in allc if h + a == b]
    return [(h, a) for h, a in allc if h + a >= 7]


def replication_map() -> tuple[dict[str, tuple[str, int]], dict[str, list[str]]]:
    """crs 31 格 →（dir, band）两腿篮映射 + 完备性分类（prereg §3.3）。

    完备格=其 (dir,band) 粗格比分集经 31 格结算类聚后只含该细格（both-leg
    支付事件恰等于该格比分集）；不完备格=粗格内还有兄弟细格（形状残差），
    逐格带兄弟清单（残差方向=篮在该格命中时同时对兄弟格支付，反之亦然）。
    返回 (basket_map, residual_map)；basket_map 仅含完备格 → (had向, ttg档)。
    """
    basket: dict[str, tuple[str, int]] = {}
    residual: dict[str, list[str]] = {}
    other_key = {"H": "s-1sh", "D": "s-1sd", "A": "s-1sa"}
    by_coarse: dict[tuple[str, int], set[str]] = {}
    for cell, key in CELL_TO_KEY.items():
        by_coarse.setdefault((DIR_OF_CELL[cell], BAND_OF_CELL[cell]), set()).add(key)
    for d in ("H", "D", "A"):
        for b in range(8):
            settle = {crs_cell_key(h, a) for h, a in coarse_scores(d, b)}
            by_coarse.setdefault((d, b), set()).update(settle)
    for (d, b), members in sorted(by_coarse.items()):
        if len(members) == 1:
            only = next(iter(members))
            if only in CELL_TO_KEY.values() or only == other_key[d]:
                basket[only] = (d, b)
    for cell, key in sorted(CELL_TO_KEY.items()):
        if key in basket:
            continue
        d, b = DIR_OF_CELL[cell], BAND_OF_CELL[cell]
        residual[key] = sorted(m for m in by_coarse[(d, b)] if m != key)
    for d, okey in other_key.items():
        if okey in basket:
            continue
        residual.setdefault(okey, []).extend(
            sorted(m for m in by_coarse.get((d, 7), set()) if m != okey))
    residual = {k: v for k, v in residual.items() if v or k in CELL_TO_KEY.values()}
    return basket, residual


# ---------------------------------------------------------------- 归一化

def simple_norm(inv: np.ndarray) -> np.ndarray:
    """简单 1/o 同侧归一（协议主锚）。"""
    return inv / inv.sum()


def shin_probs(odds: np.ndarray) -> np.ndarray | None:
    """Štrumbelj 2014 iterated Shin（报告 27 同式，n 向量）。B<=1 → None。"""
    q = 1.0 / odds
    b = float(q.sum())
    if not b > 1.0 + 1e-9:
        return None

    def probs(z: float) -> np.ndarray:
        return (np.sqrt(z * z + 4.0 * (1.0 - z) * q * q / b) - z) / (2.0 * (1.0 - z))

    lo, hi = 0.0, 0.4
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if float(probs(mid).sum()) > 1.0:
            lo = mid
        else:
            hi = mid
    return probs((lo + hi) / 2.0)


# ---------------------------------------------------------------- 结算/税/整数化

TAX_FREE = 10_000.0
TAX_RATE = 0.20


def net_after_ticket_tax(prize: float, stake: float) -> float:
    """E-31 税墙（prereg §3.2 冻结=单票口径）：单票奖金>1 万全额 20%。"""
    if prize > TAX_FREE:
        prize = prize * (1.0 - TAX_RATE)
    return prize - stake


def round_stakes(weights: Sequence[float], budget: int) -> list[int]:
    """2 元整数化（票 22 原式）：2*round(w*B/2) 银行家舍入 + 残差最大偏差腿归零。"""
    raw = [w * budget for w in weights]
    s = [2 * int(round(x / 2)) for x in raw]
    while sum(s) != budget:
        if sum(s) < budget:
            k = min(range(len(s)), key=lambda i: s[i] - raw[i])
            s[k] += 2
        else:
            k = max(range(len(s)), key=lambda i: s[i] - raw[i])
            s[k] -= 2
    assert all(x > 0 for x in s), f"整数化产出非正注腿: {s}"
    return s


# ---------------------------------------------------------------- 窗口/时代/赛季

ERA_BREAKS = ("2014-10-01", "2019-02-11", "2020-11-01")


def era_of(close_date: str) -> str:
    if close_date < "2019-02-11":
        return "era1(<2019-02-11)"
    if close_date < "2020-11-01":
        return "era2(2019-02-11..2020-11-01)"
    return "era3(>=2020-11-01)"


def season_y0(close_date: str) -> int:
    """自然季（7 月 1 日界，E-07/E-40 惯例）：北京收盘日期 → 季起始年。"""
    y, m = int(close_date[:4]), int(close_date[5:7])
    return y if m >= 7 else y - 1


def window_of_season(y0: int) -> str | None:
    if y0 <= 2021:
        return "search"
    if y0 in (2022, 2023):
        return "validation"
    if y0 in (2024, 2025):
        return "confirmation"
    return None


# 热度带（U3 §4.3 冻结；U1 分格切片同款四带）：<2 / 2–4 / 4–8（含 8）/ >8
HEAT_BANDS = ((0.0, 2.0, "<2"), (2.0, 4.0, "2-4"), (4.0, 8.0, "4-8"), (8.0, 1e9, ">8"))


def heat_band(o: float) -> str:
    if o < 2.0:
        return "<2"
    if o < 4.0:
        return "2-4"
    if o <= 8.0:
        return "4-8"
    return ">8"


# 大赛窗日历（U3 §4.3 ①：欧洲杯/世界杯/洲际大赛赛期日历窗 vs 常规窗）
MAJOR_WINDOWS: tuple[tuple[str, str, str], ...] = (
    ("欧洲杯2016", "2016-06-10", "2016-07-10"),
    ("联合会杯2017", "2017-06-17", "2017-07-02"),
    ("世界杯2018", "2018-06-14", "2018-07-15"),
    ("美洲杯2019", "2019-06-14", "2019-07-07"),
    ("美洲杯2021", "2021-06-13", "2021-07-10"),
    ("欧洲杯2021", "2021-06-11", "2021-07-11"),
    ("非洲杯2022", "2022-01-09", "2022-02-06"),
    ("世界杯2022", "2022-11-20", "2022-12-18"),
    ("亚洲杯2023", "2024-01-12", "2024-02-10"),
    ("非洲杯2023", "2024-01-13", "2024-02-11"),
    ("美洲杯2024", "2024-06-20", "2024-07-14"),
    ("欧洲杯2024", "2024-06-14", "2024-07-14"),
    ("非洲杯2025", "2025-12-21", "2026-01-18"),
)


def major_window(date_str: str) -> str | None:
    for name, lo, hi in MAJOR_WINDOWS:
        if lo <= date_str <= hi:
            return name
    return None


TOP5 = ("英超", "西甲", "意甲", "法甲", "德甲")


def league_tier(league: str) -> str:
    return "五大" if league in TOP5 else "次级"


# ---------------------------------------------------------------- 统计件

MDE80_K = 2.8016  # Z_0.975 + Φ^{-1}(0.80)（03-power-audit-calc 同式）


def qstats(values: Sequence[float]) -> dict[str, float]:
    """分布读数（票 16 同款最近秩分位）：n/mean/se/med/p50/p90/p95/max/min。"""
    v = np.asarray(sorted(values), dtype=float)
    n = len(v)
    if n == 0:
        return {"n": 0}
    out = {
        "n": n,
        "mean": float(v.mean()),
        "se": float(v.std(ddof=1) / math.sqrt(n)) if n >= 2 else float("nan"),
        "min": float(v[0]),
        "p50": float(v[int(0.50 * (n - 1))]),
        "p90": float(v[int(0.90 * (n - 1))]),
        "p95": float(v[int(0.95 * (n - 1))]),
        "max": float(v[-1]),
    }
    out["med"] = out["p50"]
    return out


def one_sided_p(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def bh_family(zs: Sequence[tuple[str, float]], alpha: float = 0.05) -> set[str]:
    """BH（E-32 修订 C：全族含 nan→p=1.0；_lib.bh_family 同式，独立实现防 import 面）。"""
    pv = [(eid, one_sided_p(z) if math.isfinite(z) else 1.0) for eid, z in zs]
    if not pv:
        return set()
    m = len(pv)
    ranked = sorted(pv, key=lambda kv: kv[1])
    k_max = 0
    for i, (_eid, p) in enumerate(ranked, 1):
        if p <= alpha * i / m:
            k_max = i
    return {eid for eid, _p in ranked[:k_max]}


def clustered_mean(rows: Sequence[tuple[object, float]]) -> tuple[float, float, int]:
    """按场聚类均值/SE（_lib.clustered_mean 同式）：rows=(fixture_key, value)。"""
    by_fx: dict[object, list[float]] = {}
    for fx, v in rows:
        by_fx.setdefault(fx, []).append(v)
    per_fx = np.array([float(np.mean(v)) for v in by_fx.values()])
    n = len(per_fx)
    if n < 2:
        return float("nan"), float("nan"), n
    return (float(per_fx.mean()),
            float(per_fx.std(ddof=1) / math.sqrt(n)), n)


# ---------------------------------------------------------------- bronze 装载

def to_sp(value: object) -> float | None:
    if value is None:
        return None
    try:
        v = float(str(value))
    except ValueError:
        return None
    return v if v > 1.0 else None


def parse_score(payload: dict) -> tuple[int, int] | None:
    raw = payload.get("sectionsNo999")
    if not isinstance(raw, str) or ":" not in raw:
        return None
    try:
        return int(raw.split(":")[0]), int(raw.split(":")[1])
    except ValueError:
        return None


def build_cache(verbose: bool = True) -> dict:
    """bronze 单遍 → pickle 缓存：末笔面 + as-of 轨迹（U2 次读数）。

    latest-row-wins（票 16）；末笔行任一档位无效 → 该玩法锚弃（不冒充部分和）；
    结算位 sectionsNo999 取该 sid 诸行最后非空值（461 例重复行不一致实测，
    后行胜出语义）。as-of：对 had 每个事件时刻 t 取各玩法 ≤t 最近行重算 Δ。
    """
    import gzip, json
    from collections import defaultdict

    latest: dict[str, dict] = {}
    n_lines = n_cancel = 0
    dup_rows = 0
    score_fallback: dict[str, tuple[int, int]] = {}
    score_conflict = 0
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            n_lines += 1
            p = r["payload"]
            sid = str(r["sid"])
            if p.get("isCancel"):
                n_cancel += 1
                continue
            sc = parse_score(p)
            if sid in latest:
                dup_rows += 1
            if sc is not None:
                if sid in score_fallback and score_fallback[sid] != sc:
                    score_conflict += 1
                score_fallback[sid] = sc
            latest[sid] = p

    recs: list[dict] = []
    asof_traj: list[dict] = []
    drop_anchor: dict[str, int] = defaultdict(int)
    play_present: dict[str, int] = defaultdict(int)

    for sid, p in latest.items():
        oh = p.get("oddsHistory") or {}
        closes: dict[str, dict] = {}
        for play, lst_key in (("had", "hadList"), ("hhad", "hhadList"),
                              ("ttg", "ttgList"), ("crs", "crsList"), ("hafu", "hafuList")):
            rows = oh.get(lst_key) or []
            if not rows:
                continue
            last = rows[-1]
            keys = KEYS_BY_PLAY[play]
            odds = {}
            for k in keys:
                sp = to_sp(last.get(k))
                if sp is None:
                    odds = None
                    break
                odds[k] = sp
            if odds is None:
                drop_anchor[f"{play}:close"] += 1
                closes[play] = {"rows": rows, "close": None}
                continue
            play_present[play] += 1
            closes[play] = {"rows": rows, "close": odds,
                            "date": str(last.get("updateDate") or ""),
                            "time": str(last.get("updateTime") or "")}
        had = closes.get("had", {}).get("close")
        close_date = closes.get("had", {}).get("date") or ""
        if not close_date:
            ttg_c = closes.get("ttg", {}).get("date") or ""
            crs_c = closes.get("crs", {}).get("date") or ""
            close_date = max(ttg_c, crs_c)
        gl = None
        hh = closes.get("hhad", {}).get("close")
        if hh is not None:
            try:
                gl = float(str(oh.get("hhadList")[-1].get("goalLine")))
            except (TypeError, ValueError):
                gl = None
        singles = {e.get("poolCode"): (None if e.get("single") is None else int(e["single"]))
                   for e in oh.get("singleList") or []}
        recs.append({
            "sid": sid,
            "date": close_date,
            "league": oh.get("leagueAllName") or "",
            "home": oh.get("homeTeamAllName") or "",
            "away": oh.get("awayTeamAllName") or "",
            "score": score_fallback.get(sid),
            "had": had,
            "hhad": hh,
            "hhad_line": gl,
            "ttg": closes.get("ttg", {}).get("close"),
            "crs": closes.get("crs", {}).get("close"),
            "hafu": closes.get("hafu", {}).get("close"),
            "single": singles,
        })

        # ---- U2 次读数：as-of 轨迹（had 事件时刻，各玩法 ≤t 最近行）----
        had_rows = closes.get("had", {}).get("rows") or []
        ttg_rows = closes.get("ttg", {}).get("rows") or []
        crs_rows = closes.get("crs", {}).get("rows") or []
        if not (had_rows and ttg_rows and crs_rows):
            continue

        def row_ts(row: dict) -> tuple[str, str]:
            return (str(row.get("updateDate") or ""), str(row.get("updateTime") or ""))

        ttg_ts = [row_ts(r) for r in ttg_rows]
        crs_ts = [row_ts(r) for r in crs_rows]

        def asof_odds(rows: list[dict], ts_list: list[tuple[str, str]],
                      t: tuple[str, str], keys: tuple[str, ...]) -> tuple[dict | None, tuple[str, str] | None]:
            idx = -1
            for j, ts in enumerate(ts_list):
                if ts <= t:
                    idx = j
                else:
                    break
            if idx < 0:
                return None, None
            out = {}
            for k in keys:
                sp = to_sp(rows[idx].get(k))
                if sp is None:
                    return None, None
                out[k] = sp
            return out, ts_list[idx]

        snaps = []
        prev_had = None
        for hr in had_rows:
            t = row_ts(hr)
            had_t = {}
            for k in HAD_KEYS:
                sp = to_sp(hr.get(k))
                if sp is None:
                    had_t = None
                    break
                had_t[k] = sp
            if had_t is None or had_t == prev_had:
                continue
            prev_had = had_t
            ttg_t, ttg_ts_used = asof_odds(ttg_rows, ttg_ts, t, TTG_KEYS)
            crs_t, crs_ts_used = asof_odds(crs_rows, crs_ts, t, CRS_KEYS)
            if ttg_t is None or crs_t is None:
                continue
            snaps.append({"t": t, "had": had_t, "ttg": ttg_t, "crs": crs_t,
                          "ttg_t": ttg_ts_used, "crs_t": crs_ts_used})
        if snaps:
            asof_traj.append({"sid": sid, "snaps": snaps})

    cache = {
        "recs": recs, "asof": asof_traj,
        "meta": {"n_lines": n_lines, "n_cancel": n_cancel, "dup_rows": dup_rows,
                 "drop_anchor": dict(drop_anchor), "play_present": dict(play_present),
                 "score_conflict": score_conflict, "built": str(dt.date.today())},
    }
    with open(CACHE, "wb") as f:
        pickle.dump(cache, f, protocol=pickle.HIGHEST_PROTOCOL)
    if verbose:
        m = cache["meta"]
        print(f"cache built: lines={m['n_lines']} sids={len(recs)} dup_rows={m['dup_rows']} "
              f"cancel={m['n_cancel']} score_conflict={m['score_conflict']}")
        print(f"play present (close valid): {m['play_present']}")
        print(f"drop anchors: {m['drop_anchor']}")
        print(f"asof matches: {len(asof_traj)} snaps: {sum(len(x['snaps']) for x in asof_traj)}")
    return cache


def load_cache() -> dict:
    import os
    if not os.path.exists(CACHE):
        return build_cache()
    with open(CACHE, "rb") as f:
        return pickle.load(f)


# ---------------------------------------------------------------- π 计算

CRS_DIRS = {
    "H": ("s-1sh", "s01s00", "s02s00", "s02s01", "s03s00", "s03s01", "s03s02",
          "s04s00", "s04s01", "s04s02", "s05s00", "s05s01", "s05s02"),
    "D": ("s-1sd", "s00s00", "s01s01", "s02s02", "s03s03"),
    "A": ("s-1sa", "s00s01", "s00s02", "s00s03", "s00s04", "s00s05",
          "s01s02", "s01s03", "s01s04", "s01s05", "s02s03", "s02s04", "s02s05"),
}
# band 边际：31 格全覆盖划分（7+ 带=Σ_{h+a≥7} 含三尾格——尾格比分主体 ≥7，
# 6:0/0:6 落带 6 的份额不可分=文档化近似；带划分保证 Σ_band π=1 恒等成立）
CRS_BAND_CELLS: dict[int, tuple[str, ...]] = {
    **{k: tuple(key for cell, key in CELL_TO_KEY.items() if BAND_OF_CELL[cell] == k)
       for k in range(7)},
    7: tuple(key for cell, key in CELL_TO_KEY.items() if BAND_OF_CELL[cell] == 7)
       + ("s-1sh", "s-1sd", "s-1sa"),
}


def pi_faces(had: dict | None, ttg: dict | None, crs: dict | None,
             method: str = "simple") -> dict | None:
    """玩法收盘隐含分布（同侧归一）；缺侧=None（该侧 Δ 由调用方跳过）。

    method: simple=1/o 主锚 | shin=复读（Štrumbelj 2014，B<=1 侧 None）。
    """
    def face(odds: dict | None, keys: tuple[str, ...]) -> dict | None:
        if not odds:
            return None
        arr = np.array([odds[k] for k in keys])
        if method == "simple":
            pi = simple_norm(1.0 / arr)
        else:
            pi = shin_probs(arr)
            if pi is None:
                return None
        return {k: float(v) for k, v in zip(keys, pi, strict=True)}

    pi_had = face(had, HAD_KEYS)
    pi_ttg = face(ttg, TTG_KEYS)
    crs_face = face(crs, CRS_KEYS)
    if pi_had is None and pi_ttg is None:
        return None
    if crs_face is None:
        return {"had": pi_had, "ttg": pi_ttg, "crs_dir": None,
                "crs_band": None, "crs_by_key": None}
    crs_by_key = crs_face
    pi_crs_dir = {d: math.fsum(crs_by_key[k] for k in keys) for d, keys in CRS_DIRS.items()}
    pi_crs_band = {b: math.fsum(crs_by_key[k] for k in keys)
                   for b, keys in CRS_BAND_CELLS.items()}
    return {"had": pi_had, "ttg": pi_ttg, "crs_dir": pi_crs_dir,
            "crs_band": pi_crs_band, "crs_by_key": crs_by_key}
