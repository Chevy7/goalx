#!/usr/bin/env python
"""E-68 附表 T-02：同书（源T）OU 线约束下的带概率界与 ROI 区间（edge-iterate 票 06）——入库版。

原件=.scratch/ttg-band-20261116/t02_band_bounds.py（2026-11-17 一读，
研究件当时不进 repo）；2026-11-18 edge-correct 票 08 可审查性补齐入库。
改动仅限路径锚定（REPO 根解析+research 库绝对锚定，从 repo 根可复跑），
读数逻辑与原件逐字一致（对账=复跑与冻结读数 diff）。

T-01 的 fair 侧是 Skellam 点估计——均值对、形状错可翻符号（票面反例）。
本件在无形状假设下重做带面读数：源T OU 收盘梯（逐线末笔≤开球〔北京
墙钟口径，E-61 先例〕，srct 各 slot=同一源的线槽，同线跨 slot 由 arg_max
合并）→ 线型语义映射为累计量 F(k)=P(T≥k) 上的线性约束：

- 半线 a.5：F(a+1) ∈ [1−q_u, q_o]（over/under 双侧 EV≤0 的无套利括号）
- 整线 a.0：一对单侧约束 F(a+1) ≤ q_o ∧ F(a) ≥ 1−q_u（push 腿质量未知，
  无对称括号——首跑把整线也当对称括号且 m=max(0,·) 把 under-round 塌成
  点约束，45% 假不可行的根因）
- 四分位 a.25 / a.75：EV 中性量 0.5(F(a)+F(a+1)) / 0.5(F(a+1)+F(a+2))
  ∈ [1−q_u, q_o]（半注两腿的等概率量；票面「连续注额放松界」的线型兑现）

括号=无套利双侧 EV≤0（q=1/(1+w)），非「margin 全压一侧」的对称近似。约束集+
单调性（F(1)≥…≥F(8)）→ 逐带 LP 求 min/max（scipy HiGHS）⇒ [L_B,U_B]；
ROI 区间=[L_B/c_B−1, U_B/c_B−1]（c_B=Σ1/o_k，JC ttg 末笔同 T-01）。
裁决五行按票面逐带落。

内检（恒等门）：纯半/整线 fixture 上 LP 界必须逐位等于 Frechet clamp 界。

约定（实现层，报随行）：
- 「同时」=逐线各自收盘末笔（同书收盘梯），非同一毫秒快照。
- 界依赖外部锚与无套利假设，非真实概率的无条件保证（票面不变量）。
- 连续注额口径：不恢复整数票/税（验证票的事）。

2026-11-18 correctness 批修（票 08，仅呈现层披露增补，计算路径零改动）：
- diag 加 pure_fixtures（纯路径 fixture 数）并 assert 恒等门计数==pure_fixtures×
  带数——lp_identity_checked=16,086 系 fixture×带检查数（6 带），fixture=2,681，
  原句「16,086 fixture」单位虚报。
- diag 加 n_sid_multi_mid（同桥 sid 多 jc_match_id 双入面，行=JC 挂牌非严格
  fixture；jc_match_id 80817/80932 例，冻结面固有不可修）。
复跑对账：json 除新增 diag 两键外逐位一致（见批修 commit）。
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import numpy as np
from scipy.optimize import linprog

# 研究票：docs/ 下脚本不入产品 lint（pyproject ruff exclude=docs）
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.corpus_store import CorpusStore  # noqa: E402
from goalx_backend.data.jc_srct_identity import JC_PROVIDER, JC_SP_DATASET  # noqa: E402

BOARD = HERE
# worktree 下 data/ 为符号链接（主库只读）；research 库从 REPO 锚定（cwd 无关）
RESEARCH_DB = REPO / "data" / "goalx-research.db"

_spec = importlib.util.spec_from_file_location("t01_map", BOARD / "t01_map.py")
t01 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(t01)  # noqa: PGH003 board 件复用（main 有 guard）
BINS = t01.BINS
BANDS = dict(t01.BANDS)
# 带界所需的累计键：闭带 [a,b]=F(a)−F(b+1)；上开=1−F(b)；下开=F(a)。
BAND_F: list[tuple[str, int | None, int | None]] = [
    ("23", 2, 4),
    ("123", 1, 4),
    ("0123", None, 4),  # P(T≤3)=1−F(4)
    ("2345", 2, 6),
    ("45", 4, 6),
    ("67p", 6, None),  # P(T≥6)=F(6)
]
K_MAX = 8  # F 支撑 1..8（不带任何带界需求的更深线弃）


def line_bracket(w_o: float, w_u: float) -> tuple[float, float]:
    """无套利括号：EV 中性量 ∈ [1−q_u, q_o]（双侧 EV≤0；under-round 自然留宽）。"""
    q_o = 1.0 / (1.0 + w_o)
    q_u = 1.0 / (1.0 + w_u)
    return max(0.0, 1.0 - q_u), min(1.0, q_o)


Cons = tuple[str, int, int, float, float]


def line_to_constraint(line: float, lo: float, hi: float) -> Cons | None:
    """线 → 约束描述子（kind, k, k2, lo, hi）：

    - ("pt", k, 0, lo, hi)：半线 a.5 → F(a+1)∈[lo,hi]
    - ("int", k, 0, hi, lo)：整线 a.0 → F(a+1)≤hi ∧ F(a)≥lo（push 腿未知，
      单侧两条；字段复用 (k, k2=0, hi 位, lo 位)）
    - ("pair", k, k2, lo, hi)：四分位 EV 中性量 0.5(F(k)+F(k2))∈[lo,hi]
    返回 None=线型落支撑外/非 .0/.25/.5/.75。
    """
    x = round(line * 4)
    if abs(line * 4 - x) > 1e-9:
        return None  # 网格外线（理论上不存在）
    if x % 4 == 2:  # 半线 a.5 → F(a+1)
        k = x // 4 + 1
        return ("pt", k, 0, lo, hi) if 1 <= k <= K_MAX else None
    if x % 4 == 0:  # 整线 a.0 → F(a+1)≤q_o ∧ F(a)≥1−q_u
        k = x // 4 + 1
        if 1 <= k <= K_MAX:
            return ("int", k, 0, hi, lo)
        return None
    if x % 4 == 1:  # a.25 → 0.5(F(a)+F(a+1))
        k, k2 = x // 4, x // 4 + 1
        return ("pair", k, k2, lo, hi) if 1 <= k and k2 <= K_MAX else None
    # a.75 → 0.5(F(a+1)+F(a+2))
    k, k2 = x // 4 + 1, x // 4 + 2
    return ("pair", k, k2, lo, hi) if 1 <= k and k2 <= K_MAX else None


def clamp_monotone(
    los: dict[int, float], his: dict[int, float]
) -> tuple[dict[int, float], dict[int, float]]:
    """F 非增传播：hi(k)≤hi(k−1)（升序封顶）；lo(k)≥lo(k+1)（降序抬底）。"""
    lo = dict(los)
    hi = dict(his)
    for k in range(2, K_MAX + 1):
        hi[k] = min(hi.get(k, 1.0), hi.get(k - 1, 1.0))
    for k in range(K_MAX - 1, 0, -1):
        lo[k] = max(lo.get(k, 0.0), lo.get(k + 1, 0.0))
    return lo, hi


def band_bounds_clamp(
    lo: dict[int, float], hi: dict[int, float], a: int | None, b: int | None
) -> tuple[float, float]:
    """Frechet clamp 版带界（纯单点线约束的精确解=内检基准）。"""

    def g(d: dict[int, float], k: int, default: float) -> float:
        return d.get(k, default)

    if a is None:
        return max(0.0, 1.0 - g(hi, b, 1.0)), min(1.0, 1.0 - g(lo, b, 0.0))
    if b is None:
        return g(lo, a, 0.0), g(hi, a, 1.0)
    return (
        max(0.0, g(lo, a, 0.0) - g(hi, b, 0.0)),
        min(1.0, g(hi, a, 1.0) - g(lo, b, 0.0)),
    )


def lp_bounds(
    rows_ub: list[tuple[list[float], float]], a: int | None, b: int | None
) -> tuple[float, float] | None:
    """带界 LP：变量 F(1..8)；rows_ub=A_ub·x≤b_ub（含单调性+线约束）。

    返回 (min, max) of F(a)−F(b+1)（上开带=1−F(b) 平移常数处理）；
    不可行 None。半/整线撞 k 时区间已在建行处取交，LP 再无单点冲突。
    """
    n = K_MAX
    a_ub = np.array([r[0] for r in rows_ub], dtype=float)
    b_ub = np.array([r[1] for r in rows_ub], dtype=float)
    bounds = [(0.0, 1.0)] * n

    def obj(aa: int | None, bb: int | None) -> np.ndarray:
        c = np.zeros(n)
        if aa is not None and 1 <= aa <= n:
            c[aa - 1] += 1.0
        if bb is not None and 1 <= bb <= n:
            c[bb - 1] -= 1.0
        return c

    r_min = linprog(obj(a, b), A_ub=a_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if r_min.status == 2:
        return None
    if r_min.status != 0:
        raise RuntimeError(f"LP min 异常 status={r_min.status}")
    r_max = linprog(-obj(a, b), A_ub=a_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if r_max.status != 0:
        raise RuntimeError(f"LP max 异常 status={r_max.status}")
    const = 1.0 if a is None else 0.0  # 上开带 1−F(b)：LP 求 ±F(b) 再平移
    return const + float(r_min.fun), const - float(r_max.fun)


def main() -> None:
    settings = get_settings()
    # ---- 1) T-01 面（JC ttg 末笔 + 桥 + match_features λ anchor）复用 ----
    store = CorpusStore(settings.corpus_root)
    ttg: dict[str, dict] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        p = json.loads(line)
        if not (isinstance(p, dict) and isinstance(p.get("sid"), str)):
            continue
        oh = p.get("payload", {}).get("oddsHistory")
        if not isinstance(oh, dict):
            continue
        lst = oh.get("ttgList")
        if isinstance(lst, list) and lst:
            sl = {
                str(e.get("poolCode")): str(e.get("single"))
                for e in (oh.get("singleList") or [])
                if isinstance(e, dict)
            }
            ttg[p["sid"]] = {"close": lst[-1], "single": sl.get("TTG") == "1"}

    rconn = sqlite3.connect(str(RESEARCH_DB))
    bridge = rconn.execute(
        "select jc_match_id, sid from jc_srct_identity"
        " where tier in ('tier1','tier2','tier4')"
    ).fetchall()
    rconn.close()
    sid_of_mid = dict(bridge)

    dcon = duckdb.connect(
        str(settings.corpus_root / "duckdb" / "corpus.duckdb"), read_only=True
    )
    dcon.execute("SET threads=2")
    mf = {
        r[0]: r
        for r in dcon.execute(
            """
            select sid, league, era, home_goals, away_goals,
                   ou_close_line_med, ah_close_line_med
            from match_features
            where home_goals is not null and away_goals is not null
              and coalesce(admin_excluded, false) = false
              and ou_close_line_med is not null
              and ah_close_line_med is not null
            """
        ).fetchall()
    }

    # ---- 2) 源T OU 收盘梯（全部线型）：逐 (sid,line) 末笔 ≤开球（北京墙钟）----
    ladder = dcon.execute(
        """
        SELECT e.sid, e.line,
               arg_max(
                 struct_pack(
                   wo := e.home_water, wu := e.away_water, t := epoch_ms(e.published_at)
                 ),
                 struct_pack(t := epoch_ms(e.published_at), s := e.source_order)
               ) FILTER (
                 WHERE e.published_at IS NOT NULL
                   AND e.home_water > 0 AND e.away_water > 0
                   AND epoch_ms(e.published_at)
                     <= epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai')
               ) AS cq
        FROM odds_change_event e
        JOIN fixture_universe f ON f.sid = e.sid
        WHERE e.market = 'ou' AND e.line IS NOT NULL
        GROUP BY e.sid, e.line
        HAVING cq IS NOT NULL
        """
    ).fetchall()
    dcon.close()
    raw_ladder: dict[str, list[tuple[float, str, int, int, float, float]]] = (
        defaultdict(list)
    )
    for sid, line, cq in ladder:
        lo, hi = line_bracket(float(cq["wo"]), float(cq["wu"]))
        cons = line_to_constraint(float(line), lo, hi)
        if cons is None:
            continue
        kind, k, k2, v1, v2 = cons
        raw_ladder[sid].append((float(cq["t"]), kind, k, k2, v1, v2))
    # 「同时」近似：梯内最新线时刻 T*，只留末笔年龄 ≤6h 的线——
    # 防陈 slot 尾报价与新鲜线混梯制造假冲突（时点约束冲突诊断的先行收口）。
    FRESH_MS = 6 * 3600 * 1000
    ladder_of: dict[str, list[tuple[str, int, int, float, float]]] = defaultdict(list)
    stale_lines = 0
    for sid, lst in raw_ladder.items():
        t_star = max(r[0] for r in lst)
        kept = [r for r in lst if t_star - r[0] <= FRESH_MS]
        stale_lines += len(lst) - len(kept)
        for _t, kind, k, k2, v1, v2 in kept:
            ladder_of[sid].append((kind, k, k2, v1, v2))

    # ---- 3) 逐场 LP 带界 + 点估计 + c_B ----
    per_fix: list[dict] = []
    pure_fixtures = 0  # F2：纯路径（无四分位）fixture 数——恒等门的真实 fixture 分母
    diag = {
        "ladder_sids": len(ladder_of),
        "stale_lines_dropped_6h": stale_lines,
        "no_ladder": 0,
        "infeasible_ladder": 0,
        "lp_identity_check_diff": 0.0,
        "lp_identity_checked": 0,
    }
    # 单调性 rows：F(k)−F(k+1)≥0 ⇔ −F(k)+F(k+1)≤0（k=1..7）
    mono_rows: list[tuple[list[float], float]] = [
        (
            [-1.0 if j == k - 1 else (1.0 if j == k else 0.0) for j in range(K_MAX)],
            0.0,
        )
        for k in range(1, K_MAX)
    ]
    for mid, snap in ttg.items():
        sid = sid_of_mid.get(mid)
        if sid is None or sid not in mf:
            continue
        _, league, era, hg, ag, ou, ah = mf[sid]
        close = snap["close"]
        odds = []
        ok = True
        for k in BINS:
            o = float(close.get(f"s{k}") or 0)
            if not (o and o > 1.01):
                ok = False
                break
            odds.append(o)
        if not ok:
            continue
        q = [1.0 / o for o in odds]
        lad = ladder_of.get(sid)
        if not lad:
            diag["no_ladder"] += 1
            continue
        rows_ub = list(mono_rows)
        los: dict[int, float] = {}
        his: dict[int, float] = {}
        has_quarter = False  # 四分位（跨 k 耦合）线在场？
        infeasible = False
        for kind, k, k2, v1, v2 in lad:
            if kind == "pt":  # F(k)∈[lo,hi]（半线）
                lo, hi = v1, v2
                los[k] = max(los.get(k, 0.0), lo)
                his[k] = min(his.get(k, 1.0), hi)
                row_lo = [0.0] * K_MAX
                row_hi = [0.0] * K_MAX
                row_lo[k - 1] = -1.0
                row_hi[k - 1] = 1.0
                if lo > hi:
                    infeasible = True
                    break
                rows_ub.append((row_lo, -lo))
                rows_ub.append((row_hi, hi))
            elif kind == "int":  # F(k)≤q_o ∧ F(k−1)≥1−q_u（整线，单侧）
                hi, lo = v1, v2
                k_lo = k - 1  # 下侧落在 F(a)=F(k−1)
                his[k] = min(his.get(k, 1.0), hi)
                if k_lo >= 1:
                    los[k_lo] = max(los.get(k_lo, 0.0), lo)
                row_hi = [0.0] * K_MAX
                row_hi[k - 1] = 1.0
                rows_ub.append((row_hi, hi))
                if k_lo >= 1:
                    row_lo = [0.0] * K_MAX
                    row_lo[k_lo - 1] = -1.0
                    rows_ub.append((row_lo, -lo))
            else:  # pair：0.5(F(k)+F(k2))∈[lo,hi]（四分位）
                lo, hi = v1, v2
                has_quarter = True
                row_lo = [0.0] * K_MAX
                row_hi = [0.0] * K_MAX
                row_lo[k - 1] = -0.5
                row_lo[k2 - 1] = -0.5
                row_hi[k - 1] = 0.5
                row_hi[k2 - 1] = 0.5
                if lo > hi:
                    infeasible = True
                    break
                rows_ub.append((row_lo, -lo))
                rows_ub.append((row_hi, hi))
        if infeasible:
            diag["infeasible_ladder"] += 1
            continue
        lo_c, hi_c = clamp_monotone(los, his)
        if any(
            lo_c.get(k, 0.0) > hi_c.get(k, 1.0) for k in range(1, K_MAX + 1)
        ):
            diag["infeasible_ladder"] += 1
            continue
        lam_h = max(0.05, (float(ou) + float(ah)) / 2)
        lam_a = max(0.05, (float(ou) - float(ah)) / 2)
        tot = t01.total_pmf(lam_h, lam_a)
        bands_f: dict[str, tuple[float, float, float]] = {}
        feasible = True
        for name, a, b in BAND_F:
            res = lp_bounds(rows_ub, a, b)
            if res is None:
                feasible = False
                break
            lo_b, hi_b = res
            if not has_quarter:
                # 恒等门：纯单点线 fixture 上 LP 必须逐位=Frechet clamp
                ref = band_bounds_clamp(lo_c, hi_c, a, b)
                diag["lp_identity_check_diff"] = max(
                    diag["lp_identity_check_diff"],
                    abs(lo_b - ref[0]),
                    abs(hi_b - ref[1]),
                )
                diag["lp_identity_checked"] += 1
            point = sum(t01.bin_prob(tot, k) for k in BANDS[name])
            bands_f[name] = (lo_b, hi_b, point)
        if not feasible:
            diag["infeasible_ladder"] += 1
            continue
        per_fix.append(
            {
                "sid": sid,
                "era": era,
                "league": league,
                "q": q,
                "n_lines": len(lad),
                "bands": bands_f,
            }
        )
        if not has_quarter:
            pure_fixtures += 1

    n = len(per_fix)
    if n == 0:
        raise SystemExit("空面——先诊断桥/梯覆盖")

    # ---- 4) 每带读数：c_B / 点估计 / [L,U] / ROI 区间 / 五行裁决 ----
    band_rows = []
    for name, _a, _b in BAND_F:
        c_b = sum(sum(r["q"][k] for k in BANDS[name]) for r in per_fix) / n
        l_b = sum(r["bands"][name][0] for r in per_fix) / n
        u_b = sum(r["bands"][name][1] for r in per_fix) / n
        point = sum(r["bands"][name][2] for r in per_fix) / n
        roi_lo, roi_hi = l_b / c_b - 1, u_b / c_b - 1
        if c_b >= 1:
            verdict = "c_B≥1 死"
        elif u_b <= c_b:
            verdict = "U_B≤c_B 停该带"
        elif l_b > c_b:
            verdict = "L_B>c_B 进人裁开验证票"
        else:
            verdict = "区间跨零=无法识别"
        band_rows.append(
            {
                "band": name,
                "c_b": round(c_b, 4),
                "poisson_point": round(point, 4),
                "l_b": round(l_b, 4),
                "u_b": round(u_b, 4),
                "roi_interval": [round(roi_lo, 4), round(roi_hi, 4)],
                "verdict": verdict,
            }
        )

    face_mids = [
        (mid, snap) for mid, snap in ttg.items() if sid_of_mid.get(mid) in mf
    ]
    sellable = sum(1 for _m, s in face_mids if s["single"]) / max(1, len(face_mids))
    # F2（2026-11-18 correctness）：恒等门计数单位=fixture×带检查（6 带），
    # 纯路径 fixture 数单独入账并锁 6 倍关系——「16,086 fixture」系单位虚报。
    diag["pure_fixtures"] = pure_fixtures
    assert diag["lp_identity_checked"] == pure_fixtures * len(BAND_F), (
        diag["lp_identity_checked"],
        pure_fixtures,
    )
    # F3：面行=JC 挂牌非严格 fixture（同桥 sid 多 jc_match_id 双入面，如实计数）。
    diag["n_sid_multi_mid"] = sum(
        1 for c in Counter(r["sid"] for r in per_fix).values() if c >= 2
    )
    diag["lp_identity_check_diff"] = round(diag["lp_identity_check_diff"], 12)
    report = {
        "rows": n,
        "diag": diag,
        "mean_ladder_lines": round(sum(r["n_lines"] for r in per_fix) / n, 2),
        "sellable_share": round(sellable, 4),
        "bands": band_rows,
        "notes": [
            "界=源T OU 收盘梯（半/整/四分位全线型）LP 无套利括号，非真实概率无条件保证",
            "连续注额口径；不恢复整数票/税",
            "收盘时刻=北京墙钟 kickoff（E-61 先例）；inplay 泄漏已修（首跑 43% 不可行根因）",
        ],
    }
    (BOARD / "t02-band-bounds.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        json.dumps(
            {k: report[k] for k in ("rows", "diag", "mean_ladder_lines", "sellable_share")},
            ensure_ascii=False,
        )
    )
    for r in band_rows:
        print(r)


if __name__ == "__main__":
    main()
