#!/usr/bin/env python3
"""票 13 · 路线 A 运行期判读——三窗跑数驱动（Seam 3 研究脚本，票 10 工具链之上）。

规格=冻结预注册 prereg-route-a.md（唯一规格来源，2026-11-12 人裁冻结）。
本脚本零新增规格自由度；实现层约定（预注册未显式钉死处）逐一备案于本头：

1. **消融序**：① 市场基线（p̂=q，零参数）→ ② +surprise_diff_hl10 →
   ③a +4 对手调整 npxG 差特征（②特征保留，逐层只加不改）。
   ③b=规格注册不判读（票 10 覆盖账：非点球进球可派生覆盖率 0%<70%，
   不进读数族不耗 BH 自由度）；④=门控未触发不进（门=②/③a 验证窗 BH
   校正后单侧 p<0.05，§2④——由本跑验证窗读数机械判定）。
2. **窗口**（§4.1 写死）：搜索 2016/17–2021/22 / 验证 2022/23–2023/24 /
   确认 2024/25–2025/26，按语料 season 键归属（与票 10 覆盖账同键）；
   2015/16=热身（只供热特征史，不入拟合面）；2026/27 不入窗。
   **embargo（实现约定备案）**：窗界=搜索|验证、验证|确认两侧各 14 日，
   边界点取两窗相邻末/首 kickoff 的中点（E-32 修订 D「特征窗半宽」精神；
   本线特征严格 PIT，embargo=冗余保险，prereg §4.1「两侧 14 日」的中点式
   实现）；embargo 场次弃用（训练+读数全不入）。
3. **τ 选择**（§1.3 写死）：每步独立，τ∈{0.05,0.10,0.20}，开发窗 28 日
   expanding 月滚前瞻 CV，逐场合并 mean log-loss 最小者（并列取更小 τ，
   收缩更强侧——备案）；z 标准化=开发窗均值/sd 冻结（各步统计量随验证
   产物落盘，确认窗原样复用，§1.3「冻结后不再更新」的机械保证）；验证窗
   读数前冻结、确认窗沿用。CV 折点表从 DEV_START(2016-08-01) 起 28 日
   推进；搜索窗实际末场 2022-07-31 23:30（dev 折表终点随之——骨架
   DEV_END=2022-06-30 为近似界，开发窗=赛季全集按数据实况取全程，非规格
   变更）。
4. **refit 节奏**（§1.3 写死）：28 日网格自 DEV_START 连续推进（实现约定
   备案：CV 折表与 refit 网格同一锚），段内场次用当前参数出预测，训练面
   =拟合面内 kickoff 严格早于网格点的一切场次（expanding，跨窗）；确认窗
   模型=以「搜索+验证」为训练窗的**单次** refit（τ 沿用各步冻结值），
   确认窗内只出预测不更新参数。
5. **主读数**（§5.1 写死）：逐场 log-loss 差（步 k vs k−1，配对），单侧
   配对 t 主判（改善方向）+DM(滞后1) 共报+RPS 差同口径共报（只报不判）；
   BH 族 m₁={②,③a}×{英伦合并,E1,E0,SC0}=8（③b/④ 机械剔除留痕）；
   n<2 或 SE 不可算者 p=1.0 入族（E-32 修订 C 先例）；每读附 n/均值差/
   SE/MDE₈₀=2.802·SE。确认窗族 m₂ 分母仍取 m₁ 全集=8。
6. **次读数**（§5.2 写死）：k*=argmax p̂_k·o_SP,k，p̂·o>1.00 下注（1.02/
   1.05 共报），单位注额净收益率 Σ(o·1{胜}−1)/n_sel，op−1 口径不重复扣
   水（总账 §1）；n_sel≥100 才报 CI；确认窗为主报面、验证窗可探。
   o_SP=JC had SP 末笔三向（与 q 同价面）。
7. **锚敏感性臂**（§5.3）：q 换 Shin 去水（JC SP 同价）与 fdhist psc 收盘
   简单归一（corpus match_features.psc_*；2526 段 FD 断点陈旧 PSC 注记）
   重出主读数（只报不判）。**臂的实现口径（备案）**：特征不变（② 过去
   比赛锚仍=JC SP 主口径），仅当前场基线 q 换臂；τ 沿用主口径各步冻结值
   （§1.3 τ 按消融步选、不按臂选）；psc 臂行集=psc 在场行（训练面同步
   收缩）。Shin 式=edge-audit-20261109 独立复算实现同式（二分解 z）。
8. **确认窗 holdout 纪律**（§4.2 写死）：两段式——--stage validation 产
   出验证窗读数+gate 判定先行落盘（读前落账）；--stage confirmation 读
   validation 产物 gate=PASS 才消费（一次性：存活读数=主+次+锚臂），FAIL
   则拒绝并记「确认窗未消费」。
9. 主切片=英伦合并（存活/死亡在此面判）；逐季分解=停止条件 §6.1(a) 诊断
   （非读数族）；逐队贡献分解仅在出现存活读数后按 §6.1(b) 补做。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "10-feature-surface"))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

import build_face as bf  # noqa: E402
import fit_route_a as fra  # noqa: E402
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
EMBARGO_DAYS = 14  # prereg §4.1 写死
ALPHA = 0.05  # prereg §5.1 单侧 0.05
MDE80_K = 2.802  # prereg §5.1/§7
REFIT_DAYS = fra.REFIT_STEP_DAYS
M1_FAMILY = 8  # m₁={②,③a}×4 切片（③b/④ 机械剔除留痕）
SLICES = bf.SLICES  # 英伦合并/E1英冠/E0英超/SC0苏超
STEP_FEATURES: dict[str, tuple[str, ...]] = {
    "②": ("surprise_diff_hl10",),
    "③a": ("surprise_diff_hl10", *bf.FEATURES_3A),
}
STEP_ORDER = ("②", "③a")
ARMS = ("main", "shin", "psc")
REPORTS = HERE.parents[1] / "reports"
RESULTS_VAL = REPORTS / "13-route-a-run-validation.json"
RESULTS_CONF = REPORTS / "13-route-a-run-confirmation.json"
RAW_OUT = REPORTS / "13-raw-output-run.txt"
DAY_MS = 86_400_000
SEARCH_SEASONS = ("2016-17", "2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
VAL_SEASONS = ("2022-23", "2023-24")
CONF_SEASONS = ("2024-25", "2025-26")


# --------------------------------------------------------------- 数据面


@dataclass(frozen=True)
class RunRow:
    """拟合/读数面一行（FitFace 超集：sid/season/odds/q 臂）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    window: str  # 搜索/验证/确认
    odds: tuple[float, float, float]  # JC had SP 末笔三向（次读数价格）
    q: tuple[float, float, float]  # 主口径：简单归一
    q_shin: tuple[float, float, float]  # Shin 去水臂
    q_psc: tuple[float, float, float] | None  # psc 收盘归一臂（缺=None）
    outcome: int  # 0=主胜 1=平 2=客胜
    z: dict[str, float | None]


