#!/usr/bin/env python3
"""票 16 · 路线 B 事件级拟合读数器（接口 8；Seam 3 研究脚本——只建不跑判读）。

规格=冻结预注册 prereg-route-b.md §5.2/§5.3/§5.4/§4——本脚本为仪器改造落位
（A 线 fit_route_a/run_route_a 仪器接入事件级样本），**本票只跑 --stage
selftest**（搜索窗 τ CV 机械运转，不产读数、不碰验证/确认窗）；validation/
confirmation 两段式消费在读数票另开（guard：selftest 外的 stage 在本票
上下文中应只建不跑——main() 对非 selftest stage 打印「未授权消费」并退出，
代码保留供读数票启用）。

样本单元（§5.2）：每场主事件（一场一读；§3.2 主事件选择写死）；标签=该场
1X2 赛果（fixture_universe goals）；z 标准化=搜索窗均值/sd 冻结。
两臂：联合臂 features=(z_J,)、单书臂 features=(z_S,)——缺失置零（§3.3）。
主判读指标：分辨差 D=ΔLL_J−ΔLL_S=逐事件 (LL_单书臂 − LL_联合臂)（基线 q
在两臂间相消）；单侧配对 t 主判+按场聚类稳健 SE 共报（全事件敏感性样本）。
BH 族 m₁={D, ΔLL_J}×{英伦合并,E1,E0,SC0}≤8；确认窗 m₂ 分母=m₁ 全集。

锚敏感性臂（§5.4，只报不判）：q 换 ①JC 收盘锚 ②书集共识 π̄(t_J) ③Shin
去水——特征不变、τ 沿用各臂主口径冻结值（A 线先例 run_route_a 头注 §7）；
④可靠性加权臂=主臂 J 事件按 Σ_{达门书} r_b ≥ K 重判门（r_b 表=接口 4，
搜索窗内估计；近似备案：只重判已存活 J 事件的门、不重扫原始达门时刻——
完整重构需行级 movers 时间面，加权臂只共报不判，读数票如启用按待裁处理）。

τ 选择（§5.2 写死）：τ∈{0.05,0.10,0.20}，开发窗 28 日 expanding 月滚前瞻
CV（折表 DEV_START=2016-08-01 锚，事件时刻=event_ms），逐事件合并 mean
log-loss 最小者（并列取更小 τ）；refit=同锚 28 日网格，训练面=搜索+验证窗
（确认窗单次 refit 沿用冻结 τ 与标准化统计量）。
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "10-feature-surface"))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

import fit_route_a as fra  # noqa: E402  （A 线 τ 仪器原样复用）
import route_b_lib as rb  # noqa: E402
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
REFIT_DAYS = fra.REFIT_STEP_DAYS
DEV_START = fra.DEV_START
DAY_MS = 86_400_000
M1_FAMILY = 8  # m₁={D, ΔLL_J}×4 切片（§5.2 写死；SC0/门槛不足剔除留痕）
SLICES = rb.SLICES
Q_ARMS = ("main", "shin", "close", "consensus")
RESULTS_VAL = HERE.parents[1] / "reports" / "16-route-b-run-validation.json"
RESULTS_CONF = HERE.parents[1] / "reports" / "16-route-b-run-confirmation.json"


# --------------------------------------------------------------- 拟合面装载


@dataclass
class EventRow:
    """事件级拟合面一行（主臂；主读数样本=is_main 行）。"""

    sid: str
    league: str
    season: str
    window: str
    kickoff_ms: int
    event_ms: int
    etype: str
    direction: str
    outcome: int  # 0=主胜 1=平 2=客胜
    q: tuple[float, float, float] | None  # 主锚：q(t) 简单归一
    q_shin: tuple[float, float, float] | None
    q_close: tuple[float, float, float] | None
    q_consensus: tuple[float, float, float] | None
    odds_d: float | None  # 执行价（q(t) 末笔 d 向原价；op−1 口径）
    z: dict[str, float | None] = field(default_factory=dict)
    is_main: bool = False
    executable: bool = False
    movers: tuple[str, ...] = ()

    def q_of(self, arm: str) -> tuple[float, float, float] | None:
        return {"main": self.q, "shin": self.q_shin, "close": self.q_close, "consensus": self.q_consensus}[arm]


def load_face(cache: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """build_face_b 事件面缓存 → (per_match, fit_rows)。"""
    path = cache or (rb.CACHE_DIR / "b_face_events.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        payload = json.load(fh)
    return payload["per_match"], payload["fit_rows"]


def assemble_rows(
    fit_rows: list[dict[str, Any]], leagues: tuple[str, ...]
) -> list[EventRow]:
    """主臂事件行 → 切片 EventRow 集（embargo 剔除；q 缺席行保留供覆盖对账，
    主读数样本在装配层以 q_of('main') 非空过滤——缺失=退回基线仅对 z 生效，
    q 缺席=整行不进样本（§3.1 报价存活面计数留痕）。"""
    out: list[EventRow] = []
    for r in fit_rows:
        if r.get("embargoed"):
            continue
        if r.get("league") not in leagues:
            continue
        q_odds = r.get("q_odds")
        close = r.get("jc_close_odds")
        cons = r.get("consensus_t")
        d_idx = rb.DIR_IDX[r["direction"]]
        out.append(
            EventRow(
                sid=r["sid"],
                league=r["league"],
                season=r["season"],
                window=r["window"],
                kickoff_ms=r["kickoff_ms"],
                event_ms=r["t_ms"],
                etype=r["etype"],
                direction=r["direction"],
                outcome=r["outcome"],
                q=devig_simple(*q_odds) if q_odds else None,
                q_shin=rb.shin_probs(*q_odds) if q_odds else None,
                q_close=devig_simple(*close) if close else None,
                q_consensus=tuple(cons) if cons else None,
                odds_d=q_odds[d_idx] if q_odds else None,
                z={
                    "z_J": r.get("z_J"),
                    "z_S": r.get("z_S"),
                    "z_J_shin": r.get("z_J_shin"),
                    "z_S_shin": r.get("z_S_shin"),
                },
                is_main=bool(r.get("is_main")),
                executable=bool(r.get("surv_executable")),
                movers=tuple(r.get("movers", ())),
            )
        )
    out.sort(key=lambda e: (e.event_ms, e.sid))
    return out


# --------------------------------------------------------------- τ CV 与预测


def design(rows: list[EventRow], std: fra.Standardizer, feature: str, arm: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    qs = [r.q_of(arm) for r in rows]
    if any(q is None for q in qs):
        raise RuntimeError("臂行集含 q 缺席行（应先过滤）")
    q = np.array(qs)
    z = np.array([std.row_vector(r, (feature,)) for r in rows])
    y = np.array([r.outcome for r in rows])
    return q, z, y


def monthly_folds_events(rows: list[EventRow], start: datetime, end: datetime) -> list[dict[str, object]]:
    """28 日 expanding 前沿折（事件时刻=event_ms；A 线 monthly_folds 同构）。"""
    folds: list[dict[str, object]] = []
    point = start
    while point + timedelta(days=REFIT_DAYS) <= end:
        cut_ms = int(point.timestamp() * 1000)
        nxt_ms = int((point + timedelta(days=REFIT_DAYS)).timestamp() * 1000)
        train = [r for r in rows if r.event_ms < cut_ms]
        evals = [r for r in rows if cut_ms <= r.event_ms < nxt_ms]
        folds.append({"cut_ms": cut_ms, "train": train, "eval": evals})
        point += timedelta(days=REFIT_DAYS)
    return folds


def tau_cv(rows: list[EventRow], feature: str, arm: str = "main") -> tuple[dict[float, float], float]:
    """τ 网格月滚 CV（逐事件合并 mean log-loss；并列取更小 τ——A 线同规）。"""
    std = fra.Standardizer.fit(rows, (feature,))  # 开发窗内标准化（搜索窗面）
    end = datetime.fromtimestamp(max(r.event_ms for r in rows) / 1000 + 3600, tz=BEIJING)
    folds = monthly_folds_events(rows, DEV_START, end)
    losses: dict[float, list[float]] = {t: [] for t in fra.TAU_GRID}
    for tau in fra.TAU_GRID:
        for fold in folds:
            train, evals = fold["train"], fold["eval"]  # type: ignore[index]
            if not train or not evals:
                continue
            q_tr, z_tr, y_tr = design(train, std, feature, arm)
            theta, ok = fra.fit_map(q_tr, z_tr, y_tr, tau)
            if not ok:
                raise RuntimeError(f"MAP 未收敛（tau={tau} feature={feature}）")
            q_ev, z_ev, y_ev = design(evals, std, feature, arm)
            p = fra._probs(q_ev, z_ev, theta)
            for i, yv in enumerate(y_ev):
                losses[tau].append(-math.log(max(p[i, yv], 1e-12)))
    means = {t: float(np.mean(v)) for t, v in losses.items() if v}
    if not means:
        raise RuntimeError("τ CV 无 eval 损失")
    best = min(means, key=lambda t: (means[t], t))
    return means, best


def rolling_predictions(
    pool: list[EventRow],
    target: list[EventRow],
    std: fra.Standardizer,
    feature: str,
    tau: float,
    arm: str,
) -> dict[str, tuple[float, float, float]]:
    """28 日 refit 网格（DEV_START 锚）出 target 事件预测（expanding 跨窗）。"""
    if not target:
        return {}
    last = max(r.event_ms for r in target)
    point = int(DEV_START.timestamp() * 1000)
    out: dict[str, tuple[float, float, float]] = {}
    while point <= last:
        nxt = point + REFIT_DAYS * DAY_MS
        seg = [r for r in target if point <= r.event_ms < nxt]
        if seg:
            train = [r for r in pool if r.event_ms < point]
            q_tr, z_tr, y_tr = design(train, std, feature, arm)
            theta, ok = fra.fit_map(q_tr, z_tr, y_tr, tau)
            if not ok:
                raise RuntimeError(f"MAP 未收敛（rolling tau={tau}）")
            q_ev, z_ev, _ = design(seg, std, feature, arm)
            p = fra._probs(q_ev, z_ev, theta)
            for r, prob in zip(seg, p, strict=True):
                out[f"{r.sid}:{r.event_ms}:{r.etype}"] = (float(prob[0]), float(prob[1]), float(prob[2]))
        point = nxt
    return out


def row_key(r: EventRow) -> str:
    return f"{r.sid}:{r.event_ms}:{r.etype}"


# --------------------------------------------------------------- 读数统计（建而未跑）


def paired_d_reading(rows: list[EventRow], probs_j: dict[str, tuple[float, float, float]],
                     probs_s: dict[str, tuple[float, float, float]], baseline: dict[str, tuple[float, float, float]]) -> dict[str, Any]:
    """分辨差 D=ΔLL_J−ΔLL_S（同样本配对；单侧 t 主判+按场聚类稳健 SE 共报）。"""
    d_j, d_s, keys = [], [], []
    for r in rows:
        k = row_key(r)
        ll_base = -math.log(max(baseline[k][r.outcome], 1e-12))
        ll_j = -math.log(max(probs_j[k][r.outcome], 1e-12))
        ll_s = -math.log(max(probs_s[k][r.outcome], 1e-12))
        d_j.append(ll_base - ll_j)
        d_s.append(ll_base - ll_s)
        keys.append(r.sid)
    d = np.array(d_j) - np.array(d_s)
    n = len(d)
    out: dict[str, Any] = {"n": n, "n_joint_type": sum(1 for r in rows if r.etype == "J")}
    if n < 2:
        out["p_t"] = 1.0
        out["note"] = "n<2——p=1.0 入族（E-32 修订 C）"
        return out
    mean = float(d.mean())
    se = float(np.std(d, ddof=1) / math.sqrt(n))
    out.update({"mean_D": mean, "se": se, "mde80": 2.802 * se})
    if se == 0.0:
        out["p_t"] = 1.0
        out["note"] = "SE=0——p=1.0 入族"
        return out
    t = mean / se
    out["t"] = t
    out["p_t"] = float(1.0 - stats.t.cdf(t, n - 1))
    # 按场聚类稳健 SE（多事件场敏感性样本用；主事件样本一场一读=同 t）
    by_sid: dict[str, list[float]] = {}
    for sid, dv in zip(keys, d):
        by_sid.setdefault(sid, []).append(float(dv))
    per_match = np.array([np.mean(v) for v in by_sid.values()])
    m = len(per_match)
    if m > 1:
        se_c = float(per_match.std(ddof=1) / math.sqrt(m))
        out["se_clustered"] = se_c
        if se_c > 0:
            out["t_clustered"] = float(per_match.mean() / se_c)
            out["p_t_clustered"] = float(1.0 - stats.t.cdf(per_match.mean() / se_c, m - 1))
    return out


def delta_ll_reading(rows: list[EventRow], probs: dict[str, tuple[float, float, float]],
                     baseline: dict[str, tuple[float, float, float]]) -> dict[str, Any]:
    """联合臂绝对增量 ΔLL_J（BH 族内共判指标）。"""
    d = [
        -math.log(max(baseline[row_key(r)][r.outcome], 1e-12))
        + math.log(max(probs[row_key(r)][r.outcome], 1e-12))
        for r in rows
    ]
    arr = np.array(d)
    n = len(arr)
    if n < 2:
        return {"n": n, "p_t": 1.0, "note": "n<2——p=1.0 入族"}
    mean = float(arr.mean())
    se = float(arr.std(ddof=1) / math.sqrt(n))
    out: dict[str, Any] = {"n": n, "mean": mean, "se": se, "mde80": 2.802 * se}
    out["t"] = mean / se if se else 0.0
    out["p_t"] = float(1.0 - stats.t.cdf(mean / se, n - 1)) if se else 1.0
    return out


def secondary_reading(rows: list[EventRow], probs_j: dict[str, tuple[float, float, float]], threshold: float) -> dict[str, Any]:
    """次读数（§5.3 写死）：联合类主事件、p̂_d·o_d>thr 下注 d、可成交窗内存活。"""
    returns: list[float] = []
    for r in rows:
        if r.etype != "J" or not r.executable or r.odds_d is None:
            continue
        p = probs_j[row_key(r)]
        d_idx = rb.DIR_IDX[r.direction]
        if p[d_idx] * r.odds_d > threshold:
            returns.append(r.odds_d * (1.0 if r.outcome == d_idx else 0.0) - 1.0)
    n_sel = len(returns)
    out: dict[str, Any] = {"threshold": threshold, "n_sel": n_sel}
    if n_sel:
        arr = np.array(returns)
        out["mean"] = float(arr.mean())
        if n_sel >= 2:
            out["se"] = float(arr.std(ddof=1) / math.sqrt(n_sel))
            out["upper95_one_sided"] = float(arr.mean() + 1.645 * arr.std(ddof=1) / math.sqrt(n_sel))
    if n_sel < 100:
        out["note"] = "n_sel<100——只报描述+无法识别功效注记（§5.3）"
    return out


def load_rb_weights(path: Path | None = None) -> dict[str, dict[str, float]]:
    """r_b 表 → book → {month: r_b}（加权臂用；r_b 缺行书=不进权和）。"""
    data = json.loads((path or (rb.CACHE_DIR / "b_rb_table.json")).read_text(encoding="utf-8"))
    out: dict[str, dict[str, float]] = {}
    for row in data:
        if row.get("r_b") is not None:
            out.setdefault(row["book"], {})[row["month"]] = row["r_b"]
    return out


def weighted_joint_events(rows: list[EventRow], weights: dict[str, dict[str, float]], k: int = rb.K_GATE) -> set[str]:
    """可靠性加权臂（§5.4④，近似备案于本文件头）：存活 J 事件重判 Σ r_b ≥ K。

    返回通过加权门的事件键集（row_key）；权重缺席书按 0 计（保守）。
    """
    kept: set[str] = set()
    for r in rows:
        if r.etype != "J":
            continue
        month = datetime.fromtimestamp(r.event_ms / 1000, tz=BEIJING).strftime("%Y-%m")
        mass = sum(weights.get(b, {}).get(month, 0.0) for b in r.movers)
        if mass >= k:
            kept.add(row_key(r))
    return kept


# --------------------------------------------------------------- stage 机器（只建不跑）


def stage_selftest(cache: Path | None, say: Any) -> None:
    """搜索窗头部 tiny 冒烟：装配+两臂 τ CV 机械运转（不产读数、不碰留出窗）。"""
    per_match, fit_rows = load_face(cache)
    say(f"[face] per_match={len(per_match)} fit_rows={len(fit_rows)}（cache={cache or rb.CACHE_DIR / 'b_face_events.json.gz'}）")
    rows = assemble_rows(fit_rows, SLICES["英伦合并"])
    dev = [r for r in rows if r.window == "搜索" and r.is_main and r.q is not None]
    n_all = sum(1 for r in rows if r.window == "搜索" and r.q is not None)
    say(
        f"[face] 英伦合并 搜索窗：主事件样本（q 在场）n={len(dev)}"
        f"（类型构成 J={sum(1 for r in dev if r.etype == 'J')}/S={sum(1 for r in dev if r.etype == 'S')}）；"
        f"全事件样本（q 在场）n={n_all}"
    )
    if len(dev) < 50:
        # 结构性发现如实暴露（覆盖账主钉数）：主事件=每场首个达门事件，典型
        # 远早于 JC 开售 → q(t) 全缺（<50 行不足以跑机械折）。冒烟回退全事件
        # 样本做仪器机械检查。
        say("[face] 主事件样本空（主事件先于 JC 开售——覆盖账 §待裁）；selftest 回退全事件样本（仅机械检查）")
        dev = [r for r in rows if r.window == "搜索" and r.q is not None]
    if not dev:
        raise RuntimeError("全事件样本亦空——cache 异常")
    # 冒烟头切片=自最早事件起 365 日（smoke 局部面/2016-17 部分覆盖兼容）；正式 CV 折表
    # 恒 DEV_START 锚（tau_cv 内）——guard：全部事件留在搜索窗内
    head_start = min(r.event_ms for r in dev)
    head_end = head_start + 365 * DAY_MS
    head = [r for r in dev if r.event_ms < head_end]
    search_end = max(r.event_ms for r in dev)
    assert all(r.event_ms <= search_end for r in head), "冒烟事件越出搜索窗（guard）"
    for feature, label in (("z_J", "联合臂"), ("z_S", "单书臂")):
        std = fra.Standardizer.fit(head, (feature,))
        try:
            means, best = tau_cv(head, feature)  # 折表恒 DEV_START 锚（规格口径）
        except RuntimeError:
            # 冒烟局部面（60 场集中单月）无 DEV_START 锚可用折——机械回退：
            # 折锚=head 起点（仅证明仪器可执行；正式 CV 折表恒 DEV_START 锚）
            head_dt = datetime.fromtimestamp(head[0].event_ms / 1000, tz=BEIJING)
            end_dt = datetime.fromtimestamp(max(r.event_ms for r in head) / 1000 + 3600, tz=BEIJING)
            losses: dict[float, list[float]] = {t: [] for t in fra.TAU_GRID}
            for tau in fra.TAU_GRID:
                for fold in monthly_folds_events(head, head_dt, end_dt):
                    train, evals = fold["train"], fold["eval"]  # type: ignore[index]
                    if not train or not evals:
                        continue
                    q_tr, z_tr, y_tr = design(train, std, feature, "main")
                    theta, ok = fra.fit_map(q_tr, z_tr, y_tr, tau)
                    if not ok:
                        raise RuntimeError("MAP 未收敛（selftest 回退折）")
                    q_ev, z_ev, y_ev = design(evals, std, feature, "main")
                    p = fra._probs(q_ev, z_ev, theta)
                    losses[tau].extend(-math.log(max(p[i, yv], 1e-12)) for i, yv in enumerate(y_ev))
            means = {t: float(np.mean(v)) for t, v in losses.items() if v}
            if not means:
                raise RuntimeError("回退折亦无 eval——cache 面过窄")
            best = min(means, key=lambda t: (means[t], t))
            say("  [fallback] DEV_START 锚无可用折（冒烟面集中单月）——折锚=head 起点（机械检查专用）")
        say(f"  τ CV[{label}] 逐事件合并 mean log-loss：{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}（冒烟机械产物，不冻结）")
        assert all(math.isfinite(v) for v in means.values()), "τ CV 产物非有限值"
    # 缺失置零检查（§3.3）：置零在 Standardizer.row_vector 层执行
    zj_missing = sum(1 for r in head if r.z["z_J"] is None)
    zs_missing = sum(1 for r in head if r.z["z_S"] is None)
    say(f"  缺失面：z_J None={zj_missing}（J 型主事件外全零）/ z_S None={zs_missing}（S 型外全零）——置零规则生效")
    weights = load_rb_weights()
    kept = weighted_joint_events([r for r in rows if r.window == "搜索"], weights)
    say(f"  加权臂机械检查：r_b 表 {sum(len(v) for v in weights.values())} 书月；搜索窗 J 事件过加权门 {len(kept)}（近似口径，见文件头备案）")
    say("selftest ok：事件级仪器可执行；验证/确认窗未触碰")


def stage_validation(slices_rows: dict[str, list[EventRow]], say: Any) -> dict[str, Any]:
    """两段式 stage 1（读数票启用；本票不执行）——代码即规格载体。"""
    results: dict[str, Any] = {"stage": "validation", "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"), "slices": {}}
    pvals: dict[str, float] = {}
    for name, rows in slices_rows.items():
        dev = [r for r in rows if r.window == "搜索" and r.is_main and r.q is not None]
        val = [r for r in rows if r.window == "验证" and r.is_main and r.q is not None]
        say(f"--- 切片 {name}：主事件样本 搜索 {len(dev)} / 验证 {len(val)}")
        stds: dict[str, fra.Standardizer] = {}
        taus: dict[str, float] = {}
        probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
        for feature, label in (("z_J", "J"), ("z_S", "S")):
            std = fra.Standardizer.fit(dev, (feature,))
            _means, best = tau_cv(dev, feature)
            stds[label], taus[label] = std, best  # 冻结（验证窗读数前；§5.2）
            probs[label] = {
                arm: rolling_predictions(rows, val, std, feature, best, arm) for arm in Q_ARMS
            }
        probs["base"] = {arm: {row_key(r): r.q_of(arm) for r in val if r.q_of(arm)} for arm in Q_ARMS}
        readings: dict[str, Any] = {}
        for arm in Q_ARMS:
            va = [r for r in val if r.q_of(arm)]
            readings[f"D|{name}|{arm}"] = paired_d_reading(va, probs["J"][arm], probs["S"][arm], probs["base"][arm])
            if arm == "main":
                readings[f"ΔLL_J|{name}"] = delta_ll_reading(va, probs["J"][arm], probs["base"][arm])
        # 全事件敏感性样本（§3.2：全部事件入样+按场聚类 SE）
        val_all = [r for r in rows if r.window == "验证" and r.q is not None]
        std_all_j = fra.Standardizer.fit(dev, ("z_J",))
        std_all_s = fra.Standardizer.fit(dev, ("z_S",))
        pj = rolling_predictions(rows, val_all, std_all_j, "z_J", taus["J"], "main")
        ps = rolling_predictions(rows, val_all, std_all_s, "z_S", taus["S"], "main")
        pb = {row_key(r): r.q for r in val_all}
        readings[f"D|{name}|main|all_events"] = paired_d_reading(val_all, pj, ps, pb)
        for thr in (1.00, 1.02, 1.05):
            readings[f"net>{thr:.2f}|{name}"] = secondary_reading(val, probs["J"]["main"], thr)
        results["slices"][name] = {
            "tau": taus,
            "std_frozen": {k: {"mean": dict(v.mean), "sd": dict(v.sd)} for k, v in stds.items()},
            "readings": readings,
        }
        pvals[f"D|{name}"] = readings[f"D|{name}|main"]["p_t"]
        pvals[f"ΔLL_J|{name}"] = readings[f"ΔLL_J|{name}"]["p_t"]
        say(f"  τ 冻结：{taus}；主读数 D[main]: {readings[f'D|{name}|main']}")
    adj = _bh(pvals, M1_FAMILY)
    survivors = sorted(k for k, v in adj.items() if v < 0.05)
    results["bh"] = {"pvals": pvals, "adj": adj, "m1": M1_FAMILY}
    results["gate"] = {"pass": bool(survivors), "survivors": survivors,
                       "rule": "验证窗 BH 校正后单侧 p<0.05 存活→确认窗一次消费（§4.2）"}
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（{survivors or '无'}）==")
    RESULTS_VAL.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def stage_confirmation(slices_rows: dict[str, list[EventRow]], validation: dict[str, Any], say: Any) -> dict[str, Any]:
    """两段式 stage 2（读数票启用；本票不执行）——一次性消费，读后封窗。"""
    if not validation["gate"]["pass"]:
        say("== confirmation：GATE=FAIL——确认窗未消费 ==")
        return {"stage": "confirmation", "consumed": False}
    say("== confirmation：GATE=PASS——确认窗一次性消费（主+次+锚臂）==")
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    for name, rows in slices_rows.items():
        conf = [r for r in rows if r.window == "确认" and r.is_main and r.q is not None]
        pool = [r for r in rows if r.window in ("搜索", "验证") and r.is_main and r.q is not None]
        val_model = validation["slices"][name]
        probs: dict[str, dict[str, tuple[float, float, float]]] = {}
        for feature, label in (("z_J", "J"), ("z_S", "S")):
            std = val_model["std_frozen"][label]
            theta = _single_fit(pool, std, feature, val_model["tau"][label])
            probs[label] = _predict(conf, std, feature, theta)
        probs["base"] = {row_key(r): r.q for r in conf}
        cells = {"D": paired_d_reading(conf, probs["J"], probs["S"], probs["base"]),
                 "ΔLL_J": delta_ll_reading(conf, probs["J"], probs["base"])}
        for thr in (1.00, 1.02, 1.05):
            cells[f"net>{thr:.2f}"] = secondary_reading(conf, probs["J"], thr)
        results["cells"][name] = cells
        say(f"  确认主读数 D|{name}: {cells['D']}")
    RESULTS_CONF.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def _bh(pvals: dict[str, float], m: int) -> dict[str, float]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


def _single_fit(rows: list[EventRow], std: fra.Standardizer, feature: str, tau: float) -> np.ndarray:
    q, z, y = design(rows, std, feature, "main")
    theta, ok = fra.fit_map(q, z, y, tau)
    if not ok:
        raise RuntimeError("确认窗单次 refit 未收敛")
    return theta


def _predict(rows: list[EventRow], std: fra.Standardizer, feature: str, theta: np.ndarray) -> dict[str, tuple[float, float, float]]:
    q, z, _ = design(rows, std, feature, "main")
    p = fra._probs(q, z, theta)
    return {row_key(r): (float(pp[0]), float(pp[1]), float(pp[2])) for r, pp in zip(rows, p, strict=True)}


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "validation", "confirmation"), required=True)
    parser.add_argument("--cache", default=None)
    args = parser.parse_args()
    say = print
    say(f"=== 票 16 路线 B 事件级拟合读数器 · stage={args.stage} · {datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ===")
    cache = Path(args.cache) if args.cache else None
    if args.stage == "selftest":
        stage_selftest(cache, say)
        return
    # 读数票另开：本票上下文不消费验证/确认窗（guard——读数未授权）
    say("validation/confirmation 消费属读数票（预注册 §4.2 两段式；本票=判读前置件）。")
    say("仪器已落位（stage_validation/stage_confirmation 代码即规格载体）；未执行，零读数产出。")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
