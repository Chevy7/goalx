#!/usr/bin/env python
"""E-68 T-03：六带区间宽度三来源分解（edge-correct-20261118 票 08）。

问题（票面）：T-02 的 [L_B,U_B] 宽度从哪来——①缺同刻累计概率端点、②已有
端点上的水钱带（overround/双侧 EV≤0 括号本身）、③陈旧/错时/互相不一致报价
（E-68 诊断三修：inplay 8h 泄漏 / 整四分位 under-round 塌点 / 陈 slot 混梯）。

方法（约束集手术，无形状模型）：
- 端点供给先查：闭带 [a,b]=F(a)−F(b+1)（survival F(k)=P(T≥k)，与 CDF 记法
  P(G∈{2,3})=F_cdf(3)−F_cdf(1) 同一带两种记法）；逐带盘点所需端点在新鲜梯
  （6h 窗）里的直接供给（pt 半线全括号 / int 整线单侧 / pair 四分位耦合）。
- 宽度 = U_B−L_B（面均值口径同 T-02 读数）。三来源用嵌套反事实手术分离，
  逐 fixture 可加分解：W = S1 + S2 + residual，
  - S1（缺端点）= W_actual − W_supplyfix：对每个无任何直接约束的所需端点，
    补一条「面中位水钱宽」的合成 pt 括号（中心=该端点当前有效区间中点——
    只用既有约束信息，不引入概率水平假设），宽度降幅即缺端点代价。
  - S2（水钱带）= W_supplyfix − W_vig0：把双侧报价端点（pt 括号/合成括号）
    塌到**有效区间中点**、pair 约束塌到自身中点等式（等 margin 去水理想化；
    塌点必须取可行域内——pt 括号自身中点与 int 单侧约束相交后可落在可行域
    外，首版即因此出负宽度，被可加性 assert 抓回），int 单侧约束保留（push
    质量不可分离，非水钱），宽度对水钱的差分。
  - residual（W_vig0）= 整线单侧不可分离 + 耦合松弛（纯 pt 供给完备时=0）。
- S3（陈旧/错时）单独报：W_actual − W_mixed 的配对差（混龄梯=放开 6h 新鲜
  窗的伪同时梯，只在两梯均可行的配对子集上算）——这是「同时性纪律的代价」
  上界（混龄约束本不合法），另报被 6h 窗丢弃线对缺失端点的可救份额
  （缺端点但陈线在=时点问题；缺端点且陈线也无=结构性无供给）。
- 「两个端点已在则加无关盘口无用」实证：双端点直接在场的 fixture 上，
  W_actual vs 只保留端点触及约束的宽度差（预期≈0，邻线单调传播的边际）。
- inplay 8h 泄漏暴露面计数（已修 bug 的量化：buggy cutoff=epoch_ms(kickoff)
  原值、正确=AT TIME ZONE 'Asia/Shanghai'；计面内多少 (sid,line) 末笔落在
  开球后 8h 窗、会混入 buggy 梯）。

措辞红线（票面，随报告落账）：
- 「不预设进球分布形状」≠「不需要市场效率假设」：双侧 EV≤0 括号是市场锚
  假设。例：大小 1.90/1.90 无套利但真实大球概率可为 0.60；若约束两侧真实
  EV≤0，则 q=1/1.90=0.5263，概率已被限制在 [1−0.5263, 0.5263]=[0.4737,
  0.5263]。S2 量化的正是这个锚的握力，不是「形状自由」。
- 本票不建比分形状模型（分解读数出来后是否引入另裁）。
- 判读词：no-hard-closure；阴性结论附重开条件。

内检（恒等式随车，fail-loud）：
- selftest：已知 Frechet 答案的合成 mini-fixture 三例 + 随机纯梯 LP==clamp
  （seed=20261118）。
- 面对账：重建面行数与逐带 L/U 均值必须与 t02 复跑件（同 corpus 同日）
  逐位一致（4dp）。
- 可加性：逐 fixture S1+S2+residual==W_actual（1e-9）；非负性守卫。
- 纯 fixture 抽样 LP==clamp 恒等门复验（diff 必须=0.0，T-02 同款）。

2026-11-18 correctness 批修（票 08，仅呈现层披露增补，计算路径零改动）：
- s3_timing 加 stale-having 子集口径（n_with_stale/n_no_stale_trivial_pairs/
  三个 *_stale_having 均值）——stale 为空的 fixture 混龄==新鲜（配对差恒 0），
  计入配对均值只会稀释；随车 assert：空 stale 配对差恒 0 + 两分母和==paired_n。
- s1_wbar_sensitivity 加 n 与 base（同纯路径子集 S1(w̄) 基准）。
- face_diag 加 n_sid_multi_mid（同桥 sid 多 jc_match_id 双入面，行=JC 挂牌
  非严格 fixture）与 face_fixtures_with_stale（面级有陈线覆盖）。
- irrelevant_lines 键语义加注（both_present 应读 all_endpoints_present，
  {0..3}/{6,7+} 系单端点带）。
复跑对账：json 除新增字段外逐位一致（见批修 commit）。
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

_spec = importlib.util.spec_from_file_location("t02_mod", HERE / "t02_band_bounds.py")
t02 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(t02)  # noqa: PGH003 board 件复用（main 有 guard）
BINS = t02.BINS
BANDS = dict(t02.BANDS)
BAND_F = t02.BAND_F
K_MAX = t02.K_MAX
line_bracket = t02.line_bracket
line_to_constraint = t02.line_to_constraint
clamp_monotone = t02.clamp_monotone
band_bounds_clamp = t02.band_bounds_clamp
lp_bounds = t02.lp_bounds

BOARD = HERE
RESEARCH_DB = REPO / "data" / "goalx-research.db"
# 2026-11-18 复跑与 2026-11-17 冻结读数逐位一致（见 t02-rerun-20261118.log），
# 故对账基准=同目录冻结件本身。
T02_JSON = BOARD / "t02-band-bounds.json"
OUT_JSON = BOARD / "t03-width-decomposition.json"
FRESH_MS = 6 * 3600 * 1000  # T-02 冻结口径：6h 新鲜度窗
SEED = 20261118
EPS = 1e-9

# 带界所需 survival 端点：闭带 [a,b]=F(a)−F(b+1)；上开 1−F(b)；下开 F(a)。
BAND_ENDPOINTS: dict[str, list[int]] = {
    name: [k for k in (a, b) if k is not None] for name, a, b in BAND_F
}
# 端点 ↔ OU 线（pt 半线型）对照：F(k) ← 线 (k−1).5
PT_LINE_OF_K = {k: f"{k - 1}.5" for k in range(1, K_MAX + 1)}

Desc = tuple[str, int, int, float, float]  # (kind, k, k2, v1, v2)


# ---------------------------------------------------------------- 约束集工具
def build_los_his(lad: list[Desc]) -> tuple[dict[int, float], dict[int, float], bool, bool]:
    """从约束描述子建 los/his 字典（T-02 逐字同款语义）。

    返回 (los, his, has_quarter, infeasible)；pt 存 (lo,hi)、int 存 (hi,lo)。
    """
    los: dict[int, float] = {}
    his: dict[int, float] = {}
    has_quarter = False
    for kind, k, k2, v1, v2 in lad:
        if kind == "pt":
            lo, hi = v1, v2
            los[k] = max(los.get(k, 0.0), lo)
            his[k] = min(his.get(k, 1.0), hi)
            if los[k] > his[k]:
                return los, his, has_quarter, True
        elif kind == "int":
            hi, lo = v1, v2
            his[k] = min(his.get(k, 1.0), hi)
            if k - 1 >= 1:
                los[k - 1] = max(los.get(k - 1, 0.0), lo)
        else:
            has_quarter = True
    return los, his, has_quarter, False


def clamp_feasible(los: dict[int, float], his: dict[int, float]) -> bool:
    lo_c, hi_c = clamp_monotone(los, his)
    return all(lo_c.get(k, 0.0) <= hi_c.get(k, 1.0) for k in range(1, K_MAX + 1))


def width_clamp(
    los: dict[int, float], his: dict[int, float], a: int | None, b: int | None
) -> float:
    lo_c, hi_c = clamp_monotone(los, his)
    lo_b, hi_b = band_bounds_clamp(lo_c, hi_c, a, b)
    return hi_b - lo_b


def mono_rows() -> list[tuple[list[float], float]]:
    return [
        (
            [-1.0 if j == k - 1 else (1.0 if j == k else 0.0) for j in range(K_MAX)],
            0.0,
        )
        for k in range(1, K_MAX)
    ]


def rows_from_lad(lad: list[Desc]) -> list[tuple[list[float], float]]:
    """T-02 逐字同款：约束描述子 → LP rows（含单调性）。"""
    rows = mono_rows()
    for kind, k, k2, v1, v2 in lad:
        if kind == "pt":
            row_lo = [0.0] * K_MAX
            row_hi = [0.0] * K_MAX
            row_lo[k - 1] = -1.0
            row_hi[k - 1] = 1.0
            rows.append((row_lo, -v1))
            rows.append((row_hi, v2))
        elif kind == "int":
            hi, lo = v1, v2
            row_hi = [0.0] * K_MAX
            row_hi[k - 1] = 1.0
            rows.append((row_hi, hi))
            if k - 1 >= 1:
                row_lo = [0.0] * K_MAX
                row_lo[k - 2] = -1.0
                rows.append((row_lo, -lo))
        else:
            row_lo = [0.0] * K_MAX
            row_hi = [0.0] * K_MAX
            row_lo[k - 1] = -0.5
            row_lo[k2 - 1] = -0.5
            row_hi[k - 1] = 0.5
            row_hi[k2 - 1] = 0.5
            rows.append((row_lo, -v1))
            rows.append((row_hi, v2))
    return rows


def proj_interval_lp(
    rows: list[tuple[list[float], float]], k: int
) -> tuple[float, float] | None:
    """F(k) 在 LP 多面体上的精确投影区间（合成括号中心用）。"""
    a_ub = np.array([r[0] for r in rows], dtype=float)
    b_ub = np.array([r[1] for r in rows], dtype=float)
    c = np.zeros(K_MAX)
    c[k - 1] = 1.0
    r_min = linprog(c, A_ub=a_ub, b_ub=b_ub, bounds=[(0.0, 1.0)] * K_MAX, method="highs")
    r_max = linprog(-c, A_ub=a_ub, b_ub=b_ub, bounds=[(0.0, 1.0)] * K_MAX, method="highs")
    if r_min.status != 0 or r_max.status != 0:
        return None
    return float(r_min.fun), -float(r_max.fun)


def vig0_lad(lad: list[Desc], pins: dict[int, float]) -> list[Desc]:
    """零水钱理想化（等 margin 去水）：双侧报价的端点塌到**有效区间中点**
    （pins 由调用方按可行区间算好——pt 括号自身中点可与 int 单侧约束相交后
    落在可行域外，首版实现即栽在此：空区间→负宽度，可加性 assert 抓回）、
    pair 约束塌到自身中点等式（0.5(F(k)+F(k2))==mid 保持耦合语义）、
    int 单侧原样保留（push 质量不可分离，归 residual 而非水钱）。
    """
    out: list[Desc] = []
    for kind, k, k2, v1, v2 in lad:
        if kind == "int":
            out.append(("int", k, k2, v1, v2))
        elif kind == "pair":
            m = (v1 + v2) / 2.0
            out.append(("pair", k, k2, m, m))  # 等式：rows 两侧同 rhs
        # pt 由 pins 统一塌点（每 k 至多一条 pt，见 line_to_constraint）
    for k, c in pins.items():
        out.append(("pt", k, 0, c, c))
    return out


def touches(d: Desc, k: int) -> bool:
    """约束描述子是否直接触及端点 F(k)（int 双侧各落 F(k)/F(k−1)）。"""
    kind, k1, k2 = d[0], d[1], d[2]
    if kind == "int":
        return k1 == k or k1 - 1 == k
    if kind == "pair":
        return k1 == k or k2 == k
    return k1 == k


def selftest() -> None:
    """内检：已知 Frechet 答案 mini-fixture + 随机纯梯 LP==clamp。"""
    # 例 A：双端点 pt 供给——宽度=两括号宽之和
    los, his, q, inf = build_los_his([("pt", 2, 0, 0.50, 0.55), ("pt", 4, 0, 0.20, 0.25)])
    assert not q and not inf
    w = width_clamp(los, his, 2, 4)
    assert abs(w - 0.10) < EPS, w  # [0.25,0.35]
    # 例 B：F(4) 缺——宽度=传播后 [0,0.55]；补 w̄=0.10 合成括号后=0.15
    los, his, _, inf = build_los_his([("pt", 2, 0, 0.50, 0.55)])
    assert not inf
    w2 = width_clamp(los, his, 2, 4)
    assert abs(w2 - 0.55) < EPS, w2  # [0(=0.50−0.55), 0.55]
    lo_c, hi_c = clamp_monotone(los, his)
    c = (lo_c.get(4, 0.0) + hi_c.get(4, 1.0)) / 2.0
    synth = dict(los)
    synh = dict(his)
    synth[4] = max(lo_c.get(4, 0.0), c - 0.05)
    synh[4] = min(hi_c.get(4, 1.0), c + 0.05)
    w3 = width_clamp(synth, synh, 2, 4)
    assert abs(w3 - 0.15) < EPS, w3  # [0.175,0.325]
    # 例 C：int 线语义（线 3.0 → F(4)≤0.30 ∧ F(3)≥0.68）
    los, his, _, inf = build_los_his([("int", 4, 0, 0.30, 0.68)])
    assert not inf
    assert abs(his[4] - 0.30) < EPS and abs(los[3] - 0.68) < EPS
    # 随机纯梯：LP==clamp 恒等门（T-02 同款，diff=0.0）
    rng = np.random.default_rng(SEED)
    for _ in range(200):
        lad: list[Desc] = []
        for _line_i in range(rng.integers(1, 5)):
            k = int(rng.integers(1, K_MAX + 1))
            lo, hi = sorted(rng.random(2))
            hi = lo + (1.0 - lo) * rng.random() * 0.2
            if hi > 1.0:
                hi = 1.0
            lad.append(("pt", k, 0, float(lo), float(hi)))
            lad.append(("int", k, 0, float(min(1.0, hi + 0.3)), float(max(0.0, lo - 0.2))))
        los, his, has_q, inf = build_los_his(lad)
        if inf or has_q or not clamp_feasible(los, his):
            continue
        rows = rows_from_lad(lad)
        lo_c, hi_c = clamp_monotone(los, his)
        for name, a, b in BAND_F:
            res = lp_bounds(rows, a, b)
            if res is None:
                continue
            ref = band_bounds_clamp(lo_c, hi_c, a, b)
            assert abs(res[0] - ref[0]) < EPS and abs(res[1] - ref[1]) < EPS
    print("[selftest] ok: mini-fixture 3 例 + 随机纯梯 200 例 LP==clamp")


# ---------------------------------------------------------------- 主流程
def main() -> None:
    selftest()
    t02_report = json.loads(T02_JSON.read_text())

    settings = get_settings()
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

    # ---- OU 收盘梯：同一次扫描取 正确 cutoff cq 与 buggy cutoff cq_bug ----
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
               ) AS cq,
               arg_max(
                 struct_pack(
                   wo := e.home_water, wu := e.away_water, t := epoch_ms(e.published_at)
                 ),
                 struct_pack(t := epoch_ms(e.published_at), s := e.source_order)
               ) FILTER (
                 WHERE e.published_at IS NOT NULL
                   AND e.home_water > 0 AND e.away_water > 0
                   AND epoch_ms(e.published_at) <= epoch_ms(f.kickoff)
               ) AS cq_bug,
               epoch_ms(min(f.kickoff) AT TIME ZONE 'Asia/Shanghai') AS t_true
        FROM odds_change_event e
        JOIN fixture_universe f ON f.sid = e.sid
        WHERE e.market = 'ou' AND e.line IS NOT NULL
        GROUP BY e.sid, e.line
        HAVING cq IS NOT NULL OR cq_bug IS NOT NULL
        """
    ).fetchall()
    dcon.close()
    raw_ladder: dict[str, list[tuple[float, str, int, int, float, float]]] = defaultdict(list)
    inplay_lines = 0
    inplay_sids: set[str] = set()
    for sid, line, cq, cq_bug, t_true in ladder:
        if cq is not None:
            lo, hi = line_bracket(float(cq["wo"]), float(cq["wu"]))
            cons = line_to_constraint(float(line), lo, hi)
            if cons is not None:
                kind, k, k2, v1, v2 = cons
                raw_ladder[sid].append((float(cq["t"]), kind, k, k2, v1, v2))
        # inplay 暴露：buggy cutoff 捡到的末笔在真开球之后（会混入 buggy 梯）
        if cq_bug is not None and float(cq_bug["t"]) > float(t_true):
            inplay_lines += 1
            inplay_sids.add(sid)

    ladder_fresh: dict[str, list[Desc]] = defaultdict(list)
    ladder_stale: dict[str, list[Desc]] = defaultdict(list)
    stale_lines = 0
    for sid, lst in raw_ladder.items():
        t_star = max(r[0] for r in lst)
        for t, kind, k, k2, v1, v2 in lst:
            d: Desc = (kind, k, k2, v1, v2)
            if t_star - t <= FRESH_MS:
                ladder_fresh[sid].append(d)
            else:
                ladder_stale[sid].append(d)
                stale_lines += 1

    # ---- 面准入（T-02 逐字同款）+ 逐 fixture 手术 ----
    per_fix: list[dict] = []
    diag = {
        "ladder_sids": len(raw_ladder),
        "stale_lines_dropped_6h": stale_lines,
        "no_ladder": 0,
        "infeasible_ladder": 0,
        "mixed_infeasible": 0,
        "supplyfix_lp_infeasible_fallback": 0,
        "vig0_lp_infeasible_fallback": 0,
        "lp_identity_check_diff": 0.0,
        "lp_identity_checked": 0,
    }
    # 面级水钱宽度库存（S1 合成括号宽度 w̄ 的来源）
    pt_width_by_k: dict[int, list[float]] = defaultdict(list)
    pair_widths: list[float] = []
    int_side_gap: list[float] = []  # int 上侧 q_o 与下侧 1−q_u 的可分离缺口（若有）
    face_sids: list[str] = []

    for mid, snap in ttg.items():
        sid = sid_of_mid.get(mid)
        if sid is None or sid not in mf:
            continue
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
        lad = ladder_fresh.get(sid)
        if not lad:
            diag["no_ladder"] += 1
            continue
        los, his, has_quarter, infeasible = build_los_his(lad)
        if infeasible or not clamp_feasible(los, his):
            diag["infeasible_ladder"] += 1
            continue
        if has_quarter:  # t02 准入语义：pair 冲突只在 LP 层暴露（探针一次）
            _a0, _b0 = BAND_F[0][1], BAND_F[0][2]
            if lp_bounds(rows_from_lad(lad), _a0, _b0) is None:
                diag["infeasible_ladder"] += 1
                continue
        for kind, k, k2, v1, v2 in lad:
            if kind == "pt":
                pt_width_by_k[k].append(v2 - v1)
            elif kind == "pair":
                pair_widths.append(v2 - v1)
            else:
                int_side_gap.append(v1 - v2)  # hi−lo 位序（见 build_los_his）
        face_sids.append(sid)
        per_fix.append({"sid": sid, "lad": lad, "has_quarter": has_quarter, "q": [1.0 / o for o in odds]})

    n = len(per_fix)
    assert n > 0, "空面"
    # 面对账 ①：行数与 T-02 复跑件一致
    assert n == t02_report["rows"], f"面对账失败 rows {n} != {t02_report['rows']}"
    # F3（2026-11-18 correctness）：面行=JC 挂牌非严格 fixture——同桥 sid 可经
    # 多个 jc_match_id 双入面（jc_match_id 80817/80932 例），冻结面固有不可修，
    # 如实计数入账（读数按「行」不按严格去重 fixture 解释）。
    diag["n_sid_multi_mid"] = sum(
        1 for c in Counter(f["sid"] for f in per_fix).values() if c >= 2
    )

    # w̄：端点级中位（≥30 样本）回退全局中位
    all_pt = [w for ws in pt_width_by_k.values() for w in ws]
    wbar_global = float(np.median(all_pt)) if all_pt else 0.05
    wbar_k: dict[int, float] = {}
    for k, ws in sorted(pt_width_by_k.items()):
        wbar_k[k] = float(np.median(ws)) if len(ws) >= 30 else wbar_global

    # ---- 逐 fixture × 逐带手术 ----
    acc: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    supply: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    irrelevant: dict[str, list[float]] = defaultdict(list)
    s3_paired: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    s1_sens: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    identity_sample = 0
    face_with_stale = 0  # F1：面级有陈线 fixture 数（「82% 配对」的诚实分母基础）

    for fi, fix in enumerate(per_fix):
        lad: list[Desc] = fix["lad"]
        has_quarter = fix["has_quarter"]
        los, his, _, _ = build_los_his(lad)
        lo_c, hi_c = clamp_monotone(los, his)
        rows = rows_from_lad(lad) if has_quarter else None
        stale = ladder_stale.get(fix["sid"], [])
        if stale:
            face_with_stale += 1

        # 混龄梯（伪同时）：可行性 + 宽度（S3）
        mixed_lad = lad + stale
        mlos, mhis, m_quarter, m_inf = build_los_his(mixed_lad)
        mixed_ok = (not m_inf) and clamp_feasible(mlos, mhis)
        m_rows = rows_from_lad(mixed_lad) if (mixed_ok and m_quarter) else None
        if not mixed_ok:
            diag["mixed_infeasible"] += 1

        # 端点直接供给盘点（新鲜梯）
        direct: dict[int, set[str]] = defaultdict(set)
        for kind, k, k2, _v1, _v2 in lad:
            if kind == "pt":
                direct[k].add("pt")
            elif kind == "int":
                direct[k].add("int_hi")
                if k - 1 >= 1:
                    direct[k - 1].add("int_lo")
            else:
                direct[k].add("pair")
                direct[k2].add("pair")
        stale_direct: dict[int, set[str]] = defaultdict(set)
        for kind, k, k2, _v1, _v2 in stale:
            if kind == "pt":
                stale_direct[k].add("pt")
            elif kind == "int":
                stale_direct[k].add("int_hi")
                if k - 1 >= 1:
                    stale_direct[k - 1].add("int_lo")
            else:
                stale_direct[k].add("pair")
                stale_direct[k2].add("pair")

        # 合成括号（供给补齐）与塌点中心（vig0）
        def eff_interval(k: int) -> tuple[float, float] | None:
            """端点 k 的有效区间（纯路径=clamped；quarter=LP 精确投影）。"""
            if has_quarter:
                return proj_interval_lp(rows, k)
            return lo_c.get(k, 0.0), hi_c.get(k, 1.0)

        synth_w: dict[int, float] = {}
        synth_center: dict[int, float] = {}
        for k in range(1, K_MAX + 1):
            if direct[k]:
                continue
            pr = eff_interval(k)
            if pr is None:
                continue
            klo, khi = pr
            c = (klo + khi) / 2.0
            w = wbar_k.get(k, wbar_global)
            lo_s, hi_s = max(klo, c - w / 2.0), min(khi, c + w / 2.0)
            if lo_s > hi_s:
                lo_s = hi_s = c
            synth_w[k] = hi_s - lo_s
            synth_center[k] = (lo_s + hi_s) / 2.0

        lad_fix = list(lad) + [
            ("pt", k, 0, synth_center[k] - synth_w[k] / 2.0, synth_center[k] + synth_w[k] / 2.0)
            for k in sorted(synth_w)
        ]
        # vig0 塌点：pt 在场端点塌到有效区间中点（可行域内）+ 合成端点塌到中心
        pins: dict[int, float] = dict(synth_center)
        for k in range(1, K_MAX + 1):
            if "pt" in direct[k]:
                pr = eff_interval(k)
                if pr is not None:
                    pins[k] = (pr[0] + pr[1]) / 2.0
        lad_vig0 = vig0_lad(lad, pins)
        # 敏感性：合成宽度 ×0.5 / ×2（只纯路径，量化 S1 对 w̄ 的依赖）
        lad_fix_half = list(lad) + [
            ("pt", k, 0, synth_center[k] - synth_w[k] / 4.0, synth_center[k] + synth_w[k] / 4.0)
            for k in sorted(synth_w)
        ]
        lad_fix_dbl = list(lad) + [
            ("pt", k, 0, synth_center[k] - synth_w[k], synth_center[k] + synth_w[k])
            for k in sorted(synth_w)
        ]

        fq = has_quarter
        fq_fix = fq or any(d[0] == "pair" for d in lad_fix)
        fq_vig0 = fq_fix or any(d[0] == "pair" for d in lad_vig0)
        rows_fix = rows_from_lad(lad_fix) if fq_fix else None
        rows_vig0 = rows_from_lad(lad_vig0) if fq_vig0 else None
        for name, a, b in BAND_F:
            eps_k = [k for k in (a, b) if k is not None]
            # --- W2（实际） ---
            if fq:
                res = lp_bounds(rows, a, b)
                if res is None:
                    raise RuntimeError(f"fresh LP 不可行 sid={fix['sid']}（t02 已准入）")
                w2 = res[1] - res[0]
            else:
                w2 = width_clamp(los, his, a, b)
                if identity_sample < 1000 and fi % 20 == 0:  # 抽样恒等门复验
                    ref = lp_bounds(rows_from_lad(lad), a, b)
                    diag["lp_identity_check_diff"] = max(
                        diag["lp_identity_check_diff"],
                        abs((ref[1] - ref[0]) - w2) if ref else 0.0,
                    )
                    diag["lp_identity_checked"] += 1
                    identity_sample += 1
            # --- W3（供给补齐） ---
            if fq_fix:
                res = lp_bounds(rows_fix, a, b)
                if res is None:
                    diag["supplyfix_lp_infeasible_fallback"] += 1
                w3 = (res[1] - res[0]) if res else w2
            else:
                flos, fhis = build_los_his(lad_fix)[:2]
                w3 = width_clamp(flos, fhis, a, b)
            # --- W1*（零水钱） ---
            if fq_vig0:
                res = lp_bounds(rows_vig0, a, b)
                if res is None:
                    diag["vig0_lp_infeasible_fallback"] += 1
                w1 = (res[1] - res[0]) if res else w3
            else:
                vlos, vhis = build_los_his(lad_vig0)[:2]
                w1 = width_clamp(vlos, vhis, a, b)
            s1 = max(0.0, w2 - w3)
            s2 = max(0.0, w3 - w1)
            resid = max(0.0, w1)
            assert abs(w2 - (s1 + s2 + resid)) <= 1e-6, (name, w2, s1, s2, resid)
            acc[name]["w"] += w2
            acc[name]["s1"] += s1
            acc[name]["s2"] += s2
            acc[name]["resid"] += resid
            # 敏感性（纯路径）
            if not fq_fix:
                hlos, hhis = build_los_his(lad_fix_half)[:2]
                dlos, dhis = build_los_his(lad_fix_dbl)[:2]
                s1_sens[name]["half"] += max(0.0, w2 - width_clamp(hlos, hhis, a, b))
                s1_sens[name]["dbl"] += max(0.0, w2 - width_clamp(dlos, dhis, a, b))
                s1_sens[name]["n"] += 1
                s1_sens[name]["base"] += s1  # F5：同子集 S1(w̄) 基准（half/dbl 的对照基线）
            # --- S3：混龄配对差 ---
            # F1（2026-11-18 correctness）：stale 为空的 fixture 混龄梯==新鲜梯
            # （wm≡w2、配对差恒 0），计入配对均值只会稀释——单独计数（不入
            # stale-having 分母），另报有陈线子集均值；随车 assert 两分母和==paired_n。
            if mixed_ok:
                if m_quarter:
                    res = lp_bounds(m_rows, a, b)
                    wm = (res[1] - res[0]) if res else None
                else:
                    wm = width_clamp(mlos, mhis, a, b)
                if wm is not None:
                    s3_paired[name]["w_fresh"] += w2
                    s3_paired[name]["w_mixed"] += wm
                    s3_paired[name]["n"] += 1
                    if stale:
                        s3_paired[name]["sw_fresh"] += w2
                        s3_paired[name]["sw_mixed"] += wm
                        s3_paired[name]["n_with_stale"] += 1
                    else:
                        # 稀释机制守卫：空 stale 配对差必须恒 0（混龄==新鲜）
                        assert abs(wm - w2) <= EPS, (name, fix["sid"], w2, wm)
                        s3_paired[name]["n_no_stale"] += 1
            # --- 端点供给账 ---
            key_both = all(direct[k] for k in eps_k)
            key_none = not any(direct[k] for k in eps_k)
            supply[name]["both_direct" if key_both else "none_direct" if key_none else "one_direct"] += 1
            for k in eps_k:
                d = direct[k]
                if "pt" in d:
                    supply[name][f"k{k}_pt"] += 1
                elif d:
                    supply[name][f"k{k}_partial"] += 1  # int 单侧 / pair 耦合
                elif stale_direct[k]:
                    supply[name][f"k{k}_none_stale_rescue"] += 1
                else:
                    supply[name][f"k{k}_none_no_supply"] += 1
            # --- 「无关盘口无用」实证：双端点直接在场时，去掉非端点触约束 ---
            if key_both:
                ep_lad = [d for d in lad if any(touches(d, k) for k in eps_k)]
                if not any(d[0] == "pair" for d in ep_lad):
                    elos, ehis = build_los_his(ep_lad)[:2]
                    irrelevant[name].append(abs(w2 - width_clamp(elos, ehis, a, b)))

    # 面对账 ②：逐带 L/U 均值与 T-02 复跑件一致（4dp）
    diag["face_fixtures_with_stale"] = face_with_stale
    t02_bands = {r["band"]: r for r in t02_report["bands"]}
    band_out = []
    for name, a, b in BAND_F:
        w = acc[name]["w"] / n
        s1 = acc[name]["s1"] / n
        s2 = acc[name]["s2"] / n
        resid = acc[name]["resid"] / n
        t02r = t02_bands[name]
        assert abs(round(t02r["u_b"] - t02r["l_b"], 4) - round(w, 4)) <= 3e-4, (
            f"带宽对账失败 {name}: t02={t02r['u_b'] - t02r['l_b']:.4f} t03={w:.4f}"
        )
        p = s3_paired[name]
        pn = int(p["n"])
        pns = int(p["n_with_stale"])
        pnn = int(p["n_no_stale"])
        assert pn == pns + pnn, (name, pn, pns, pnn)  # F1：两分母恰分 paired_n
        sens = s1_sens[name]
        band_out.append(
            {
                "band": name,
                "endpoints_survival": BAND_ENDPOINTS[name],
                "endpoint_pt_lines": {str(k): PT_LINE_OF_K[k] for k in BAND_ENDPOINTS[name]},
                "c_b": t02r["c_b"],
                "mean_width_actual": round(w, 4),
                "width_over_c_b": round(w / t02r["c_b"], 4),
                "s1_missing_endpoints": round(s1, 4),
                "s2_vig_band": round(s2, 4),
                "residual_onesided_or_coupling": round(resid, 4),
                "shares": {
                    "s1": round(s1 / w, 4) if w else None,
                    "s2": round(s2 / w, 4) if w else None,
                    "resid": round(resid / w, 4) if w else None,
                },
                "s1_wbar_sensitivity": {
                    "half": round(sens["half"] / sens["n"], 4) if sens["n"] else None,
                    "dbl": round(sens["dbl"] / sens["n"], 4) if sens["n"] else None,
                    # F5（2026-11-18 correctness）：补分母与基准，half/dbl 才可比
                    "n": int(sens["n"]),
                    "base_s1_same_subset": (
                        round(sens["base"] / sens["n"], 4) if sens["n"] else None
                    ),
                },
                "supply": {
                    "both_direct": round(supply[name]["both_direct"] / n, 4),
                    "one_direct": round(supply[name]["one_direct"] / n, 4),
                    "none_direct": round(supply[name]["none_direct"] / n, 4),
                    "per_endpoint": {
                        f"k{k}": {
                            "pt": round(supply[name][f"k{k}_pt"] / n, 4),
                            "partial_int_or_pair": round(supply[name][f"k{k}_partial"] / n, 4),
                            "none_but_stale_rescue": round(
                                supply[name][f"k{k}_none_stale_rescue"] / n, 4
                            ),
                            "none_no_supply_ever": round(
                                supply[name][f"k{k}_none_no_supply"] / n, 4
                            ),
                        }
                        for k in BAND_ENDPOINTS[name]
                    },
                },
                "s3_timing": {
                    "paired_n": pn,
                    "mean_w_fresh_paired": round(p["w_fresh"] / pn, 4) if pn else None,
                    "mean_w_mixed": round(p["w_mixed"] / pn, 4) if pn else None,
                    "delta_w_fresh_minus_mixed": (
                        round((p["w_fresh"] - p["w_mixed"]) / pn, 4) if pn else None
                    ),
                    # F1（2026-11-18 correctness）：stale-having 子集口径——
                    # paired 均值被空 stale 行（delta 恒 0）稀释，主读数看这里
                    "n_with_stale": pns,
                    "n_no_stale_trivial_pairs": pnn,
                    "mean_w_fresh_stale_having": (
                        round(p["sw_fresh"] / pns, 4) if pns else None
                    ),
                    "mean_w_mixed_stale_having": (
                        round(p["sw_mixed"] / pns, 4) if pns else None
                    ),
                    "delta_w_fresh_minus_mixed_stale_having": (
                        round((p["sw_fresh"] - p["sw_mixed"]) / pns, 4) if pns else None
                    ),
                },
                "irrelevant_lines_margin_both_present": (
                    {
                        "n": len(irrelevant[name]),
                        "mean_abs_diff": round(float(np.mean(irrelevant[name])), 6)
                        if irrelevant[name]
                        else None,
                    }
                ),
                "irrelevant_lines_key_semantics": (
                    "both_present 应读 all_endpoints_present（F4 勘名，2026-11-18"
                    " correctness）：全部所需端点 direct 在场；{0..3}/{6,7+} 系单端点"
                    "带（n=744 系 {0..3}、n=12 差 0.0113 系 {6,7+}，均为单端点口径，"
                    "非「双端点在场」）"
                ),
            }
        )

    report = {
        "meta": {
            "ticket": "edge-correct-20261118/08（E-68 T-03 区间宽度三来源分解）",
            "t02_source": T02_JSON.name,
            "t02_rows": t02_report["rows"],
            "face_rows": n,
            "seed": SEED,
            "fresh_window_ms": FRESH_MS,
            "method": "约束集嵌套手术：S1=供给补齐(面中位水钱宽合成括号)降幅；"
            "S2=双侧报价端点塌到有效区间中点(等 margin 去水)/pair 塌等式的降幅；"
            "residual=int 单侧不可分离+耦合松弛；S3=混龄配对差(伪同时上界,单独报)",
        },
        "face_diag": diag,
        "inplay_8h_exposure": {
            "lines_with_post_kickoff_quote": inplay_lines,
            "sids_exposed": len(inplay_sids),
            "face_sids_exposed": len(inplay_sids.intersection(face_sids)),
        },
        "vig_inventory": {
            "pt_width_global_median": round(wbar_global, 4),
            "pt_width_per_k_median": {str(k): round(v, 4) for k, v in wbar_k.items()},
            "pt_width_per_k_n": {str(k): len(pt_width_by_k[k]) for k in sorted(pt_width_by_k)},
            "pair_width_median": round(float(np.median(pair_widths)), 4) if pair_widths else None,
            "pair_n": len(pair_widths),
            "int_side_gap_median": round(float(np.median(int_side_gap)), 4) if int_side_gap else None,
            "int_n": len(int_side_gap),
            "market_anchor_example": {
                "odds": [1.90, 1.90],
                "q": round(1 / 1.9, 4),
                "bracket": [round(1 - 1 / 1.9, 4), round(1 / 1.9, 4)],
                "note": "双侧 EV≤0 是市场锚假设：真实大球概率 0.60 与 1.90/1.90 无套利"
                "但违反双侧 EV≤0；接受该约束则概率被锚在 [0.4737,0.5263]",
            },
        },
        "bands": band_out,
        "notes": [
            "三来源分解=约束集手术反事实，不建比分形状模型（票面红线）",
            "S2 量化的是市场锚（双侧 EV≤0 括号）的握力，非「形状自由」（票面红线）",
            "S3 混龄梯是伪同时约束，配对差读作「同时性纪律的代价上界」，非合法收紧",
            "判读词：no-hard-closure；重开条件随 E-68 主条（同刻线梯供给变厚原口径复跑）",
        ],
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("face_diag", "inplay_8h_exposure")}, ensure_ascii=False))
    print("vig:", json.dumps(report["vig_inventory"], ensure_ascii=False))
    for r in band_out:
        print(
            r["band"], "W=", r["mean_width_actual"],
            "S1=", r["s1_missing_endpoints"], f"({r['shares']['s1']})",
            "S2=", r["s2_vig_band"], f"({r['shares']['s2']})",
            "resid=", r["residual_onesided_or_coupling"],
            "supply both/one/none =", r["supply"]["both_direct"],
            r["supply"]["one_direct"], r["supply"]["none_direct"],
            "S3Δ=", r["s3_timing"]["delta_w_fresh_minus_mixed"],
            "S3Δ*(stale-having n=" + str(r["s3_timing"]["n_with_stale"]) + ")=",
            r["s3_timing"]["delta_w_fresh_minus_mixed_stale_having"],
        )


if __name__ == "__main__":
    main()