def shin_probs(h: float, d: float, a: float) -> tuple[float, float, float]:
    """Shin 去水（edge-audit-20261109/research/02-recompute/common.py 同式）。"""
    raw = [1.0 / h, 1.0 / d, 1.0 / a]
    total = sum(raw)
    if total <= 1.0 + 1e-12:
        return (raw[0] / total, raw[1] / total, raw[2] / total)

    def probs_at(z: float) -> list[float]:
        return [
            (math.sqrt(z * z + 4.0 * (1.0 - z) * r * r / total) - z) / (2.0 * (1.0 - z))
            for r in raw
        ]

    lo, hi = 0.0, 0.9999
    if sum(probs_at(hi)) > 1.0:
        z = hi
    else:
        for _ in range(200):
            mid = (lo + hi) / 2
            if sum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        z = (lo + hi) / 2
    probs = probs_at(z)
    s = sum(probs)
    return (probs[0] / s, probs[1] / s, probs[2] / s)


def load_psc(corpus: Path) -> dict[str, tuple[float, float, float]]:
    """corpus match_features psc_*（fdhist PSC 收盘）→ sid → 三向（缺行不载）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT sid, psc_home, psc_draw, psc_away
        FROM match_features
        WHERE psc_home IS NOT NULL AND psc_draw IS NOT NULL AND psc_away IS NOT NULL
          AND psc_home > 1.0 AND psc_draw > 1.0 AND psc_away > 1.0
        """
    ).fetchall()
    con.close()
    return {str(r[0]): (float(r[1]), float(r[2]), float(r[3])) for r in rows}


