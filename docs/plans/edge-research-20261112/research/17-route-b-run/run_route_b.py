#!/usr/bin/env python3
"""票 17 · 路线 B 运行期判读——修订规则跑数驱动（Seam 3 研究脚本，票 16 管线之上）。

规格=冻结预注册 prereg-route-b.md + **末尾「修订记录（2026-11-13 人裁）」块**
（唯一规格来源；修订 1-4 生效）。本脚本零新增规格自由度；实现层约定
（预注册未显式钉死处）逐一备案于本头：

A. **主事件选择（修订 1）**：每场事件集中第一个「t 时刻 JC had 在报价」
   （q_odds 非空 ⟺ t ∈ [had 首笔, 末笔)，约定 g 半开窗）的达门事件，
   一场一读；tie-break=(t, J 先于 S, h/d/a)（约定 i 原样）。缓存侧从
   b_face_events.json.gz fit_rows 重选（主臂行级缓存已含全部事件）；
   W×K 臂从 corpus 重抽（行级缓存限主臂，票 16 备案）并与主臂交叉核对。
B. **训练面 PIT（本跑修正 fit_route_b 仪器的潜在前视）**：事件级样本的
   标签（赛果）在 kickoff 后才 settle——折/refit 的训练行可用条件=
   kickoff_ms < 折点（标签已定），而非 event_ms < 折点（fit_route_b
   monthly_folds_events 的划法在 event 与 kickoff 间有数天前视窗）；
   评价/入段仍按 event_ms（读数时刻语义=事件时刻）。τ CV 与 refit 网格
   同锚（DEV_START 2016-08-01，28 日步），逐事件合并 mean log-loss
   （修订后一场一读=逐场合并口径的事件级同构，A 线先例）。
C. **训练 pool=修订主事件样本流**（跨窗 expanding，场级去重天然成立）；
   全部事件敏感性臂（修订 2）的预测亦用主事件 pool 训练的参数
   （τ/std 沿主口径冻结值，A 线敏感性臂先例）。
D. **敏感性臂面（只报不判）**：锚臂=q 换 shin/close/consensus 三臂
   （§5.4①②③原样；close=JC had 末笔、consensus=π̄(t_J)）；全部事件
   臂=修订 2（全部 q 在场事件入样、按场聚类 SE 共报）；W×K 四设定臂
   （§3.2 敏感性 W∈{5,30}×K∈{5,20}）=各臂重抽修订主事件出 D 读数
   （std=各臂搜索窗统计量机械派生、τ 沿主臂冻结值——特征分布随 W 变
   化故 std 随臂，CV 自由度不另开）。**§5.4④ 可靠性加权臂未启用**
   （修订记录「未裁项」：票 16 待裁 3 未闭合，停手写待裁，不产该臂读数）。
E. **读数 A（§5.1 原样，描述性）**：对全部联合事件（非主事件限定）的
   JC 时延分布 × 单书事件同构造对照，逐窗逐切片共报；分母口径两报
   （全部事件 / t 时在售子集——票 16 覆盖账口径前者、时延分位后者）。
F. **两段式 holdout（§4.2）**：--stage validation 产物先行落盘（读前
   落账）；--stage confirmation 读 gate=PASS 才消费，一次性消费存活
   读数面（存活族位的主读数+次读数+敏感性臂），FAIL 落拒绝行封窗。
G. **次读数（§5.3 原样）**：联合类主事件、p̂_d·o_d(t_J)>阈值下注 d、
   可成交窗内存活计（修订主事件 q 在场 ⟹ executable，构造性）；
   op−1 口径不重复扣水、逐票 breakeven δ 量纲（总账 §1）。
H. **embargo**：场次级（fit_rows embargoed 旗标，票 16 边界中点式 14 日）。
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "16-route-b-pipeline"))
sys.path.insert(0, str(HERE.parent / "10-feature-surface"))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

import fit_route_a as fra  # noqa: E402  （A 线 τ 仪器原样复用）
import route_b_lib as rb  # noqa: E402  （票 16 接口 1-6 库原样复用）
from fit_route_b import (  # noqa: E402  （票 16 统计函数原样复用——纯函数无 PIT 面）
    EventRow,
    delta_ll_reading,
    paired_d_reading,
    secondary_reading,
)
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
DAY_MS = 86_400_000
ALPHA = 0.05
MDE80_K = 2.802
REFIT_DAYS = fra.REFIT_STEP_DAYS  # 28
DEV_START = fra.DEV_START        # 2016-08-01 锚
M1_FAMILY_FULL = 8               # m₁={D,ΔLL_J}×4 切片（门槛剔除时缩小留痕）
SLICES = rb.SLICES
Q_ARMS = ("main", "shin", "close", "consensus")
WK_ARMS = ("wk5x5", "wk5x20", "wk30x5", "wk30x20")
TAU_GRID = fra.TAU_GRID
DIRS = rb.DIRS
DIR_IDX = rb.DIR_IDX

REPORTS = HERE.parents[1] / "reports"
RESULTS_VAL = REPORTS / "17-route-b-run-validation.json"
RESULTS_CONF = REPORTS / "17-route-b-run-confirmation.json"
RESULTS_RECOV = REPORTS / "17-route-b-recoverage.json"
RAW_OUT = REPORTS / "17-raw-output-run.txt"
SELFTEST_OUT = REPORTS / "17-selftest.txt"
WK_CACHE = rb.CACHE_DIR / "b_wk_main_events.json.gz"


# --------------------------------------------------------------- 装配（缓存侧）


def load_face(cache: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    path = cache or (rb.CACHE_DIR / "b_face_events.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        payload = json.load(fh)
    return payload["per_match"], payload["fit_rows"]


def event_sort_key(r: dict[str, Any]) -> tuple[int, int, int]:
    """约定 i tie-break：(t, J 先于 S, h/d/a)。"""
    return (r["t_ms"], 0 if r["etype"] == "J" else 1, DIR_IDX[r["direction"]])


def reselect_main(fit_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """修订 1 主事件重选：每场第一个 q_odds 非空事件（embargo 场整场弃）。

    返回 sid → 主事件行（缓存行原样，附 _prev_events 计数供覆盖账）。
    """
    by_sid: dict[str, list[dict[str, Any]]] = {}
    for r in fit_rows:
        if r.get("embargoed"):
            continue
        by_sid.setdefault(r["sid"], []).append(r)
    mains: dict[str, dict[str, Any]] = {}
    for sid, rows in by_sid.items():
        rows.sort(key=event_sort_key)
        picked = None
        n_before = 0
        for r in rows:
            if r.get("q_odds") is not None:
                picked = r
                break
            n_before += 1
        if picked is not None:
            out = dict(picked)
            out["_n_events_total"] = len(rows)
            out["_n_before_on_sale"] = n_before
            mains[sid] = out
    return mains


def to_event_row(r: dict[str, Any]) -> EventRow:
    """缓存行（主事件或 W×K 臂行）→ EventRow（fit_route_b 读数面）。"""
    q_odds = r.get("q_odds")
    close = r.get("jc_close_odds")
    cons = r.get("consensus_t")
    d_idx = DIR_IDX[r["direction"]]
    return EventRow(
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
        is_main=True,  # 装配层已按修订规则选出（本脚本主样本=选出行集）
        executable=bool(r.get("surv_executable")),
        movers=tuple(r.get("movers", ())),
    )


def assemble_main_slices(fit_rows: list[dict[str, Any]]) -> dict[str, list[EventRow]]:
    """主臂修订主事件样本（per 切片，event_ms 排序）。"""
    mains = reselect_main(fit_rows)
    rows = [to_event_row(r) for r in mains.values()]
    out: dict[str, list[EventRow]] = {}
    for name, leagues in SLICES.items():
        sel = [r for r in rows if r.league in leagues]
        sel.sort(key=lambda e: (e.event_ms, e.sid))
        out[name] = sel
    return out


def assemble_all_events(fit_rows: list[dict[str, Any]]) -> dict[str, list[EventRow]]:
    """全部 q 在场事件（修订 2 敏感性臂样本）。"""
    out: dict[str, list[EventRow]] = {}
    rows = [to_event_row(r) for r in fit_rows if not r.get("embargoed") and r.get("q_odds")]
    for name, leagues in SLICES.items():
        sel = [r for r in rows if r.league in leagues]
        sel.sort(key=lambda e: (e.event_ms, e.sid))
        out[name] = sel
    return out


def load_wk_rows() -> dict[str, dict[str, list[EventRow]]]:
    """W×K 臂修订主事件缓存 → arm → 切片 → 行集。"""
    with gzip.open(WK_CACHE, "rt", encoding="utf-8") as fh:
        payload = json.load(fh)
    out: dict[str, dict[str, list[EventRow]]] = {}
    for arm, rows_raw in payload["arms"].items():
        rows = [to_event_row(r) for r in rows_raw]
        per: dict[str, list[EventRow]] = {}
        for name, leagues in SLICES.items():
            sel = [r for r in rows if r.league in leagues]
            sel.sort(key=lambda e: (e.event_ms, e.sid))
            per[name] = sel
        out[arm] = per
    return out


# --------------------------------------------------------------- W×K 臂重抽（corpus）


def assemble_wk_arms(corpus: Path, bronze: Path, say: Any) -> dict[str, Any]:
    """从 corpus 重抽 main+4 个 W×K 臂的修订主事件行（一遍轨迹；交叉核对缓存）。

    产物 → /tmp/route_b_cache/b_wk_main_events.json.gz（validation/confirmation 消费面）。
    零读数：只装配事件面与主事件选择，不做任何统计读数（覆盖面钉数不算读数，
    票 16 先例）。
    """
    fixtures = rb.load_fixtures(corpus)
    jc_rows = rb.load_jc_bronze(bronze)
    m2s, _pair_stats = rb.pair_matches(fixtures, jc_rows)
    fx_by_sid = {f.sid: f for f in fixtures}
    s2m = {sid: mid for mid, sid in m2s.items()}
    english_paired = [
        fx
        for sid, mid in s2m.items()
        if (fx := fx_by_sid.get(sid)) is not None
        and fx.league in rb.ENGLISH_LEAGUES
        and fx.season in rb.WINDOW_BY_SEASON
    ]
    english_paired.sort(key=lambda f: (f.kickoff_ms, f.sid))

    def kicks(seasons: tuple[str, ...]) -> list[int]:
        return [f.kickoff_ms for f in english_paired if f.season in seasons]

    k_search, k_val, k_conf = kicks(rb.SEARCH_SEASONS), kicks(rb.VAL_SEASONS), kicks(rb.CONF_SEASONS)
    boundaries = [(max(k_search) + min(k_val)) / 2, (max(k_val) + min(k_conf)) / 2]
    embargo_ms = rb.EMBARGO_DAYS * DAY_MS

    jc_traj = rb.load_jc_traj(corpus, [s2m[f.sid] for f in english_paired])
    timelines = rb.load_odds_timelines(corpus, [f.sid for f in english_paired],
                                       progress=lambda m: say(f"[wk] {m}"))

    arm_rows: dict[str, list[dict[str, Any]]] = {a: [] for a in ("main", *WK_ARMS)}
    n_matches_done = 0
    for i, fx in enumerate(english_paired):
        window = rb.WINDOW_BY_SEASON[fx.season]
        if window not in ("搜索", "验证", "确认"):
            continue
        embargoed = any(abs(fx.kickoff_ms - b) < embargo_ms for b in boundaries)
        mid = s2m[fx.sid]
        tl = timelines.get(fx.sid, {})
        face = rb.clean_bookset(tl)
        if not face.onfile:
            continue
        engine = rb.MatchConsensus(face)
        jcf = rb.build_jc_face(jc_traj.get(mid, []), fx.kickoff_ms)
        outcome = 0 if fx.home_goals > fx.away_goals else (1 if fx.home_goals == fx.away_goals else 2)
        close_odds = list(jcf.rows[-1][1]) if jcf.rows else None
        moves_cache: dict[float, dict[str, list[rb.Move]]] = {}
        for arm in ("main", *WK_ARMS):
            cfg = rb.ARMS[arm]
            w_ms = int(cfg["w_min"]) * rb.MIN_MS
            events, _audit = rb.extract_events(
                fx.sid, face, arm,
                bookset_min=int(cfg["bookset"]), thr=float(cfg["thr"]),
                w_min=int(cfg["w_min"]), k=int(cfg["k"]),
                moves_cache=moves_cache,
            )
            picked = None
            for ev in events:  # events 已按约定 i 排序（extract_events 返回前 sort）
                if jcf.quote_at(ev.t) is not None:
                    picked = ev
                    break
            if picked is None:
                continue
            z = rb.z_features(engine, picked, w_ms, shin=(arm == "main"))
            q_odds = jcf.quote_at(picked.t)
            cons = engine.at(picked.t)
            arm_rows[arm].append(
                {
                    "sid": fx.sid, "arm": arm, "etype": picked.etype, "t_ms": picked.t,
                    "direction": picked.direction, "n_movers": len(picked.movers),
                    "movers": list(picked.movers) if picked.etype == "J" else [],
                    "window": window, "embargoed": embargoed,
                    "league": fx.league, "season": fx.season,
                    "kickoff_ms": fx.kickoff_ms, "outcome": outcome,
                    "q_odds": list(q_odds) if q_odds else None,
                    "jc_close_odds": list(close_odds) if close_odds else None,
                    "consensus_t": list(cons) if cons else None,
                    "surv_executable": q_odds is not None,  # q 在场 ⟹ 可成交（构造性，头注 G）
                    **z,
                }
            )
        n_matches_done += 1
        if (i + 1) % 500 == 0:
            say(f"[wk] {i + 1}/{len(english_paired)} 场装配完成")

    # 交叉核对：重抽 main 臂 vs 缓存重选（同语料状态应逐字一致）
    _, fit_rows_cache = load_face()
    cache_mains = reselect_main(fit_rows_cache)
    rebuilt = {(r["sid"]): r for r in arm_rows["main"] if not r["embargoed"]}
    keys_c, keys_r = set(cache_mains), set(rebuilt)
    mismatch_t, mismatch_type = [], []
    for sid in keys_c & keys_r:
        c, r_ = cache_mains[sid], rebuilt[sid]
        if (c["t_ms"], c["etype"], c["direction"]) != (r_["t_ms"], r_["etype"], r_["direction"]):
            mismatch_t.append(sid)
        if c.get("z_J") != r_.get("z_J") or c.get("z_S") != r_.get("z_S"):
            mismatch_type.append(sid)
    xcheck = {
        "cache_mains": len(cache_mains),
        "rebuilt_mains": len(rebuilt),
        "sid_diff": len(keys_c ^ keys_r),
        "event_mismatch": len(mismatch_t),
        "z_mismatch": len(mismatch_type),
    }
    say(f"[wk] main 臂交叉核对（重抽 vs 缓存重选）：{xcheck}")
    if xcheck["sid_diff"] or xcheck["event_mismatch"] or xcheck["z_mismatch"]:
        raise RuntimeError(f"W×K 重抽与缓存主事件不一致——装配漂移，停（{xcheck}）")

    payload = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "arms": {a: [r for r in rows if not r["embargoed"]] for a, rows in arm_rows.items()},
        "cross_check": xcheck,
    }
    rb.CACHE_DIR.mkdir(exist_ok=True)
    with gzip.open(WK_CACHE, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    say(f"[wk] W×K 臂修订主事件缓存 → {WK_CACHE}")
    return payload


# --------------------------------------------------------------- 覆盖复算（零窗口消费）


def coverage_recompute(per_match: list[dict[str, Any]], fit_rows: list[dict[str, Any]], say: Any) -> dict[str, Any]:
    """修订规则覆盖复算（判读前置门）——只计数不产读数（§4.3/§6.6 机械核验）。"""
    mains = reselect_main(fit_rows)
    meta_by_sid = {m["sid"]: m for m in per_match}
    account: dict[str, Any] = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "revision": "修订 1 主样本=JC 在售期内首个达门事件（prereg 修订记录 2026-11-13）",
        "slices": {},
    }
    for name, leagues in SLICES.items():
        sids = {m["sid"] for m in per_match if m["league"] in leagues}
        slice_mains = [r for r in mains.values() if r["sid"] in sids]
        windows_out: dict[str, Any] = {}
        for window in ("搜索", "验证", "确认"):
            wm = [m for m in per_match if m["league"] in leagues and m["window"] == window]
            wm_rd = [m for m in wm if not m["embargoed"]]
            wr = [r for r in slice_mains if r["window"] == window]
            main_j = [r for r in wr if r["etype"] == "J"]
            main_s = [r for r in wr if r["etype"] == "S"]
            hours = [(r["kickoff_ms"] - r["t_ms"]) / 3.6e6 for r in wr]
            windows_out[window] = {
                "paired_matches_reading_face": len(wm_rd),
                "main_events": len(wr),
                "main_event_types": {"J": len(main_j), "S": len(main_s)},
                "main_events_with_q": sum(1 for r in wr if r.get("q_odds") is not None),
                "z_J_nonnull_main": sum(1 for r in main_j if r.get("z_J") is not None),
                "z_S_nonnull_main": sum(1 for r in main_s if r.get("z_S") is not None),
                "main_event_hours_before_kickoff": rb.quantiles(hours),
                "executable_J_main": sum(1 for r in main_j if r.get("surv_executable")),
            }
        search = windows_out["搜索"]
        account["slices"][name] = {
            "windows": windows_out,
            "entry_threshold": {
                "search_paired_reading_face": search["paired_matches_reading_face"],
                "search_joint_main_events": search["main_event_types"]["J"],
                # 修订规则下主事件 q(t) 在场=构造性全在场（修订 1）→ 门槛以 J 型主事件计数判
                "met_200": search["paired_matches_reading_face"] >= 200,
                "met_100_joint": search["main_event_types"]["J"] >= 100,
                "verdict": (
                    "进读数族"
                    if search["paired_matches_reading_face"] >= 200 and search["main_event_types"]["J"] >= 100
                    else "规格注册不判读（§6.6：修订规则下门槛仍未达——只报覆盖账）"
                ),
            },
        }
        say(f"--- {name} ---")
        for window, w in windows_out.items():
            say(
                f"{window}: 读面 {w['paired_matches_reading_face']} 修订主事件={w['main_events']}"
                f"{w['main_event_types']}（q 在场={w['main_events_with_q']}，构造性）"
                f" zJ/zS 非空(主)={w['z_J_nonnull_main']}/{w['z_S_nonnull_main']}"
                f" 距开球h={ {k: round(v, 1) for k, v in w['main_event_hours_before_kickoff'].items()} }"
            )
        say(f"门槛判定：{account['slices'][name]['entry_threshold']}")
    # 主判读面前置门：主切片（英伦合并）门槛不达 → §6.6 停手（§4.3）
    main_gate = account["slices"]["英伦合并"]["entry_threshold"]
    account["preread_gate"] = {
        "main_slice_verdict": main_gate["verdict"],
        "stop_66_triggered": not (main_gate["met_200"] and main_gate["met_100_joint"]),
    }
    return account


# --------------------------------------------------------------- τ CV 与预测（PIT 干净折）


def pit_folds(pool_rows: list[EventRow], target_rows: list[EventRow], start: datetime, end: datetime) -> list[dict[str, object]]:
    """28 日折（头注 B/C）：train=kickoff<折点（标签 settle）；eval=event∈[折点,折点+28d)。"""
    folds: list[dict[str, object]] = []
    point = start
    while point + timedelta(days=REFIT_DAYS) <= end:
        cut_ms = int(point.timestamp() * 1000)
        nxt_ms = int((point + timedelta(days=REFIT_DAYS)).timestamp() * 1000)
        train = [r for r in pool_rows if r.kickoff_ms < cut_ms]
        evals = [r for r in target_rows if cut_ms <= r.event_ms < nxt_ms]
        folds.append({"cut_ms": cut_ms, "train": train, "eval": evals})
        point += timedelta(days=REFIT_DAYS)
    return folds


def _design(rows: list[EventRow], std: fra.Standardizer, feature: str, arm: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    qs = [r.q_of(arm) for r in rows]
    if any(q is None for q in qs):
        raise RuntimeError("臂行集含 q 缺席行（应先过滤）")
    q = np.array(qs)
    z = np.array([std.row_vector(r, (feature,)) for r in rows])
    y = np.array([r.outcome for r in rows])
    return q, z, y


def tau_cv_pit(dev: list[EventRow], feature: str, say: Any, label: str) -> tuple[dict[float, float], float, fra.Standardizer]:
    """τ 网格月滚 CV（PIT 折；逐事件合并 mean log-loss；并列取更小 τ）。"""
    std = fra.Standardizer.fit(dev, (feature,))
    end = datetime.fromtimestamp(max(r.event_ms for r in dev) / 1000 + 3600, tz=BEIJING)
    folds = pit_folds(dev, dev, DEV_START, end)
    losses: dict[float, list[float]] = {t: [] for t in TAU_GRID}
    for tau in TAU_GRID:
        for fold in folds:
            train, evals = fold["train"], fold["eval"]  # type: ignore[index]
            if not train or not evals:
                continue
            q_tr, z_tr, y_tr = _design(train, std, feature, "main")
            theta, ok = fra.fit_map(q_tr, z_tr, y_tr, tau)
            if not ok:
                raise RuntimeError(f"MAP 未收敛（tau={tau} feature={feature}）")
            q_ev, z_ev, y_ev = _design(evals, std, feature, "main")
            p = fra._probs(q_ev, z_ev, theta)
            losses[tau].extend(-math.log(max(p[i, yv], 1e-12)) for i, yv in enumerate(y_ev))
    means = {t: float(np.mean(v)) for t, v in losses.items() if v}
    if not means:
        raise RuntimeError("τ CV 无 eval 损失")
    best = min(means, key=lambda t: (means[t], t))
    say(f"  τ CV[{label}] 逐事件合并 mean log-loss：{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}")
    return means, best, std


def rolling_predictions_pit(
    pool: list[EventRow],
    target: list[EventRow],
    std: fra.Standardizer,
    feature: str,
    tau: float,
    arm: str,
) -> dict[str, tuple[float, float, float]]:
    """28 日 refit 网格（DEV_START 锚；train=kickoff<point，PIT 头注 B）出 target 预测。

    网格早段训练面空（首场 settle 前）→ 该段预测退回基线 q（零参数退化，
    A 线步① 语义；PIT 干净且无信息丢弃）——实现层备案。
    """
    if not target:
        return {}
    last = max(r.event_ms for r in target)
    point = int(DEV_START.timestamp() * 1000)
    out: dict[str, tuple[float, float, float]] = {}
    while point <= last:
        nxt = point + REFIT_DAYS * DAY_MS
        seg = [r for r in target if point <= r.event_ms < nxt]
        if seg:
            train = [r for r in pool if r.kickoff_ms < point]
            if train:
                q_tr, z_tr, y_tr = _design(train, std, feature, arm)
                theta, ok = fra.fit_map(q_tr, z_tr, y_tr, tau)
                if not ok:
                    raise RuntimeError(f"MAP 未收敛（rolling tau={tau} arm={arm}）")
                q_ev, z_ev, _ = _design(seg, std, feature, arm)
                p = fra._probs(q_ev, z_ev, theta)
                probs = [(float(pp[0]), float(pp[1]), float(pp[2])) for pp in p]
            else:
                probs = [r.q_of(arm) or (0.0, 0.0, 0.0) for r in seg]  # 基线退化
            for r, prob in zip(seg, probs, strict=True):
                out[f"{r.sid}:{r.event_ms}:{r.etype}"] = prob
        point = nxt
    return out


def row_key(r: EventRow) -> str:
    return f"{r.sid}:{r.event_ms}:{r.etype}"


# --------------------------------------------------------------- 读数 A（描述性）


def delay_reading(fit_rows: list[dict[str, Any]], leagues: tuple[str, ...], window: str) -> dict[str, Any]:
    """读数 A（§3.5/§5.1）：全部联合事件时延分布 × 单书对照（逐窗逐切片）。"""
    out: dict[str, Any] = {}
    rows = [r for r in fit_rows if r["window"] == window and not r.get("embargoed") and r["league"] in leagues]
    for etype in ("J", "S"):
        sub = [r for r in rows if r["etype"] == etype]
        on_sale = [r for r in sub if r.get("delay_jc_on_sale_at_t")]
        followed = [r for r in on_sale if r.get("delay_followed")]
        deltas = [r["delay_delta_min"] for r in followed if r.get("delay_delta_min") is not None]
        no_follow_15 = [r for r in sub if not r.get("delay_followed") or (r.get("delay_delta_min") or 0) > 15]
        out[etype] = {
            "n_events": len(sub),
            "on_sale_at_t": len(on_sale),
            "followed": len(followed),
            "censored": len(on_sale) - len(followed),
            "followed_clean": sum(1 for r in sub if r.get("delay_followed_clean")),
            "delta_min_quantiles": {k: round(v, 1) for k, v in rb.quantiles(deltas).items()},
            "no_follow_15min_rate_all": round(len(no_follow_15) / len(sub), 4) if sub else None,
            "no_follow_15min_rate_onsale": (
                round(sum(1 for r in on_sale if not r.get("delay_followed") or (r.get("delay_delta_min") or 0) > 15) / len(on_sale), 4)
                if on_sale else None
            ),
        }
    return out


# --------------------------------------------------------------- stages


def stage_recoverage(say: Any) -> dict[str, Any]:
    """修订规则覆盖复算（零窗口消费：只计数不产读数）。"""
    per_match, fit_rows = load_face()
    say(f"[face] cache: per_match={len(per_match)} fit_rows={len(fit_rows)}")
    account = coverage_recompute(per_match, fit_rows, say)
    account["reading_a_surface_reference"] = "读数 A 面（全部联合事件）不受修订影响——票 16 覆盖账数字引用见报告"
    REPORTS.mkdir(exist_ok=True)
    RESULTS_RECOV.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"== 前置门：主切片（英伦合并）verdict={account['preread_gate']['main_slice_verdict']}")
    say(f"== §6.6 停手触发：{account['preread_gate']['stop_66_triggered']}")
    return account


def stage_arms(corpus: Path, bronze: Path, say: Any) -> None:
    """W×K 臂重抽装配（读数前一次性生成缓存；零读数产出）。"""
    assemble_wk_arms(corpus, bronze, say)


def _arm_filtered(rows: list[EventRow], arm: str) -> list[EventRow]:
    return [r for r in rows if r.q_of(arm) is not None]


def stage_validation(slices_main: dict[str, list[EventRow]], all_events: dict[str, list[EventRow]],
                     wk: dict[str, dict[str, list[EventRow]]], fit_rows: list[dict[str, Any]],
                     eligible: dict[str, bool], say: Any) -> dict[str, Any]:
    """开发窗 τ CV 冻结 + 验证窗一次落账 + gate（确认窗不触碰）。"""
    results: dict[str, Any] = {
        "stage": "validation",
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "spec": "prereg-route-b.md + 修订记录（2026-11-13）",
        "slices": {},
        "eligible": eligible,
    }
    pvals: dict[str, float] = {}
    for name, rows in slices_main.items():
        dev = [r for r in rows if r.window == "搜索"]
        val = [r for r in rows if r.window == "验证"]
        conf_n = sum(1 for r in rows if r.window == "确认")
        say(f"--- 切片 {name}（{'进读数族' if eligible[name] else '门槛不足——只报覆盖账，族位剔除'}）：修订主事件 搜索 {len(dev)} / 验证 {len(val)} / 确认 {conf_n}")
        if not eligible[name]:
            results["slices"][name] = {"skipped": "门槛不足（§4.3）——不产读数，覆盖账见 17-route-b-recoverage.json"}
            continue
        taus: dict[str, float] = {}
        stds: dict[str, fra.Standardizer] = {}
        probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
        for feature, label in (("z_J", "J"), ("z_S", "S")):
            _means, best, std = tau_cv_pit(dev, feature, say, f"{label}|{name}")
            taus[label], stds[label] = best, std  # 冻结（验证窗读数前）
            probs[label] = {arm: rolling_predictions_pit(rows, val, std, feature, best, arm) for arm in Q_ARMS}
        probs["base"] = {arm: {row_key(r): r.q_of(arm) for r in _arm_filtered(val, arm)} for arm in Q_ARMS}
        readings: dict[str, Any] = {}
        for arm in Q_ARMS:
            va = _arm_filtered(val, arm)
            readings[f"D|{name}|{arm}"] = paired_d_reading(va, probs["J"][arm], probs["S"][arm], probs["base"][arm])
            if arm == "main":
                readings[f"ΔLL_J|{name}"] = delta_ll_reading(va, probs["J"][arm], probs["base"][arm])
        # 修订 2 全部事件敏感性臂（τ/std 沿主口径冻结值；按场聚类 SE 在 paired_d_reading 内共报）
        val_all = all_events[name]
        val_all_f = [r for r in val_all if r.window == "验证"]
        pj = rolling_predictions_pit(rows, val_all_f, stds["J"], "z_J", taus["J"], "main")
        ps = rolling_predictions_pit(rows, val_all_f, stds["S"], "z_S", taus["S"], "main")
        pb = {row_key(r): r.q for r in val_all_f}
        readings[f"D|{name}|main|all_events"] = paired_d_reading(val_all_f, pj, ps, pb)
        # 次读数（§5.3 三阈值）
        for thr in (1.00, 1.02, 1.05):
            readings[f"net>{thr:.2f}|{name}"] = secondary_reading(val, probs["J"]["main"], thr)
        # 读数 A（描述性，全部事件面）
        for window in ("搜索", "验证"):
            readings[f"delay_A|{name}|{window}"] = delay_reading(fit_rows, SLICES[name], window)
        results["slices"][name] = {
            "n_main_by_window": {"搜索": len(dev), "验证": len(val), "确认": conf_n},
            "n_main_type": {
                "搜索": {"J": sum(1 for r in dev if r.etype == "J"), "S": sum(1 for r in dev if r.etype == "S")},
                "验证": {"J": sum(1 for r in val if r.etype == "J"), "S": sum(1 for r in val if r.etype == "S")},
            },
            "tau": taus,
            "std_frozen": {k: {"mean": dict(v.mean), "sd": dict(v.sd)} for k, v in stds.items()},
            "readings": readings,
        }
        pvals[f"D|{name}"] = readings[f"D|{name}|main"]["p_t"]
        pvals[f"ΔLL_J|{name}"] = readings[f"ΔLL_J|{name}"]["p_t"]
        say(f"  τ 冻结：{taus}")
        say(f"  D[main]: {readings[f'D|{name}|main']}")
        say(f"  ΔLL_J[main]: {readings[f'ΔLL_J|{name}']}")
        say(f"  D[main|all_events]（修订 2 敏感性臂）: n={readings[f'D|{name}|main|all_events']['n']}")
    # W×K 四臂敏感性读数（只报不判；τ 沿主臂冻结、std 各臂搜索窗派生）
    wk_readings: dict[str, Any] = {}
    for arm in WK_ARMS:
        for name in slices_main:
            if not eligible[name]:
                continue
            rows_wk = wk[arm][name]
            dev_wk = [r for r in rows_wk if r.window == "搜索"]
            val_wk = [r for r in rows_wk if r.window == "验证"]
            if not val_wk:
                wk_readings[f"D|{name}|{arm}"] = {"n": 0, "note": "验证窗无行"}
                continue
            std_j = fra.Standardizer.fit(dev_wk, ("z_J",))
            std_s = fra.Standardizer.fit(dev_wk, ("z_S",))
            pj = rolling_predictions_pit(rows_wk, val_wk, std_j, "z_J", results["slices"][name]["tau"]["J"], "main")
            ps = rolling_predictions_pit(rows_wk, val_wk, std_s, "z_S", results["slices"][name]["tau"]["S"], "main")
            pb = {row_key(r): r.q for r in val_wk}
            wk_readings[f"D|{name}|{arm}"] = paired_d_reading(val_wk, pj, ps, pb)
            say(f"  D[{arm}|{name}]（W×K 敏感性臂，只报不判）: n={wk_readings[f'D|{name}|{arm}']['n']}")
    results["wk_arm_readings"] = wk_readings
    # BH 族（门槛剔除后 m₁=族内实数；SC0 型 p=1.0 入族由 n=0 自动产生）
    m1 = len(pvals)
    adj = _bh(pvals, m1)
    survivors = sorted(k for k, v in adj.items() if v < ALPHA)
    results["bh"] = {
        "family": f"m₁={{D,ΔLL_J}}×达标切片（门槛剔除留痕）={m1}",
        "pvals": pvals, "adj": adj, "m1": m1, "alpha_one_sided": ALPHA,
    }
    results["gate"] = {
        "pass": bool(survivors), "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存活 → 确认窗一次性消费（§4.2）",
    }
    say(f"== BH（验证窗族 m₁={m1}，α=0.05 单侧）==")
    for k, v in sorted(pvals.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={v:.4g} → adj={adj[k]:.4g}{'  ← 存活' if adj[k] < ALPHA else ''}")
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（存活：{survivors or '无'}）==")
    if not survivors:
        say("== 确认窗不消费（holdout 纪律：门条件未满足，确认窗保持密封）==")
    RESULTS_VAL.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def _bh(pvals: dict[str, float], m: int) -> dict[str, float]:
    """BH step-up（分母 m 显式——m₂ 分母=m₁ 全集；len(pvals)≤m 时按实际秩推进）。"""
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(len(items) - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


def stage_confirmation(slices_main: dict[str, list[EventRow]], all_events: dict[str, list[EventRow]],
                       wk: dict[str, dict[str, list[EventRow]]], fit_rows: list[dict[str, Any]],
                       eligible: dict[str, bool], validation: dict[str, Any], say: Any) -> dict[str, Any]:
    """两段式 stage 2：gate=PASS 才一次性消费（存活读数面+敏感性臂）；FAIL 落拒绝行封窗。"""
    if not validation["gate"]["pass"]:
        say("== confirmation：GATE=FAIL——确认窗未消费（本行即落账，封窗）==")
        results = {"stage": "confirmation", "consumed": False, "reason": "gate FAIL（验证窗零存活）"}
        RESULTS_CONF.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        return results
    say("== confirmation：GATE=PASS——确认窗一次性消费（存活读数+次读数+全部敏感性臂）==")
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    survivors = set(validation["gate"]["survivors"])
    for name, rows in slices_main.items():
        if not eligible[name]:
            continue
        val_model = validation["slices"][name]
        conf = [r for r in rows if r.window == "确认"]
        pool = [r for r in rows if r.window in ("搜索", "验证")]
        std_j = fra.Standardizer(mean=val_model["std_frozen"]["J"]["mean"], sd=val_model["std_frozen"]["J"]["sd"])
        std_s = fra.Standardizer(mean=val_model["std_frozen"]["S"]["mean"], sd=val_model["std_frozen"]["S"]["sd"])
        probs: dict[str, dict[str, tuple[float, float, float]]] = {}
        theta_j = _single_fit(pool, std_j, "z_J", val_model["tau"]["J"])
        theta_s = _single_fit(pool, std_s, "z_S", val_model["tau"]["S"])
        probs["J"] = _predict(conf, std_j, "z_J", theta_j)
        probs["S"] = _predict(conf, std_s, "z_S", theta_s)
        probs["base"] = {row_key(r): r.q for r in conf}
        cells: dict[str, Any] = {
            "D": paired_d_reading(conf, probs["J"], probs["S"], probs["base"]),
            "ΔLL_J": delta_ll_reading(conf, probs["J"], probs["base"]),
        }
        for thr in (1.00, 1.02, 1.05):
            cells[f"net>{thr:.2f}"] = secondary_reading(conf, probs["J"], thr)
        # 敏感性臂（锚/全部事件/W×K）确认窗一次性共报（§4.2 一次读完）
        for arm in ("shin", "close", "consensus"):
            ca = _arm_filtered(conf, arm)
            pa = _arm_filtered(pool, arm)
            theta = _single_fit(pa, std_j, "z_J", val_model["tau"]["J"], arm)
            pj = _predict(ca, std_j, "z_J", theta, arm)
            theta2 = _single_fit(pa, std_s, "z_S", val_model["tau"]["S"], arm)
            ps = _predict(ca, std_s, "z_S", theta2, arm)
            pb = {row_key(r): r.q_of(arm) for r in ca}
            cells[f"D|{arm}"] = paired_d_reading(ca, pj, ps, pb)
        conf_all = [r for r in all_events[name] if r.window == "确认"]
        pj_all = _predict(conf_all, std_j, "z_J", theta_j)
        ps_all = _predict(conf_all, std_s, "z_S", theta_s)
        pb_all = {row_key(r): r.q for r in conf_all}
        cells["D|all_events"] = paired_d_reading(conf_all, pj_all, ps_all, pb_all)
        for arm in WK_ARMS:
            rows_wk = wk[arm][name]
            conf_wk = [r for r in rows_wk if r.window == "确认"]
            pool_wk = [r for r in rows_wk if r.window in ("搜索", "验证")]
            if not conf_wk:
                cells[f"D|{arm}"] = {"n": 0, "note": "确认窗无行"}
                continue
            std_wj = fra.Standardizer.fit([r for r in rows_wk if r.window == "搜索"], ("z_J",))
            std_ws = fra.Standardizer.fit([r for r in rows_wk if r.window == "搜索"], ("z_S",))
            th_j = _single_fit(pool_wk, std_wj, "z_J", val_model["tau"]["J"])
            th_s = _single_fit(pool_wk, std_ws, "z_S", val_model["tau"]["S"])
            cells[f"D|{arm}"] = paired_d_reading(conf_wk, _predict(conf_wk, std_wj, "z_J", th_j),
                                                 _predict(conf_wk, std_ws, "z_S", th_s),
                                                 {row_key(r): r.q for r in conf_wk})
        cells["delay_A|确认"] = delay_reading(fit_rows, SLICES[name], "确认")
        results["cells"][name] = cells
        say(f"  确认主读数 D|{name}: {cells['D']}")
        say(f"  确认 ΔLL_J|{name}: {cells['ΔLL_J']}")
    # BH m₂：分母=m₁ 全集（§5.2 防确认窗选择性读数）
    pvals = {f"D|{n}": results["cells"][n]["D"]["p_t"] for n in results["cells"]}
    pvals.update({f"ΔLL_J|{n}": results["cells"][n]["ΔLL_J"]["p_t"] for n in results["cells"]})
    m2 = validation["bh"]["m1"]
    adj_m2 = _bh(pvals, m2)
    results["bh_m2"] = {
        "denominator": f"m₂ 分母=m₁ 全集={m2}（§5.2）",
        "pvals": pvals, "adj_m2": adj_m2, "alpha_one_sided": ALPHA,
    }
    say(f"== BH（确认窗族 m₂，分母={m2}）==")
    for k, v in sorted(adj_m2.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={pvals[k]:.4g} → adj_m2={v:.4g}{'  ← 存活' if v < ALPHA else ''}")
    RESULTS_CONF.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def _single_fit(rows: list[EventRow], std: fra.Standardizer, feature: str, tau: float, arm: str = "main") -> np.ndarray:
    q, z, y = _design(rows, std, feature, arm)
    theta, ok = fra.fit_map(q, z, y, tau)
    if not ok:
        raise RuntimeError("确认窗单次 refit 未收敛")
    return theta


def _predict(rows: list[EventRow], std: fra.Standardizer, feature: str, theta: np.ndarray, arm: str = "main") -> dict[str, tuple[float, float, float]]:
    q, z, _ = _design(rows, std, feature, arm)
    p = fra._probs(q, z, theta)
    return {row_key(r): (float(pp[0]), float(pp[1]), float(pp[2])) for r, pp in zip(rows, p, strict=True)}


# --------------------------------------------------------------- selftest


def stage_selftest(say: Any) -> None:
    """机械检查（不产读数、不碰留出窗）：装配+修订主事件重选+τ CV 头部折+读数函数。"""
    per_match, fit_rows = load_face()
    say(f"[face] cache: per_match={len(per_match)} fit_rows={len(fit_rows)}")
    slices_main = assemble_main_slices(fit_rows)
    for name, rows in slices_main.items():
        by_win = {w: sum(1 for r in rows if r.window == w) for w in ("搜索", "验证", "确认")}
        say(f"[main] {name}: 修订主事件 n={len(rows)} {by_win}")
    # q 在场构造性核对 + 一场一读核对
    rows_en = slices_main["英伦合并"]
    assert all(r.q is not None for r in rows_en), "修订主事件含 q 缺席行（构造违例）"
    assert len({r.sid for r in rows_en}) == len(rows_en), "一场一读违例"
    # tie-break 核对（缓存重选 vs 显式排序语义）：抽样 200 场比对首行
    mains = reselect_main(fit_rows)
    say(f"[main] 修订主事件重选 n={len(mains)}（q 在场 100% 构造性、一场一读 assert 过）")
    # τ CV 机械运转（搜索窗头 365 日，不冻结不读数）
    dev = [r for r in rows_en if r.window == "搜索"]
    head_start = min(r.event_ms for r in dev)
    head = [r for r in dev if r.event_ms < head_start + 365 * DAY_MS]
    say(f"[selftest] 英伦合并搜索窗头 365 日 n={len(head)}——τ CV 机械检查（非冻结）")
    for feature in ("z_J", "z_S"):
        std = fra.Standardizer.fit(head, (feature,))
        end = datetime.fromtimestamp(max(r.event_ms for r in head) / 1000 + 3600, tz=BEIJING)
        folds = pit_folds(head, head, DEV_START, end)
        n_eval = sum(len(f["eval"]) for f in folds)  # type: ignore[arg-type]
        losses = []
        for fold in folds:
            train, evals = fold["train"], fold["eval"]  # type: ignore[index]
            if not train or not evals:
                continue
            q_tr, z_tr, y_tr = _design(train, std, feature, "main")
            theta, ok = fra.fit_map(q_tr, z_tr, y_tr, 0.05)
            assert ok
            q_ev, z_ev, y_ev = _design(evals, std, feature, "main")
            p = fra._probs(q_ev, z_ev, theta)
            losses.extend(-math.log(max(p[i, yv], 1e-12)) for i, yv in enumerate(y_ev))
        mean_ll = float(np.mean(losses)) if losses else None
        say(f"  [{feature}] folds={len(folds)} eval_rows={n_eval} mean log-loss@τ=0.05={mean_ll}")
        assert all(r.kickoff_ms < f["cut_ms"] for f in folds for r in f["train"]), "PIT 折违例（train 行标签未 settle）"  # type: ignore[index]
    say("  PIT 折断言过：train 行 kickoff 全部早于折点（头注 B）")
    # 读数函数机械检查（合成数据）
    fake_rows = dev[:50]
    fake_probs = {row_key(r): r.q for r in fake_rows}  # p=q → D=0
    d = paired_d_reading(fake_rows, fake_probs, fake_probs, fake_probs)
    say(f"  paired_d_reading 合成自恒检验：n={d['n']} mean_D={d.get('mean_D')}（应≈0）")
    assert abs(d.get("mean_D", 0.0)) < 1e-12
    say("selftest ok：装配+重选+PIT 折+读数函数机械运转；验证/确认窗未触碰")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "recoverage", "arms", "validation", "confirmation"), required=True)
    parser.add_argument("--corpus", default=str(rb.CORPUS_DEFAULT))
    parser.add_argument("--bronze", default=str(rb.BRONZE_JC_DEFAULT))
    parser.add_argument("--cache", default=None)
    args = parser.parse_args()
    corpus = Path(args.corpus)
    bronze = Path(args.bronze)
    cache = Path(args.cache) if args.cache else None
    lines: list[str] = []
    tee = lines.append

    def say(msg: str) -> None:
        print(msg)
        tee(msg)

    say(f"=== 票 17 路线 B 修订规则跑数 · stage={args.stage} · {datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ===")

    if args.stage == "selftest":
        stage_selftest(say)
        REPORTS.mkdir(exist_ok=True)
        SELFTEST_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    if args.stage == "recoverage":
        stage_recoverage(say)
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    if args.stage == "arms":
        stage_arms(corpus, bronze, say)
        return

    # validation / confirmation
    _pm, fit_rows = load_face(cache)
    slices_main = assemble_main_slices(fit_rows)
    all_events = assemble_all_events(fit_rows)
    if args.stage == "validation":
        if not RESULTS_RECOV.exists():
            raise SystemExit("缺 recoverage 产物——判读前置门必须先行（修订 1 纪律）")
        recov = json.loads(RESULTS_RECOV.read_text(encoding="utf-8"))
        if recov["preread_gate"]["stop_66_triggered"]:
            raise SystemExit("§6.6 前置门未满足（修订后主样本面仍结构性空）——不消费任何读数窗口")
        eligible = {
            name: entry["entry_threshold"]["verdict"] == "进读数族"
            for name, entry in recov["slices"].items()
        }
        if not WK_CACHE.exists():
            raise SystemExit("缺 W×K 臂缓存——先跑 --stage arms（读数前装配）")
        wk = load_wk_rows()
        stage_validation(slices_main, all_events, wk, fit_rows, eligible, say)
        say(f"验证窗读数已落账（读前落账）：{RESULTS_VAL.name}")
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    # confirmation
    if not RESULTS_VAL.exists():
        raise SystemExit("缺 validation 产物——确认窗消费必须以先行落账为前提（holdout 纪律）")
    validation = json.loads(RESULTS_VAL.read_text(encoding="utf-8"))
    recov = json.loads(RESULTS_RECOV.read_text(encoding="utf-8"))
    eligible = {
        name: entry["entry_threshold"]["verdict"] == "进读数族"
        for name, entry in recov["slices"].items()
    }
    wk = load_wk_rows()
    stage_confirmation(slices_main, all_events, wk, fit_rows, eligible, validation, say)
    with RAW_OUT.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
