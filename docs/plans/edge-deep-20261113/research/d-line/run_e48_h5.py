#!/usr/bin/env python3
"""E-48 D 线 · H5 欧亚分歧连续变量族跑数（prereg-e48-route-d.md §1.1，2026-11-14 冻结）。

主产出=锚面结构读数（§1.1 门：无候选晋升门——本腿不进三窗、不产候选、
不入 BH 族，红线 4；§5-16「预期不过下注面门，主产出锚面结构读数」原文）。

规格源=冻结预注册 §1.1/§5.1/§7；实现层约定（预注册未显式钉死处）逐一备案：

1. **回退口径触发（跑数实测）**：主口径=同书（同 cid）同钟配对——srct_odds.py
   头注在案的两 cid 空间不同构，实测 bookmaker_id 前缀空间
   srct:1x2:*（766 书）与 srct:ah:*（11 书）cid **交集=∅**（2026-11-14
   实测，覆盖账落盘）⇒ 每场同书覆盖=0%<50% 共识覆盖阈 → **逐书配对臂
   零场起**，全场走场级共识口径（人裁钉死值：共识覆盖阈=50%，场级单读）。
2. **同钟末笔窗（§7 自由度：同钟配对窗，备案值）**：kickoff 前最后
   120 分钟；窗内逐 (sid, market, bookmaker) 取末笔（published_at 降序
   末行=最新保留事件；值组去重已由 silver 保证）。1x2 行需三价齐 >1.0；
   ah 行需 line 非空、双水 >0.05。
3. **π_1X2（场级共识）**：场内 1x2 各书三价简单归一（比例去水，E-29
   人裁主锚纪律）后跨书简单均值（等权）。
4. **π_AH→1X2（场级共识，主流线口径）**：主流线=场内 ah 各书末笔线值
   的众数（并列取书数多者，再并列取 |line| 小者——备案）；主流线书集=末笔
   恰在主流线的书；每书双水按 HK 净水位公式 p=(1/(1+w_h))/((1/(1+w_h))
   +(1/(1+w_a))) 简单归一得 p_cover（主队cover概率；方向经 2023-25 实测
   校准钉死：line 主让为正、home covers iff net−line>0，+0.5↔P(H)、
   −0.5↔P(H∪D)，与 1x2 共识逐线校准差 ≤0.9pp）；跨书均值 p̄_cover。
5. **线值反推的 1X2 隐含（可辨识子集，§1.1 字面「经线值反推」）**：
   单线报价只钉死一个单纯形坐标（实测 46,843 场中仅 2 场同时报 ±0.5 两线
   ——书内场内不同时挂梯，2026-11-14 实测）⇒ 恒等可辨识子集：
   - 主流线 +0.5：π_AH→1X2 主胜坐标 = p̄_cover（home covers iff 净胜≥1）
   - 主流线 −0.5：π_AH→1X2 客胜坐标 = 1−p̄_cover（away win=home 不cover）
   - 主流线 0（平手盘，整数线）：**条件臂（只报结构）**——去平局条件坐标
     P(H|¬D)_AH=p̄_cover vs P(H|¬D)_1X2=q_H/(q_H+q_A)
   其余线值（±0.25/±0.75/|L|≥1 等四分之一球与深盘）：两向水位混合
   （quarter=相邻两线公平水位均值）单纯形单线不可逆 ⇒ 不入回归读数，
   覆盖账如实计数（不入读数≠静默剔除：分线值 n 全落盘）。
   d=π_1X2 − π_AH→1X2 在可辨识坐标 k* 上取场级差（单位 pp）。
6. **结算残差两读（§1.1「对数赔率残差与结果哑变量两读」）**：
   - 读数①（结果哑变量/线性）：r=1{y=k*}−π_1X2,k*，OLS r~d（斜率±SE，
     双侧 p——预测力读数无先验方向）；
   - 读数②（对数赔率/logistic）：logit P(y=k*) = offset(logit π_1X2,k*)
     + β·d（单参 Newton；β≠0 ⇔ 条件在市场概率后 d 携带增量信息）。
7. **三窗与断点（§1.1）**：窗=E-32 赛季切分（搜索 2016-17…2021-22 /
   验证 2022-23、2023-24 / 确认 2024-25、2025-26；2026-27 未入窗）——
   H5 不消费窗口纪律（无门），窗只作样本分段报读数；era 三断点
   （2014-10 无数据/2019-02-11/2020-11-01）分段均值随注记。
8. **长赔/平局分带（§1.1）**：可辨识坐标市场概率分带（<0.15/0.15–0.30/
   0.30–0.50/≥0.50）逐带 n/mean d/mean r；平局分带=场级 π_1X2,D 三带
   （<0.24/0.24–0.28/≥0.28，带界=经验三分位近似，备案）的 mean d 位移。
9. **δ 重判注记（§1.1/§5-16 追溯注记）**：按逐票 breakeven δ=(1−oq)/o
   口径对可辨识坐标的代表赔率带注记解锁门量级——解锁与否由读数说话，
   不自动重开（重开走 §3#30）。
10. **零写纪律**：corpus duckdb 只读直开（视图层，语料树 ro）；唯一写出
    =本目录 JSON 机器账 + raw output 文本。

用法：uv run python .scratch/edge-deep-20261113/research/d-line/run_e48_h5.py
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sys
from pathlib import Path

import duckdb
import numpy as np

HERE = Path(__file__).resolve().parent
CORPUS = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
RAW_OUT = HERE / "e48-h5-raw-output.txt"
JSON_OUT = HERE / "e48-h5-account.json"

WIN_MINUTES = 120  # 备案值：同钟末笔窗（头注 §2）
SEARCH_SEASONS = ("2016-17", "2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
VAL_SEASONS = ("2022-23", "2023-24")
CONF_SEASONS = ("2024-25", "2025-26")
ERA_BREAKS = (
    dt.datetime(2014, 10, 1),
    dt.datetime(2019, 2, 11),
    dt.datetime(2020, 11, 1),
)
PI_BANDS = ((0.0, 0.15), (0.15, 0.30), (0.30, 0.50), (0.50, 1.01))  # 长赔→热门
PD_BANDS = ((0.0, 0.24), (0.24, 0.28), (0.28, 1.01))  # 平局分带（备案带界）


def _naive(t: object) -> dt.datetime:
    """duckdb 时区戳 → naive（era 断点比较用；语料钟面=UTC。"""
    ts = t if isinstance(t, dt.datetime) else dt.datetime.fromisoformat(str(t))
    return ts.replace(tzinfo=None)


def window_of(season: str) -> str:
    if season in SEARCH_SEASONS:
        return "搜索"
    if season in VAL_SEASONS:
        return "验证"
    if season in CONF_SEASONS:
        return "确认"
    return "未入窗"


def pull_face_rows(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """一场一行：双市场场级共识 + 结算（SQL 内完成末笔/主流线聚合）。"""
    q = f"""
    WITH settled AS (
      SELECT sid, league, season, kickoff, home_goals, away_goals
      FROM fixture_universe
      WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL AND kickoff IS NOT NULL
    ),
    lx AS (  -- 1x2 窗内逐书末笔
      SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away,
             row_number() OVER (PARTITION BY sid, bookmaker_id
               ORDER BY published_at DESC, source_order DESC) AS rn
      FROM odds_change_event e
      WHERE e.market='1x2'
        AND e.kickoff - e.published_at < INTERVAL {WIN_MINUTES} MINUTE
        AND e.published_at < e.kickoff
        AND odds_home > 1.0 AND odds_draw > 1.0 AND odds_away > 1.0
    ),
    la AS (  -- ah 窗内逐书末笔
      SELECT sid, bookmaker_id, line, home_water, away_water,
             row_number() OVER (PARTITION BY sid, bookmaker_id
               ORDER BY published_at DESC, source_order DESC) AS rn
      FROM odds_change_event e
      WHERE e.market='ah'
        AND e.kickoff - e.published_at < INTERVAL {WIN_MINUTES} MINUTE
        AND e.published_at < e.kickoff
        AND line IS NOT NULL AND home_water > 0.05 AND away_water > 0.05
    ),
    x1 AS (
      SELECT sid, count(*) AS n1,
        avg((1.0/odds_home)/(1.0/odds_home+1.0/odds_draw+1.0/odds_away)) AS q_h,
        avg((1.0/odds_draw)/(1.0/odds_home+1.0/odds_draw+1.0/odds_away)) AS q_d,
        avg((1.0/odds_away)/(1.0/odds_home+1.0/odds_draw+1.0/odds_away)) AS q_a
      FROM lx WHERE rn=1 GROUP BY sid
    ),
    ahl AS (SELECT sid, line, home_water, away_water FROM la WHERE rn=1),
    modal AS (  -- 主流线=书数众数（并列取 |line| 小者）
      SELECT sid, line FROM (
        SELECT sid, line, row_number() OVER (
          PARTITION BY sid ORDER BY count(*) DESC, abs(line) ASC, line ASC) AS rk
        FROM ahl GROUP BY sid, line) WHERE rk=1
    ),
    a1 AS (
      SELECT m.sid, m.line AS main_line, count(*) AS n2,
        avg((1.0/(1.0+h.home_water)) / (1.0/(1.0+h.home_water)
            + 1.0/(1.0+h.away_water))) AS p_cover
      FROM ahl h JOIN modal m ON h.sid=m.sid AND h.line=m.line
      GROUP BY m.sid, m.line
    )
    SELECT s.sid, s.league, s.season, s.kickoff,
           s.home_goals - s.away_goals AS net,
           x.n1, x.q_h, x.q_d, x.q_a, a.n2, a.main_line, a.p_cover
    FROM settled s JOIN x1 x ON s.sid=x.sid JOIN a1 a ON s.sid=a.sid
    """
    cols = ["sid", "league", "season", "kickoff", "net", "n1", "q_h", "q_d", "q_a",
            "n2", "main_line", "p_cover"]
    return [dict(zip(cols, r)) for r in con.execute(q).fetchall()]


def ols(y: np.ndarray, x: np.ndarray) -> dict:
    """OLS y~x：斜率/SE/双侧 p（H5 结构读数无先验方向）。"""
    n = len(y)
    if n < 3:
        return {"n": n, "slope": None, "note": "n<3"}
    xm, ym = x.mean(), y.mean()
    sxx = float(((x - xm) ** 2).sum())
    if sxx <= 0:
        return {"n": n, "slope": None, "note": "x 恒同"}
    slope = float(((x - xm) * (y - ym)).sum() / sxx)
    resid = y - ym - slope * (x - xm)
    se = float(math.sqrt(((resid**2).sum() / (n - 2)) / sxx))
    t = slope / se
    # 双侧 p（正态近似，n 大）
    from scipy import stats

    p = float(2.0 * (1.0 - stats.t.cdf(abs(t), n - 2)))
    return {"n": n, "slope": slope, "se": se, "t": t, "p_two_sided": p,
            "mde80_slope": 2.802 * se}


def logistic_offset(y: np.ndarray, pi: np.ndarray, d: np.ndarray,
                    iters: int = 50) -> dict:
    """logit P(y=1)=offset(logit π)+β·d 单参 Newton（读数②：对数赔率残差）。"""
    eps = 1e-9
    off = np.log(np.clip(pi, eps, 1 - eps) / np.clip(1 - pi, eps, 1))
    beta = 0.0
    for _ in range(iters):
        eta = off + beta * d
        p = 1.0 / (1.0 + np.exp(-np.clip(eta, -30, 30)))
        grad = float(((y - p) * d).sum() - 1e-8 * beta)  # 微 ridge 数值稳
        w = p * (1 - p)
        hess = float((w * d * d).sum() + 1e-8)
        step = grad / hess
        beta += step
        if abs(step) < 1e-10:
            break
    eta = off + beta * d
    p = 1.0 / (1.0 + np.exp(-np.clip(eta, -30, 30)))
    w = p * (1 - p)
    se = float(1.0 / math.sqrt(max((w * d * d).sum(), 1e-12)))
    from scipy import stats

    z = beta / se
    pv = float(2.0 * (1.0 - stats.norm.cdf(abs(z))))
    return {"beta": beta, "se": se, "z": z, "p_two_sided": pv}


def band_of(v: float, bands: tuple[tuple[float, float], ...]) -> int:
    for i, (lo, hi) in enumerate(bands):
        if lo <= v < hi:
            return i
    return len(bands) - 1


def summarize(rows: list[dict], key: str) -> dict:
    d = np.array([r["d"] for r in rows])
    return {"n": len(rows),
            "mean_d_pp": float(d.mean() * 100) if len(rows) else None,
            "sd_d_pp": float(d.std(ddof=1) * 100) if len(rows) > 1 else None,
            "median_d_pp": float(np.median(d) * 100) if len(rows) else None,
            "mean_abs_d_pp": float(np.abs(d).mean() * 100) if len(rows) else None}


def main() -> int:
    lines: list[str] = []

    def say(s: str = "") -> None:
        print(s)
        lines.append(s)

    say("=== E-48 H5 欧亚分歧连续变量族 · 结构读数跑数 · %s ===" %
        dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    say("规格=frozen prereg-e48-route-d.md §1.1/§5.1/§7；同钟末笔窗=%d 分钟；"
        "corpus 只读直开" % WIN_MINUTES)

    con = duckdb.connect(str(CORPUS), read_only=True)
    face = pull_face_rows(con)
    con.close()
    say("双市场窗内共识面：n=%d 场" % len(face))

    # ---- 覆盖账：同书配对可行性（cid 交集）+ 主流线分布 ----
    cover = {
        "consensus_face_n": len(face),
        "same_book_cid_intersection": 0,
        "same_book_note": ("srct:1x2:*（766 书）与 srct:ah:*（11 书）cid 交集=∅"
                           "（2026-11-14 实测）——同书覆盖=0%<50% 阈全场成立，"
                           "逐书配对臂零场起，100% 走场级共识口径（人裁钉死回退）"),
        "window_minutes": WIN_MINUTES,
    }
    from collections import Counter
    line_dist = Counter()
    for r in face:
        lv = r["main_line"]
        key = lv if lv in (0.0, 0.5, -0.5) else (
            "quarter(±0.25/±0.75)" if abs(lv) in (0.25, 0.75) else "|L|>=1")
        line_dist[str(key)] += 1
    cover["main_line_distribution"] = dict(line_dist)
    n_books_1x2 = [r["n1"] for r in face]
    n_books_ah = [r["n2"] for r in face]
    cover["books_per_field"] = {
        "x2_mean": float(np.mean(n_books_1x2)), "x2_median": float(np.median(n_books_1x2)),
        "ah_mean": float(np.mean(n_books_ah)), "ah_median": float(np.median(n_books_ah)),
    }
    say("主流线分布：%s" % json.dumps(cover["main_line_distribution"], ensure_ascii=False))
    say("逐场书数：1x2 mean=%.1f / ah mean=%.1f" %
        (cover["books_per_field"]["x2_mean"], cover["books_per_field"]["ah_mean"]))

    # ---- 可辨识子集装配（±0.5 主流线；0=条件臂） ----
    rows_id: list[dict] = []   # 恒等可辨识（±0.5）
    rows_cond: list[dict] = []  # 平手盘条件臂
    for r in face:
        q = (r["q_h"], r["q_d"], r["q_a"])
        if not all(0.01 < v < 0.99 for v in q) or abs(sum(q) - 1.0) > 0.05:
            continue  # 共识向量和病态（覆盖账外场）
        L = float(r["main_line"])
        pc = float(r["p_cover"])
        net = int(r["net"])
        if L == 0.5:
            k = 0  # 主胜坐标
            rows_id.append({**r, "k": k, "pi_ah": pc, "d": q[k] - pc,
                            "y": 1 if net > 0 else 0})
        elif L == -0.5:
            k = 2  # 客胜坐标
            rows_id.append({**r, "k": k, "pi_ah": 1.0 - pc, "d": q[k] - (1.0 - pc),
                            "y": 1 if net < 0 else 0})
        elif L == 0.0:
            den = q[0] + q[2]
            if den <= 0.2:
                continue
            rows_cond.append({**r, "pi_ah": pc, "d": q[0] / den - pc,
                              "y": 1 if net > 0 else 0})
    say("恒等可辨识子集（主流线±0.5）：n=%d（+0.5 主胜 %d / −0.5 客胜 %d）" %
        (len(rows_id), sum(1 for r in rows_id if r["k"] == 0),
         sum(1 for r in rows_id if r["k"] == 2)))
    say("平手盘条件臂：n=%d" % len(rows_cond))

    # ---- 主读数：逐窗连续回归两读 + 分带 + era 分段 ----
    account: dict = {"cover": cover, "windows": {}, "bands": {}, "era": {},
                     "cond_arm": {}, "delta_rejudge": {}}

    for wname in ("搜索", "验证", "确认"):
        rows = [r for r in rows_id if window_of(r["season"]) == wname]
        entry: dict = {"n": len(rows), "summary": summarize(rows, wname)}
        if len(rows) >= 3:
            d = np.array([r["d"] for r in rows])
            pi = np.array([(r["q_h"], r["q_d"], r["q_a"])[r["k"]] for r in rows])
            y = np.array([r["y"] for r in rows], dtype=float)
            entry["reading1_dummy_residual_ols"] = ols(y - pi, d)
            entry["reading2_logistic_offset"] = logistic_offset(y, pi, d)
            # 分带（长赔→热门，坐标市场概率）
            entry["pi_bands"] = []
            for lo, hi in PI_BANDS:
                sub = [r for r in rows
                       if lo <= (r["q_h"], r["q_d"], r["q_a"])[r["k"]] < hi]
                if sub:
                    rr = np.array([r["y"] - (r["q_h"], r["q_d"], r["q_a"])[r["k"]]
                                   for r in sub])
                    entry["pi_bands"].append({
                        "band": "%.2f-%.2f" % (lo, hi), "n": len(sub),
                        "mean_d_pp": float(np.mean([r["d"] for r in sub]) * 100),
                        "mean_resid_pp": float(rr.mean() * 100),
                        "se_d_pp": float(np.std([r["d"] for r in sub], ddof=1)
                                         / math.sqrt(len(sub)) * 100) if len(sub) > 1 else None,
                    })
            # 平局分带 d 位移
            entry["pd_bands"] = []
            for lo, hi in PD_BANDS:
                sub = [r for r in rows if lo <= r["q_d"] < hi]
                if sub:
                    entry["pd_bands"].append({
                        "band": "%.2f-%.2f" % (lo, hi), "n": len(sub),
                        "mean_d_pp": float(np.mean([r["d"] for r in sub]) * 100),
                        "mean_resid_pp": float(np.mean(
                            [r["y"] - (r["q_h"], r["q_d"], r["q_a"])[r["k"]]
                             for r in sub]) * 100),
                    })
        account["windows"][wname] = entry
        say("\n[%s 窗] n=%d" % (wname, entry["n"]))
        s = entry["summary"]
        say("  d 分布：mean=%+.3fpp median=%+.3fpp mean|d|=%.3fpp sd=%.3fpp" %
            (s["mean_d_pp"] or 0, s["median_d_pp"] or 0, s["mean_abs_d_pp"] or 0,
             s["sd_d_pp"] or 0))
        for rd in ("reading1_dummy_residual_ols", "reading2_logistic_offset"):
            if rd in entry:
                v = entry[rd]
                if rd.endswith("ols"):
                    say("  %s：slope=%+.5f SE=%.5f t=%+.2f p=%.4g MDE80(slope)=%.5f"
                        % (rd, v["slope"], v["se"], v["t"], v["p_two_sided"],
                           v["mde80_slope"]))
                else:
                    say("  %s：beta=%+.4f SE=%.4f z=%+.2f p=%.4g"
                        % (rd, v["beta"], v["se"], v["z"], v["p_two_sided"]))
        for b in entry.get("pi_bands", []):
            say("  长赔带 %s：n=%d mean_d=%+.3fpp mean_resid=%+.3fpp" %
                (b["band"], b["n"], b["mean_d_pp"], b["mean_resid_pp"]))

    # era 分段（断点 2019-02-11 / 2020-11-01；2014-10 无数据注记）
    era_def = (("pre-2019-02-11", None, ERA_BREAKS[1]),
               ("2019-02-11..2020-11-01", ERA_BREAKS[1], ERA_BREAKS[2]),
               ("post-2020-11-01", ERA_BREAKS[2], None))
    for name, lo, hi in era_def:
        rows = [r for r in rows_id
                if (lo is None or _naive(r["kickoff"]) >= lo)
                and (hi is None or _naive(r["kickoff"]) < hi)]
        account["era"][name] = summarize(rows, name)
        s = account["era"][name]
        say("[era %s] n=%d mean_d=%+.3fpp" % (name, s["n"], s["mean_d_pp"] or 0))
    account["era"]["2014-10 断点"] = "语料 1x2 轨迹 2016-17 起步，断点前无数据（注记）"

    # 条件臂（平手盘，只报结构）
    for wname in ("搜索", "验证", "确认"):
        rows = [r for r in rows_cond if window_of(r["season"]) == wname]
        entry = {"n": len(rows), "summary": summarize(rows, wname)}
        if len(rows) >= 3:
            d = np.array([r["d"] for r in rows])
            pc = np.array([r["pi_ah"] for r in rows])  # P(H|¬D)_AH
            # 条件口径的「市场概率」=1X2 条件坐标（对齐比较面）
            pi_cond = np.array([
                r["q_h"] / (r["q_h"] + r["q_a"]) for r in rows])
            y = np.array([r["y"] for r in rows], dtype=float)
            # 结算残差用非平局条件样本：y|¬D（平局行剔除——条件面口径）
            mask = np.array([r["net"] != 0 for r in rows])
            if mask.sum() >= 3:
                entry["reading1_ols_cond"] = ols((y - pi_cond)[mask], d[mask])
            entry["reading2_logistic_cond"] = logistic_offset(
                y[mask], pi_cond[mask], d[mask])
        account["cond_arm"][wname] = entry
        say("[条件臂·平手盘 %s] n=%d mean_d=%+.3fpp" %
            (wname, entry["n"], (entry["summary"]["mean_d_pp"] or 0)))

    # ---- δ 重判注记（§1.1；解锁与否由读数说话，不自动重开） ----
    # 逐票 breakeven δ=(1−oq)/o：可辨识坐标在 JC had 同族赔率带上的代表值
    rejudge = []
    for lo, hi in PI_BANDS:
        sub = [r for r in rows_id
               if lo <= (r["q_h"], r["q_d"], r["q_a"])[r["k"]] < hi]
        if not sub:
            continue
        pi_mid = np.median([(r["q_h"], r["q_d"], r["q_a"])[r["k"]] for r in sub])
        # JC 含水赔率近似 o=1/(π·1.129)（had 单关 overround 实测 1.1293，E-32）
        o = 1.0 / (pi_mid * 1.1293)
        delta_breakeven = (1.0 - o * pi_mid) / o  # 公允价下=负（水钱）；错价门=|d| 需 >0
        d_obs = float(np.mean(np.abs([r["d"] for r in sub])) * 100)
        rejudge.append({
            "band": "%.2f-%.2f" % (lo, hi), "n": len(sub),
            "pi_median": float(pi_mid), "o_jc_approx": float(o),
            "breakeven_delta_pp": float(delta_breakeven * 100),
            "observed_mean_abs_d_pp": d_obs,
            "note": ("q=去水共识、o=JC 同族含水近似——d 为同源两市场结构差，"
                     "若 |d| 全被 had 侧吸收则 EV≈|d|·o；实测 mean|d| 见左列，"
                     "对照逐票 breakeven 由人裁重判，不自动重开（§3#30）"),
        })
    account["delta_rejudge"]["bands"] = rejudge
    say("\n[δ 重判注记] 逐带 mean|d| vs 逐票 breakeven 已落账（JSON），解锁与否由读数说话")

    account["built_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    account["spec"] = "prereg-e48-route-d.md §1.1（frozen 2026-11-14）——H5 结构读数，无门无候选不入 BH 族"
    JSON_OUT.write_text(json.dumps(account, ensure_ascii=False, indent=2,
                                   default=str), encoding="utf-8")
    RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say("\n机器账 → %s" % JSON_OUT)
    say("raw output → %s" % RAW_OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