def window_of(season: str) -> str | None:
    w = bf.WINDOW_BY_SEASON.get(season)
    return w if w in ("搜索", "验证", "确认") else None


def build_slices(corpus: Path, face_db: str, bronze: str) -> dict[str, list[RunRow]]:
    """装配合切片拟合面（含三 q 臂；embargo 剔除；全程只读）。"""
    fixtures = bf.load_fixtures(corpus)
    conn = bf.sqlite3.connect(f"file:{face_db}?mode=ro", uri=True)
    understat = bf.load_understat(conn)
    conn.close()
    npxg = bf.pair_understat_npxg(
        [
            bf.UniverseFixture(f.sid, f.league, f.day, f.home_goals, f.away_goals)
            for f in fixtures
        ],
        understat,
    )
    anchors = bf.load_jc_bronze(Path(bronze))
    anchors_by_sid, _rounds = bf.pair_jc_anchors(fixtures, anchors)
    psc = load_psc(corpus)

    def kickoffs(seasons: tuple[str, ...]) -> list[int]:
        return [f.kickoff_ms for f in fixtures if f.season in seasons]

    search_ms = kickoffs(SEARCH_SEASONS)
    val_ms = kickoffs(VAL_SEASONS)
    conf_ms = kickoffs(CONF_SEASONS)
    # 窗界中点（embargo 中心；头注 §2 备案）
    boundaries = [
        (max(search_ms) + min(val_ms)) / 2,
        (max(val_ms) + min(conf_ms)) / 2,
    ]
    embargo_ms = EMBARGO_DAYS * DAY_MS

    all_features = set(STEP_FEATURES["③a"])
    out: dict[str, list[RunRow]] = {}
    for name, leagues in SLICES.items():
        universe = [f for f in fixtures if f.league in leagues]
        rows, _audit = bf.build_rows(universe, npxg, anchors_by_sid)
        faces = bf.build_edge_features(sorted(rows, key=lambda r: (r.kickoff_ms, r.sid)))
        slice_rows: list[RunRow] = []
        dropped_embargo = 0
        for row in rows:
            win = window_of(row.season)
            if win is None:
                continue  # 热身 2015/16（只供热）/未入窗 2026/27
            if row.sp_h is None or row.sp_d is None or row.sp_a is None:
                continue  # 基线 q 缺席（覆盖账已计，不冒充）
            if any(abs(row.kickoff_ms - b) < embargo_ms for b in boundaries):
                dropped_embargo += 1
                continue
            face = faces.get(row.sid)
            if face is None:
                continue
            p = psc.get(row.sid)
            slice_rows.append(
                RunRow(
                    sid=row.sid,
                    league=row.league,
                    season=row.season,
                    kickoff_ms=row.kickoff_ms,
                    window=win,
                    odds=(row.sp_h, row.sp_d, row.sp_a),
                    q=devig_simple(row.sp_h, row.sp_d, row.sp_a),
                    q_shin=shin_probs(row.sp_h, row.sp_d, row.sp_a),
                    q_psc=devig_simple(*p) if p else None,
                    outcome=(
                        0
                        if row.home_goals > row.away_goals
                        else 1 if row.home_goals == row.away_goals else 2
                    ),
                    z={k: getattr(face, k) for k in all_features},
                )
            )
        slice_rows.sort(key=lambda r: (r.kickoff_ms, r.sid))
        out[name] = slice_rows
        per_win = {w: sum(1 for r in slice_rows if r.window == w) for w in ("搜索", "验证", "确认")}
        psc_val = sum(1 for r in slice_rows if r.window == "验证" and r.q_psc)
        print(
            f"[face] {name}: 拟合面 n={len(slice_rows)} {per_win} "
            f"embargo 弃用 {dropped_embargo} 验证窗 psc 在场 {psc_val}"
        )
    return out


# --------------------------------------------------------------- 拟合与预测


def q_of(row: RunRow, arm: str) -> tuple[float, float, float] | None:
    if arm == "main":
        return row.q
    if arm == "shin":
        return row.q_shin
    return row.q_psc


def arm_rows(rows: list[RunRow], arm: str) -> list[RunRow]:
    """臂行集（psc 臂=psc 在场行；训练/读数同步收缩）。"""
    if arm == "psc":
        return [r for r in rows if r.q_psc is not None]
    return rows


def fit_theta(
    train: list[RunRow], std: fra.Standardizer, features: tuple[str, ...], tau: float, arm: str
) -> np.ndarray:
    tr = arm_rows(train, arm)
    if not tr:
        raise RuntimeError("训练面为空——口径外")
    q = np.array([q_of(r, arm) for r in tr])
    z = np.array([std.row_vector(r, features) for r in tr])
    y = np.array([r.outcome for r in tr])
    theta, ok = fra.fit_map(q, z, y, tau)
    if not ok:
        raise RuntimeError(f"MAP 未收敛（n={len(tr)} tau={tau} arm={arm}）")
    return theta


def predict_probs(
    rows: list[RunRow],
    std: fra.Standardizer,
    features: tuple[str, ...],
    theta: np.ndarray | None,
    arm: str,
) -> dict[str, tuple[float, float, float]]:
    """逐行概率（theta=None ⇒ 步①：p̂=q 臂）。"""
    out: dict[str, tuple[float, float, float]] = {}
    rs = arm_rows(rows, arm)
    if theta is None:
        for r in rs:
            q = q_of(r, arm)
            if q is not None:
                out[r.sid] = q
        return out
    q = np.array([q_of(r, arm) for r in rs])
    z = np.array([std.row_vector(r, features) for r in rs])
    p = fra._probs(q, z, theta)
    for r, prob in zip(rs, p, strict=True):
        out[r.sid] = (float(prob[0]), float(prob[1]), float(prob[2]))
    return out


def tau_cv(
    dev: list[RunRow], std: fra.Standardizer, features: tuple[str, ...]
) -> tuple[dict[float, float], float]:
    """τ 网格月滚 CV（逐场合并 mean log-loss；折表 DEV_START 起至搜索窗末场）。"""
    end = datetime.fromtimestamp(max(r.kickoff_ms for r in dev) / 1000 + 3600, tz=BEIJING)
    folds = fra.monthly_folds(dev, fra.DEV_START, end)
    losses: dict[float, list[float]] = {t: [] for t in fra.TAU_GRID}
    for tau in fra.TAU_GRID:
        for fold in folds:
            train, evals = fold["train"], fold["eval"]  # type: ignore[index]
            if not train or not evals:
                continue
            theta = fit_theta(train, std, features, tau, "main")
            probs = predict_probs(evals, std, features, theta, "main")
            by_sid = {r.sid: r for r in evals}
            for sid, p in probs.items():
                losses[tau].append(-math.log(max(p[by_sid[sid].outcome], 1e-12)))
    means = {t: float(np.mean(v)) for t, v in losses.items() if v}
    if not means:
        raise RuntimeError("τ CV 无 eval 损失——装配面异常")
    best = min(means, key=lambda t: (means[t], t))  # 并列取更小 τ（头注 §3）
    return means, best


def rolling_predictions(
    rows: list[RunRow],
    target: list[RunRow],
    std: fra.Standardizer,
    features: tuple[str, ...],
    tau: float,
    arm: str,
) -> dict[str, tuple[float, float, float]]:
    """28 日 refit 网格（DEV_START 锚连续推进）出 target 行预测（段内用当前参数，
    训练=kickoff 严格早于网格点的一切拟合面行，expanding 跨窗）。"""
    if not target:
        return {}  # 空目标（如 SC0 留出窗锚断供——覆盖账 §8.4，读数 n=0 入族）
    target_last = max(r.kickoff_ms for r in target)
    dev_start_ms = int(fra.DEV_START.timestamp() * 1000)
    if min(r.kickoff_ms for r in target) < dev_start_ms:
        raise RuntimeError("target 行早于 DEV_START 网格锚——口径外")
    pool = arm_rows(rows, arm)
    expected = arm_rows(target, arm)  # 臂行集（psc 臂缺 psc 行不入读数，头注 §7）
    probs_all: dict[str, tuple[float, float, float]] = {}
    point_ms = dev_start_ms
    while point_ms <= target_last:
        nxt_ms = point_ms + REFIT_DAYS * DAY_MS
        seg = [r for r in expected if point_ms <= r.kickoff_ms < nxt_ms]
        if seg:
            theta = fit_theta([r for r in pool if r.kickoff_ms < point_ms], std, features, tau, arm)
            probs_all.update(predict_probs(seg, std, features, theta, arm))
        point_ms = nxt_ms
    missing = [r.sid for r in expected if r.sid not in probs_all]
    if missing:
        raise RuntimeError(f"target 行未获预测（{len(missing)} 行）——网格覆盖异常")
    return probs_all


# --------------------------------------------------------------- 读数统计


def logloss_vec(rows: list[RunRow], probs: dict[str, tuple[float, float, float]]) -> np.ndarray:
    return np.array([-math.log(max(probs[r.sid][r.outcome], 1e-12)) for r in rows])


def rps_vec(rows: list[RunRow], probs: dict[str, tuple[float, float, float]]) -> np.ndarray:
    out = []
    for r in rows:
        p = probs[r.sid]
        ch, cd = p[0], p[0] + p[1]
        oh, od = float(r.outcome == 0), float(r.outcome <= 1)
        out.append(0.5 * ((ch - oh) ** 2 + (cd - od) ** 2))
    return np.array(out)


def paired_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """主读数统计（d=prev−new，正=改善；单侧 t 主判+DM(1) 共报）。"""
    d = prev - new
    n = len(d)
    if n < 2:
        return {
            "n": n,
            "mean": float(d.mean()) if n else None,
            "p_t": 1.0,
            "note": "n<2——p=1.0 入族（E-32 修订 C：验证窗无行者均在族内）",
        }
    mean = float(d.mean())
    sd = float(np.std(d, ddof=1))
    se = sd / math.sqrt(n)
    if se == 0.0:
        return {
            "n": n,
            "mean": mean,
            "se": se,
            "p_t": 1.0,
            "note": "SE=0（d 恒同，如 E1 ③a 全留空退回②）——p=1.0 入族（E-32 修订 C）",
        }
    t = mean / se
    p_t = float(1.0 - stats.t.cdf(t, n - 1))
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        dm = mean / math.sqrt(var_dm)
        p_dm = float(1.0 - stats.norm.cdf(dm))
    else:
        dm, p_dm = None, 1.0
    return {
        "n": n,
        "mean": mean,
        "se": se,
        "t": t,
        "p_t": p_t,
        "dm": dm,
        "p_dm": p_dm,
        "mde80": MDE80_K * se,
    }


def rps_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    d = prev - new
    n = len(d)
    if n < 2:
        return {"n": n}
    mean = float(d.mean())
    se = float(np.std(d, ddof=1) / math.sqrt(n))
    out: dict[str, Any] = {"n": n, "mean": mean, "se": se, "mde80": MDE80_K * se}
    if se == 0.0:
        out["note"] = "SE=0"
    return out


def secondary_reading(
    rows: list[RunRow], probs: dict[str, tuple[float, float, float]], threshold: float
) -> dict[str, Any]:
    """固定选择规则净收益（op−1 口径不重复扣水；单位注额）。"""
    returns: list[float] = []
    for r in rows:
        p = probs[r.sid]
        ev = [p[k] * r.odds[k] for k in range(3)]
        k_star = int(np.argmax(ev))
        if ev[k_star] > threshold:
            returns.append(r.odds[k_star] * (1.0 if r.outcome == k_star else 0.0) - 1.0)
    n_sel = len(returns)
    out: dict[str, Any] = {"threshold": threshold, "n_sel": n_sel}
    if n_sel == 0:
        return out
    arr = np.array(returns)
    mean = float(arr.mean())
    out["mean"] = mean
    if n_sel >= 2:
        se = float(arr.std(ddof=1) / math.sqrt(n_sel))
        out["se"] = se
        out["ci95"] = [mean - 1.96 * se, mean + 1.96 * se]
        out["upper95_one_sided"] = mean + 1.645 * se
    if n_sel < 100:
        out["note"] = "n_sel<100——只报描述+无法识别功效注记（§5.2）"
    return out


def bh_adjust(pvals: dict[str, float], m: int | None = None) -> dict[str, float]:
    """BH step-up（默认 m=族全数；m₂ 显式传 8=prereg §5.1 分母钉死）。"""
    m = m or len(pvals)
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


def fmt_primary(p: dict[str, Any]) -> str:
    if p.get("mean") is None or "se" not in p:
        return f"n={p['n']} p_t=1.0（{p.get('note', '不可算')}）"
    dm = p.get("dm")
    head = (
        f"n={p['n']} Δ={p['mean']:+.6f} SE={p['se']:.6f}"
        f" t={p.get('t', float('nan')):+.3f} p_t={p['p_t']:.4g}"
    )
    if dm is not None:
        head += f" DM={dm:+.3f} p_dm={p.get('p_dm', 1.0):.4g}"
    else:
        head += f" DM=NA p_dm={p.get('p_dm', 1.0):.4g}"
    return head + f" MDE80={p.get('mde80', float('nan')):.6f}"


# --------------------------------------------------------------- stage 1


def stage_validation(slices: dict[str, list[RunRow]], say: Any) -> dict[str, Any]:
    """开发窗 τ 选择 + 验证窗读数一次落账 + gate 判定（确认窗不触碰）。"""
    results: dict[str, Any] = {"stage": "validation", "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"), "slices": {}}
    for name, rows in slices.items():
        dev = [r for r in rows if r.window == "搜索"]
        val = [r for r in rows if r.window == "验证"]
        conf_n = sum(1 for r in rows if r.window == "确认")
        say(f"--- 切片 {name}：拟合面 n={len(rows)}（搜索 {len(dev)} / 验证 {len(val)} / 确认 {conf_n}）")
        tau_tbl: dict[str, dict[float, float]] = {}
        taus: dict[str, float] = {}
        std_stats: dict[str, dict[str, float]] = {}
        val_probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
        for step in STEP_ORDER:
            feats = STEP_FEATURES[step]
            std = fra.Standardizer.fit(dev, feats)
            std_stats[step] = {"mean": dict(std.mean), "sd": dict(std.sd)}
            means, best = tau_cv(dev, std, feats)
            tau_tbl[step] = means
            taus[step] = best
            say(
                f"  τ CV[{step}] 逐场合并 mean log-loss："
                f"{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}"
            )
            val_probs[step] = {
                arm: rolling_predictions(rows, val, std, feats, best, arm) for arm in ARMS
            }
        val_probs["①"] = {
            arm: predict_probs(val, None, (), None, arm) for arm in ARMS
        }
        readings: dict[str, Any] = {}
        for step in STEP_ORDER:
            prev_step = "①" if step == "②" else "②"
            for arm in ARMS:
                rs = arm_rows(val, arm)
                entry: dict[str, Any] = {
                    "primary": paired_reading(
                        logloss_vec(rs, val_probs[prev_step][arm]),
                        logloss_vec(rs, val_probs[step][arm]),
                    )
                }
                if arm == "main":
                    entry["rps"] = rps_reading(
                        rps_vec(rs, val_probs[prev_step][arm]),
                        rps_vec(rs, val_probs[step][arm]),
                    )
                readings[f"{step}|{name}|{arm}"] = entry
        secondary: dict[str, Any] = {}
        for step in ("①", *STEP_ORDER):
            for thr in (1.00, 1.02, 1.05):
                secondary[f"{step}|{name}|net>{thr:.2f}"] = secondary_reading(
                    val, val_probs[step]["main"], thr
                )
        # 逐季诊断（停止条件 §6.1(a) 用，非读数族；主锚主口径）
        diag: dict[str, Any] = {}
        for step in STEP_ORDER:
            prev_step = "①" if step == "②" else "②"
            rs = arm_rows(val, "main")
            d = logloss_vec(rs, val_probs[prev_step]["main"]) - logloss_vec(
                rs, val_probs[step]["main"]
            )
            by_season = {}
            for season in VAL_SEASONS:
                idx = [i for i, r in enumerate(rs) if r.season == season]
                if idx:
                    sub = d[idx]
                    sd_sub = float(np.std(sub, ddof=1)) if len(idx) > 1 else float("nan")
                    by_season[season] = {
                        "n": len(idx),
                        "mean": float(sub.mean()),
                        "se": sd_sub / math.sqrt(len(idx)) if len(idx) > 1 else None,
                    }
                else:
                    by_season[season] = {"n": 0}
            diag[step] = {"by_season": by_season}
        results["slices"][name] = {
            "n_fit": len(rows),
            "n_by_window": {"搜索": len(dev), "验证": len(val), "确认": conf_n},
            "tau": taus,
            "tau_cv": tau_tbl,
            "std_frozen": std_stats,
            "readings": readings,
            "secondary": secondary,
            "diagnostics": diag,
        }
        say(f"  τ 冻结（验证窗读数前）：{taus}")
        for arm in ARMS:
            for step in STEP_ORDER:
                p = readings[f"{step}|{name}|{arm}"]["primary"]
                say(f"  主读数[{arm}] {step}|{name}: {fmt_primary(p)}")
            say(
                f"  RPS[main] {name}: "
                + " | ".join(
                    f"{s}: n={readings[f'{s}|{name}|main']['rps']['n']}"
                    f" Δ={readings[f'{s}|{name}|main']['rps'].get('mean', float('nan')):+.6f}"
                    for s in STEP_ORDER
                )
            )
        for step in ("①", *STEP_ORDER):
            nets = [
                f">{thr:.2f}: n_sel={secondary[f'{step}|{name}|net>{thr:.2f}']['n_sel']}"
                f" mean={secondary[f'{step}|{name}|net>{thr:.2f}'].get('mean', float('nan')):+.4f}"
                for thr in (1.00, 1.02, 1.05)
            ]
            say(f"  次读数[main] {step}|{name}: " + " | ".join(nets))
        for step in STEP_ORDER:
            bs = results["slices"][name]["diagnostics"][step]["by_season"]
            say(
                f"  逐季诊断 {step}|{name}: "
                + " | ".join(f"{s}: n={v['n']} Δ={v.get('mean', float('nan')):+.6f}" for s, v in bs.items())
            )
    pvals = {
        f"{step}|{name}": results["slices"][name]["readings"][f"{step}|{name}|main"]["primary"]["p_t"]
        for name in slices
        for step in STEP_ORDER
    }
    adj = bh_adjust(pvals)
    survivors = sorted(k for k, v in adj.items() if v < ALPHA)
    results["bh"] = {
        "family": "m₁={②,③a}×{英伦合并,E1,E0,SC0}=8（③b 数据面前置未满足 0%<70%、④ 门控由本读数判定——机械剔除留痕）",
        "pvals": pvals,
        "adj": adj,
        "alpha_one_sided": ALPHA,
    }
    results["gate"] = {
        "pass": bool(survivors),
        "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存在存活（prereg §9：存活→确认窗一次消费；§2④ ④ 门=②/③a 任一存活）",
    }
    say("== BH（验证窗族 m₁，α=0.05 单侧）==")
    for k, v in sorted(pvals.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={v:.4g} → adj={adj[k]:.4g}{'  ← 存活' if adj[k] < ALPHA else ''}")
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（存活：{survivors or '无'}）==")
    if not survivors:
        say("== 确认窗不消费（holdout 纪律：门条件未满足，确认窗保持密封）==")
    return results


# --------------------------------------------------------------- stage 2


def stage_confirmation(
    slices: dict[str, list[RunRow]], validation: dict[str, Any], say: Any
) -> dict[str, Any]:
    gate = validation["gate"]
    if not gate["pass"]:
        say("== --stage confirmation：GATE=FAIL——确认窗未消费（本行即落账）==")
        return {"stage": "confirmation", "consumed": False, "reason": "gate FAIL"}
    say(
        "== --stage confirmation：GATE=PASS（依据=13-route-a-run-validation.json 先行落账）"
        "== 确认窗一次性消费开始（主读数+次读数+锚敏感性臂）=="
    )
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    survivors = set(gate["survivors"])
    for name, rows in slices.items():
        cell_steps = sorted(s.split("|")[0] for s in survivors if s.split("|")[1] == name)
        if not cell_steps:
            continue
        val_model = validation["slices"][name]
        train = [r for r in rows if r.window in ("搜索", "验证")]
        conf = [r for r in rows if r.window == "确认"]
        say(f"--- 切片 {name}（确认窗 n={len(conf)}，训练窗=搜索+验证 n={len(train)}，τ 沿用 {val_model['tau']}）")
        needed = {"①", *cell_steps, *({"②"} if "③a" in cell_steps else set())}
        probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {
            "①": {arm: predict_probs(conf, None, (), None, arm) for arm in ARMS}
        }
        for step in cell_steps + (("②",) if "③a" in cell_steps and "②" not in cell_steps else ()):
            if step in probs:
                continue
            feats = STEP_FEATURES[step]
            std = fra.Standardizer(
                mean=val_model["std_frozen"][step]["mean"],
                sd=val_model["std_frozen"][step]["sd"],
            )  # 冻结统计量原样复用（§1.3）
            theta = fit_theta(train, std, feats, val_model["tau"][step], "main")
            probs[step] = {arm: predict_probs(conf, std, feats, theta, arm) for arm in ARMS}
        cells: dict[str, Any] = {}
        for step in cell_steps:
            prev_step = "①" if step == "②" else "②"
            for arm in ARMS:
                rs = arm_rows(conf, arm)
                cells[f"{step}|{name}|{arm}"] = paired_reading(
                    logloss_vec(rs, probs[prev_step][arm]),
                    logloss_vec(rs, probs[step][arm]),
                )
                say(f"  确认主读数[{arm}] {step}|{name}: {fmt_primary(cells[f'{step}|{name}|{arm}'])}")
            for thr in (1.00, 1.02, 1.05):
                cells[f"{step}|{name}|net>{thr:.2f}"] = secondary_reading(
                    conf, probs[step]["main"], thr
                )
                cells[f"{prev_step}|{name}|net>{thr:.2f}"] = secondary_reading(
                    conf, probs[prev_step]["main"], thr
                )
            for label in (step, prev_step):
                nets = [
                    f">{thr:.2f}: n_sel={cells[f'{label}|{name}|net>{thr:.2f}']['n_sel']}"
                    f" mean={cells[f'{label}|{name}|net>{thr:.2f}'].get('mean', float('nan')):+.4f}"
                    for thr in (1.00, 1.02, 1.05)
                ]
                say(f"  确认次读数[main] {label}|{name}: " + " | ".join(nets))
        results["cells"][name] = cells
    pvals = {}
    for name, cells in results["cells"].items():
        for step in STEP_ORDER:
            key = f"{step}|{name}"
            if f"{key}|main" in cells:
                pvals[key] = cells[f"{key}|main"]["p_t"]
    adj_m2 = bh_adjust(pvals, m=M1_FAMILY)
    results["bh_m2"] = {
        "denominator": f"m₂ 分母=m₁ 全集={M1_FAMILY}（prereg §5.1：防确认窗选择性读数，保守）",
        "pvals": pvals,
        "adj_m2": adj_m2,
        "alpha_one_sided": ALPHA,
    }
    say(f"== BH（确认窗族 m₂，分母={M1_FAMILY}）==")
    for k, v in sorted(adj_m2.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={pvals[k]:.4g} → adj_m2={v:.4g}{'  ← 存活' if v < ALPHA else ''}")
    return results


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "validation", "confirmation"), required=True)
    parser.add_argument("--face", default="/tmp/goalx-ro-snapshot.db")
    parser.add_argument("--corpus", default=str(bf.CORPUS_DEFAULT))
    parser.add_argument("--bronze", default=str(bf.BRONZE_JC_DEFAULT))
    args = parser.parse_args()
    corpus = Path(args.corpus)
    lines: list[str] = []
    say = lines.append
    say(
        f"=== 票 13 路线 A 跑数 · stage={args.stage} · "
        f"{datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ==="
    )
    say(f"数据面：corpus={corpus} face={args.face} bronze={args.bronze}")
    say("embargo=窗界两侧 14 日（中点约定，头注 §2）；refit 网格=DEV_START 锚 28 日连续推进（头注 §4）")
    slices = build_slices(corpus, args.face, args.bronze)
    REPORTS.mkdir(exist_ok=True)
    if args.stage == "selftest":
        name = "英伦合并"
        dev = [r for r in slices[name] if r.window == "搜索"]
        say(f"selftest：{name} 拟合面 n={len(slices[name])}（搜索 {len(dev)}）——只跑开发窗 τ CV，不产读数")
        for step in STEP_ORDER:
            std = fra.Standardizer.fit(dev, STEP_FEATURES[step])
            means, best = tau_cv(dev, std, STEP_FEATURES[step])
            say(f"  τ CV[{step}]：{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}")
        say("selftest ok：装配+τ CV 机械运转；验证/确认窗未触碰")
        (REPORTS / "13-selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return
    if args.stage == "validation":
        results = stage_validation(slices, say)
        RESULTS_VAL.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        say(f"验证窗读数已落账（读前落账：确认窗消费以此为前提）：{RESULTS_VAL.name}")
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        if not RESULTS_VAL.exists():
            raise SystemExit("缺 validation 产物——确认窗消费必须以先行落账为前提（holdout 纪律）")
        validation = json.loads(RESULTS_VAL.read_text(encoding="utf-8"))
        results = stage_confirmation(slices, validation, say)
        RESULTS_CONF.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        with RAW_OUT.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
