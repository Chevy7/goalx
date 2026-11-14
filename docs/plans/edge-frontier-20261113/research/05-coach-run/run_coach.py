#!/usr/bin/env python3
"""票 05 · 教练轴运行期判读——E-44 预注册冻结版逐字执行（Seam 3 研究脚本）。

规格=冻结预注册 prereg-coach.md（2026-11-13 人裁批准，40cc288，唯一规格
来源）。本脚本零新增规格自由度；实现层约定（预注册未显式钉死处）逐一
备案于本头（全部=E-40 run_route_a.py 头注同款约定的教练轴移植）：

1. **消融序**：⓪ 市场基线（p̂=q，零参数，不产增量读数）→ ① +tenure_
   days_diff → ② +newcoach_le3m_diff → ③ +prior_{segments,days,clubs}_
   diff（逐层只加不改，①1+②1+③3=5 特征，差形式主−客）。③' srct 战绩
   臂=规格注册不判读（prereg §2③'：搜索窗可派生率 16.9%/31.4%≪70%
   机械门，不进读数族不耗 BH 自由度）；无 ④（本线消融止于 ③）。
2. **窗口**（prereg §4.1 写死）：搜索 2016/17–2021/22 / 验证 2022/23–
   2023/24 / 确认 2024/25–2025/26，按语料 season 键归属（与票 03 覆盖账
   同键）；2015/16=热身不入面、2026/27 不入窗。**embargo（实现约定
   备案，E-40 头注 §2 逐字）**：窗界=搜索|验证、验证|确认两侧各 14 日，
   边界点取两窗相邻末/首 kickoff 的中点（中点式；本线边界取英超+英冠
   域 fixtures（票面联赛域），非 E-40 的三联赛域）；embargo 场次弃用
   （训练+读数全不入）。
3. **拟合面 vs 读数样本**（prereg §10.1 写死）：拟合面=切片内 anchor
   在场（严格 PIT）∧非 embargo 场次——z 缺失（教练面无覆盖）→标准化
   后 0=贡献置零退回上一步（prereg §1.3 缺失处理，训练面含零回退行）；
   **读数样本=锚∧教练双侧覆盖∧embargo 幸存**（主/次/Shin 臂与逐季诊断
   全部限定在读数样本上）。
4. **切片进入门槛机械复核**（prereg §4.3 写死）：切分后逐窗（搜索/验证/
   确认）联合供给=读数样本计数 ≥200；<200 的（切片×窗）读数按覆盖不足
   剔除留痕（不硬判、不消耗 BH 自由度，prereg §5.1 括号条款——族分母
   随剔除机械收缩）；确认窗族 m₂ 分母仍取 m₁ 全集=6（防选择性读数，
   保守）。搜索窗无读数（τ CV=开发，非读数面），其复核数仅入账。
5. **τ 选择**（prereg §1.3 写死）：每步独立 τ∈{0.05,0.10,0.20}，开发窗
   28 日 expanding 月滚前瞻 CV 逐场合并 mean log-loss 最小者（并列取更小
   τ——E-40 头注 §3 备案同款）；z 标准化=开发窗均值/sd 冻结（统计量随
   validation 产物落盘，确认窗原样复用）；验证窗读数前冻结、确认窗沿用。
6. **refit 节奏**（prereg §1.3 写死，E-40 头注 §4 备案同款）：28 日网格自
   DEV_START(2016-08-01) 连续推进（CV 折表与 refit 网格同锚），段内场次
   用当前参数出预测，训练面=kickoff 严格早于网格点的一切拟合面行
   （expanding 跨窗）；确认窗读数模型=τ 冻结后以「搜索+验证」为训练窗
   的单次 refit，确认窗内只出预测不更新参数。
7. **锚敏感性臂**（prereg §5.3）：ARMS=(main, shin)——q 换 Shin 去水
   （JC SP 同价）重出主读数只报不判；臂的实现口径（E-40 头注 §7 备案
   同款）：特征不变，τ 沿用主口径各步冻结值（τ 按消融步选、不按臂选），
   训练面同步换臂 q；外锚 psc 臂不设（prereg §5.3：E0/E1 均 JC 强覆盖域）。
   Shin 式=run_route_a.shin_probs（edge-audit-20261109 同式）零改动复用。
8. **主读数**（prereg §5.1 写死）：逐场 log-loss 差（步 k vs k−1，配对），
   单侧配对 t 主判（改善方向）+DM(滞后1) 共报+RPS 差同口径共报（只报
   不判）；BH 族 m₁={①,②,③}×{E0英超,E1英冠}=6（门槛剔除随 §4.3 机械
   收缩）；n<2 或 SE 不可算者 p=1.0 入族（E-32 修订 C；E-40 教训——退化
   /残差读数按 p=1.0 入族）；每读附 n/均值差/SE/MDE₈₀=2.802·SE。
9. **次读数**（prereg §5.2 写死）：k*=argmax p̂_k·o_SP,k，p̂·o>1.00 下注
   （1.02/1.05 共报），单位注额净收益率 Σ(o·1{胜}−1)/n_sel，op−1 口径
   不重复扣水；n_sel≥100 才报 CI；o_SP=JC had SP 末笔三向（与 q 同价面）。
10. **确认窗 holdout 纪律**（prereg §4.2/§10.2 写死）：两段式——--stage
    validation 产出验证窗读数+gate 判定先行落盘（读前落账）；--stage
    confirmation 读 validation 产物 gate=PASS 才消费（一次性：存活读数=
    主+次+锚臂），FAIL 则拒绝并记「确认窗未消费」。

数据面（全只读，快照纪律：cp 临时目录 mode=ro）：corpus duckdb 快照 +
主库 sqlite 快照（tm_coach_tenures/srct 面）+ bronze JC SP 史 ndjson 只读。
仪器复用（零改动 import）：build_coach_face.py（票 03 教练面装配+PIT 四层
断言）、fit_route_a.py（E-40 拟合器）、run_route_a.py（E-40 读数统计/τ CV/
rolling 预测纯函数）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_PLAN = HERE.parents[1]  # edge-frontier-20261113
_E40_ROOT = _PLAN.parents[0] / "edge-research-20261112" / "research"  # 兄弟板：_PLAN.parent=docs/plans
sys.path.insert(0, str(_E40_ROOT / "10-feature-surface"))  # fit_route_a/build_face
sys.path.insert(0, str(_E40_ROOT / "13-route-a-run"))  # run_route_a（纯函数复用）
sys.path.insert(0, str(_PLAN / "research" / "03-coach-face"))  # build_coach_face
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

import build_coach_face as bcf  # noqa: E402
import fit_route_a as fra  # noqa: E402
import run_route_a as rra  # noqa: E402
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
EMBARGO_DAYS = 14  # prereg §4.1 写死
ALPHA = 0.05  # prereg §5.1 单侧 0.05
MDE80_K = 2.802  # prereg §5.1/§7
M1_FAMILY = 6  # m₁={①,②,③}×{E0,E1} 写死（prereg §5.1；门槛剔除随 §4.3 机械收缩）
ENTRY_THRESHOLD = 200  # prereg §4.3 逐窗联合供给门槛
REFIT_DAYS = fra.REFIT_STEP_DAYS
SLICES = bcf.SLICES  # E0英超（主切片）/E1英冠（次切片）
STEP_FEATURES: dict[str, tuple[str, ...]] = {
    "①": bcf.FEATURES_1,
    "②": (*bcf.FEATURES_1, *bcf.FEATURES_2),
    "③": (*bcf.FEATURES_1, *bcf.FEATURES_2, *bcf.FEATURES_3),
}
STEP_ORDER = ("①", "②", "③")
PREV_STEP = {"①": "⓪", "②": "①", "③": "②"}  # ⓪=市场基线 p̂=q
ARMS = ("main", "shin")  # prereg §5.3（psc 臂不设）
ALL_FEATURES = STEP_FEATURES["③"]
REPORTS = _PLAN / "reports"
RESULTS_VAL = REPORTS / "05-coach-run-validation.json"
RESULTS_CONF = REPORTS / "05-coach-run-confirmation.json"
RAW_OUT = REPORTS / "05-raw-output-run.txt"
DAY_MS = 86_400_000
SEARCH_SEASONS = ("2016-17", "2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
VAL_SEASONS = ("2022-23", "2023-24")
CONF_SEASONS = ("2024-25", "2025-26")


# --------------------------------------------------------------- 数据面


@dataclass(frozen=True)
class CoachRunRow:
    """拟合/读数面一行（run_route_a.RunRow 教练轴版：q 两臂、z 五特征、covered）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    window: str  # 搜索/验证/确认
    odds: tuple[float, float, float]  # JC had SP 末笔三向（次读数价格，与 q 同价面）
    q: tuple[float, float, float]  # 主口径：简单归一
    q_shin: tuple[float, float, float]  # Shin 去水臂（prereg §5.3 只报不判）
    outcome: int  # 0=主胜 1=平 2=客胜
    z: dict[str, float | None]  # 五特征（None=零回退，prereg §1.3）
    covered: bool  # 教练双侧覆盖（读数样本条件，prereg §10.1）


def window_of(season: str) -> str | None:
    w = bcf.WINDOW_BY_SEASON.get(season)
    return w if w in ("搜索", "验证", "确认") else None


def build_slices(corpus: Path, face_db: str, bronze: str) -> tuple[dict[str, list[CoachRunRow]], dict[str, Any]]:
    """装配逐切片拟合面（build_coach_face 装配链零改动复用；embargo 剔除；全只读）。"""
    fixtures = [f for f in bcf.load_fixtures(corpus) if f.league in bcf.GB_LEAGUES]
    face = sqlite3.connect(f"file:{face_db}?mode=ro", uri=True)
    face.row_factory = sqlite3.Row
    tm_by_club, tm_by_coach = bcf.load_tm_segments(face)
    srct_by_team, srct_by_coach = bcf.load_srct_segments(face)
    team_of, club_of_team, identity_audit = bcf.build_identity(face, fixtures)
    face.close()
    streams = bcf.team_streams(fixtures, team_of)
    anchors = bcf.load_jc_bronze(Path(bronze))
    anchors_by_sid, pair_rounds = bcf.pair_jc_anchors(fixtures, anchors)
    # JC 锚 PIT 前置滤（bcf.build 同款：末笔 ≥ kickoff 的锚弃用+计数）
    anchor_pit_dropped = 0
    for fx in fixtures:
        a = anchors_by_sid.get(fx.sid)
        if a is not None and a.published_ms >= fx.kickoff_ms:
            anchors_by_sid.pop(fx.sid)
            anchor_pit_dropped += 1

    def kickoffs(seasons: tuple[str, ...]) -> list[int]:
        return [f.kickoff_ms for f in fixtures if f.season in seasons]

    boundaries = [
        (max(kickoffs(SEARCH_SEASONS)) + min(kickoffs(VAL_SEASONS))) / 2,
        (max(kickoffs(VAL_SEASONS)) + min(kickoffs(CONF_SEASONS))) / 2,
    ]
    embargo_ms = EMBARGO_DAYS * DAY_MS

    # 教练面装配（coach_row 内含 PIT 前置滤计数+fail-loud 断言）
    coach_rows: dict[str, bcf.CoachRow] = {}
    coach_pit_dropped = 0
    for fx in sorted(fixtures, key=lambda f: (f.kickoff_ms, f.sid)):
        row, dropped = bcf.coach_row(
            fx, team_of, tm_by_club, tm_by_coach, club_of_team,
            srct_by_team, srct_by_coach, streams, set(anchors_by_sid),
        )
        coach_rows[fx.sid] = row
        coach_pit_dropped += dropped

    out: dict[str, list[CoachRunRow]] = {}
    audit: dict[str, Any] = {
        "universe_rows": len(fixtures),
        "identity": identity_audit,
        "jc_pairing": dict(pair_rounds),
        "anchor_pit_dropped": anchor_pit_dropped,
        "coach_pit_dropped": coach_pit_dropped,
        "embargo_boundaries_ms": boundaries,
        "slices": {},
    }
    for name, leagues in SLICES.items():
        slice_rows: list[CoachRunRow] = []
        per_win: dict[str, dict[str, int]] = {}
        dropped_embargo = 0
        for fx in [f for f in fixtures if f.league in leagues]:
            win = window_of(fx.season)
            if win is None:
                continue  # 热身 2015/16 / 未入窗 2026/27
            if any(abs(fx.kickoff_ms - b) < embargo_ms for b in boundaries):
                dropped_embargo += 1
                continue
            anchor = anchors_by_sid.get(fx.sid)
            if anchor is None:
                continue  # 基线 q 缺席（覆盖账已计，不冒充）
            crow = coach_rows[fx.sid]
            covered = all(crow.z[k] is not None for k in ALL_FEATURES)
            bucket = per_win.setdefault(win, {"fit": 0, "reading": 0})
            bucket["fit"] += 1
            if covered:
                bucket["reading"] += 1
            slice_rows.append(
                CoachRunRow(
                    sid=fx.sid,
                    league=fx.league,
                    season=fx.season,
                    kickoff_ms=fx.kickoff_ms,
                    window=win,
                    odds=anchor.odds,
                    q=devig_simple(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    q_shin=rra.shin_probs(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    outcome=(
                        0 if fx.home_goals > fx.away_goals
                        else 1 if fx.home_goals == fx.away_goals else 2
                    ),
                    z=dict(crow.z),
                    covered=covered,
                )
            )
        slice_rows.sort(key=lambda r: (r.kickoff_ms, r.sid))
        out[name] = slice_rows
        # 切片进入门槛机械复核（prereg §4.3：embargo 后读数样本逐窗 ≥200）
        threshold = {
            w: {**per_win.get(w, {"fit": 0, "reading": 0}),
                "met": per_win.get(w, {"reading": 0})["reading"] >= ENTRY_THRESHOLD}
            for w in ("搜索", "验证", "确认")
        }
        audit["slices"][name] = {
            "n_fit": len(slice_rows),
            "per_window": per_win,
            "embargo_dropped": dropped_embargo,
            "entry_threshold_200_post_embargo": threshold,
        }
        print(
            f"[face] {name}: 拟合面 n={len(slice_rows)} "
            f"{ {w: per_win.get(w, {}) for w in ('搜索', '验证', '确认')} } "
            f"embargo 弃用 {dropped_embargo} 门槛复核 "
            + json.dumps(threshold, ensure_ascii=False)
        )
    return out, audit


# --------------------------------------------------------------- stage 1


def stage_validation(slices: dict[str, list[CoachRunRow]], audit: dict[str, Any], say: Any) -> dict[str, Any]:
    """开发窗 τ 选择+冻结 + 验证窗读数一次落账 + gate 判定（确认窗不触碰）。"""
    results: dict[str, Any] = {
        "stage": "validation",
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "face_audit": audit,
        "slices": {},
        "threshold_drops": {},
    }
    dropped_cells: list[str] = []
    for name, rows in slices.items():
        dev = [r for r in rows if r.window == "搜索"]
        val = [r for r in rows if r.window == "验证" and r.covered]  # 读数样本（§10.1）
        conf_n = sum(1 for r in rows if r.window == "确认")
        say(
            f"--- 切片 {name}：拟合面 n={len(rows)}（搜索 {len(dev)} / 验证读数样本 {len(val)}"
            f" / 确认 {conf_n}）"
        )
        tau_tbl: dict[str, dict[float, float]] = {}
        taus: dict[str, float] = {}
        std_stats: dict[str, dict[str, float]] = {}
        for step in STEP_ORDER:
            feats = STEP_FEATURES[step]
            std = fra.Standardizer.fit(dev, feats)
            std_stats[step] = {"mean": dict(std.mean), "sd": dict(std.sd)}
            means, best = rra.tau_cv(dev, std, feats)
            tau_tbl[step] = means
            taus[step] = best
            say(
                f"  τ CV[{step}] 逐场合并 mean log-loss："
                f"{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}"
            )
        # §4.3 门槛机械复核：验证窗读数样本 <200 → 该切片验证窗读数剔除留痕
        val_met = audit["slices"][name]["entry_threshold_200_post_embargo"]["验证"]["met"]
        if not val_met:
            cells = [f"{s}|{name}" for s in STEP_ORDER]
            dropped_cells.extend(cells)
            results["threshold_drops"][f"{name}|验证"] = {
                "reading_n": audit["slices"][name]["entry_threshold_200_post_embargo"]["验证"]["reading"],
                "rule": "prereg §4.3：embargo 后逐窗联合供给 <200——读数按覆盖不足剔除留痕（不硬判、不消耗 BH 自由度）",
                "dropped_cells": cells,
            }
            say(
                f"  [门槛剔除] {name} 验证窗读数样本 "
                f"{audit['slices'][name]['entry_threshold_200_post_embargo']['验证']['reading']}<200"
                "——三读剔除留痕（非阴性）；τ/std 冻结随账（确认窗消费以验证窗存活为前提，本切片无验证读数=无存活）"
            )
            results["slices"][name] = {
                "n_fit": len(rows),
                "n_by_window": {"搜索": len(dev), "验证": len(val), "确认": conf_n},
                "tau": taus,
                "tau_cv": tau_tbl,
                "std_frozen": std_stats,
                "readings": {},
                "secondary": {},
                "diagnostics": {},
                "dropped": f"验证窗读数门槛剔除（{audit['slices'][name]['entry_threshold_200_post_embargo']['验证']['reading']}<200）",
            }
            continue
        say(f"  τ 冻结（验证窗读数前）：{taus}")
        val_probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
        for step in STEP_ORDER:
            val_probs[step] = {
                arm: rra.rolling_predictions(rows, val, fra.Standardizer(
                    mean=std_stats[step]["mean"], sd=std_stats[step]["sd"]
                ), STEP_FEATURES[step], taus[step], arm) for arm in ARMS
            }
        val_probs["⓪"] = {arm: rra.predict_probs(val, None, (), None, arm) for arm in ARMS}
        readings: dict[str, Any] = {}
        for step in STEP_ORDER:
            prev = PREV_STEP[step]
            for arm in ARMS:
                entry: dict[str, Any] = {
                    "primary": rra.paired_reading(
                        rra.logloss_vec(val, val_probs[prev][arm]),
                        rra.logloss_vec(val, val_probs[step][arm]),
                    )
                }
                if arm == "main":
                    entry["rps"] = rra.rps_reading(
                        rra.rps_vec(val, val_probs[prev][arm]),
                        rra.rps_vec(val, val_probs[step][arm]),
                    )
                readings[f"{step}|{name}|{arm}"] = entry
        secondary: dict[str, Any] = {}
        for step in ("⓪", *STEP_ORDER):
            for thr in (1.00, 1.02, 1.05):
                secondary[f"{step}|{name}|net>{thr:.2f}"] = rra.secondary_reading(
                    val, val_probs[step]["main"], thr
                )
        # 逐季诊断（停止条件 §6.1(a) 用，非读数族；主锚主口径）
        diag: dict[str, Any] = {}
        for step in STEP_ORDER:
            prev = PREV_STEP[step]
            d = (
                rra.logloss_vec(val, val_probs[prev]["main"])
                - rra.logloss_vec(val, val_probs[step]["main"])
            )
            by_season = {}
            for season in VAL_SEASONS:
                idx = [i for i, r in enumerate(val) if r.season == season]
                if idx:
                    sub = d[idx]
                    sd_sub = float(sub.std(ddof=1)) if len(idx) > 1 else float("nan")
                    by_season[season] = {
                        "n": len(idx),
                        "mean": float(sub.mean()),
                        "se": sd_sub / (len(idx) ** 0.5) if len(idx) > 1 else None,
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
        for arm in ARMS:
            for step in STEP_ORDER:
                p = readings[f"{step}|{name}|{arm}"]["primary"]
                say(f"  主读数[{arm}] {step}|{name}: {rra.fmt_primary(p)}")
            say(
                f"  RPS[main] {name}: "
                + " | ".join(
                    f"{s}: n={readings[f'{s}|{name}|main']['rps']['n']}"
                    f" Δ={readings[f'{s}|{name}|main']['rps'].get('mean', float('nan')):+.6f}"
                    for s in STEP_ORDER
                )
            )
        for step in ("⓪", *STEP_ORDER):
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
    # BH（验证窗族）：m₁=6 写死，门槛剔除细胞移出族（分母机械收缩，§5.1 括号条款）
    pvals = {
        f"{step}|{name}": results["slices"][name]["readings"][f"{step}|{name}|main"]["primary"]["p_t"]
        for name in slices
        for step in STEP_ORDER
        if f"{step}|{name}|main" in results["slices"][name]["readings"]
    }
    family_m = M1_FAMILY - len(dropped_cells)
    adj = rra.bh_adjust(pvals, m=family_m)
    survivors = sorted(k for k, v in adj.items() if v < ALPHA)
    results["bh"] = {
        "family": (
            f"m₁={STEP_ORDER}×{list(SLICES)}={M1_FAMILY} 写死（prereg §5.1）；"
            f"门槛剔除 {len(dropped_cells)} 细胞移出族（不消耗 BH 自由度，§4.3）→ 有效分母 m={family_m}"
        ),
        "pvals": pvals,
        "adj": adj,
        "effective_m": family_m,
        "alpha_one_sided": ALPHA,
    }
    results["gate"] = {
        "pass": bool(survivors),
        "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存在存活（prereg §9：存活→确认窗一次消费）",
    }
    say(f"== BH（验证窗族，有效 m={family_m}，α=0.05 单侧）==")
    for k, v in sorted(pvals.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={v:.4g} → adj={adj[k]:.4g}{'  ← 存活' if adj[k] < ALPHA else ''}")
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（存活：{survivors or '无'}）==")
    if not survivors:
        say("== 确认窗不消费（holdout 纪律：门条件未满足，确认窗保持密封）==")
    return results


# --------------------------------------------------------------- stage 2


def stage_confirmation(
    slices: dict[str, list[CoachRunRow]], validation: dict[str, Any], say: Any
) -> dict[str, Any]:
    gate = validation["gate"]
    if not gate["pass"]:
        say("== --stage confirmation：GATE=FAIL——确认窗未消费（本行即落账）==")
        return {"stage": "confirmation", "consumed": False, "reason": "gate FAIL"}
    say(
        "== --stage confirmation：GATE=PASS（依据=05-coach-run-validation.json 先行落账）"
        "== 确认窗一次性消费开始（主读数+次读数+Shin 锚臂）=="
    )
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    survivors = set(gate["survivors"])
    for name, rows in slices.items():
        cell_steps = sorted(s.split("|")[0] for s in survivors if s.split("|")[1] == name)
        if not cell_steps:
            continue
        val_model = validation["slices"][name]
        train = [r for r in rows if r.window in ("搜索", "验证")]
        conf = [r for r in rows if r.window == "确认" and r.covered]  # 读数样本（§10.1）
        conf_n_fit = sum(1 for r in rows if r.window == "确认")
        # §4.3 门槛机械复核（确认窗读数样本）
        conf_reading_n = len(conf)
        if conf_reading_n < ENTRY_THRESHOLD:
            results["cells"][name] = {
                "dropped": f"确认窗读数样本 {conf_reading_n}<200（prereg §4.3 门槛剔除留痕，非阴性）"
            }
            say(f"--- 切片 {name}：确认窗读数样本 {conf_reading_n}<200——剔除留痕，不消费")
            continue
        say(
            f"--- 切片 {name}（确认窗拟合面 n={conf_n_fit}，读数样本 n={conf_reading_n}，"
            f"训练窗=搜索+验证 n={len(train)}，τ 沿用 {val_model['tau']}）"
        )
        needed_prevs = {PREV_STEP[s] for s in cell_steps} - {"⓪"}
        probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {
            "⓪": {arm: rra.predict_probs(conf, None, (), None, arm) for arm in ARMS}
        }
        for step in cell_steps + tuple(needed_prevs):
            feats = STEP_FEATURES[step]
            std = fra.Standardizer(
                mean=val_model["std_frozen"][step]["mean"],
                sd=val_model["std_frozen"][step]["sd"],
            )  # 冻结统计量原样复用（§1.3）
            theta = rra.fit_theta(train, std, feats, val_model["tau"][step], "main")
            probs[step] = {arm: rra.predict_probs(conf, std, feats, theta, arm) for arm in ARMS}
        cells: dict[str, Any] = {}
        for step in cell_steps:
            prev = PREV_STEP[step]
            for arm in ARMS:
                cells[f"{step}|{name}|{arm}"] = rra.paired_reading(
                    rra.logloss_vec(conf, probs[prev][arm]),
                    rra.logloss_vec(conf, probs[step][arm]),
                )
                say(f"  确认主读数[{arm}] {step}|{name}: {rra.fmt_primary(cells[f'{step}|{name}|{arm}'])}")
            for label in (step, prev):
                for thr in (1.00, 1.02, 1.05):
                    cells[f"{label}|{name}|net>{thr:.2f}"] = rra.secondary_reading(
                        conf, probs[label]["main"], thr
                    )
                nets = [
                    f">{thr:.2f}: n_sel={cells[f'{label}|{name}|net>{thr:.2f}']['n_sel']}"
                    f" mean={cells[f'{label}|{name}|net>{thr:.2f}'].get('mean', float('nan')):+.4f}"
                    for thr in (1.00, 1.02, 1.05)
                ]
                say(f"  确认次读数[main] {label}|{name}: " + " | ".join(nets))
        results["cells"][name] = cells
    pvals = {}
    for name, cells in results["cells"].items():
        if isinstance(cells, dict) and "dropped" not in cells:
            for step in STEP_ORDER:
                key = f"{step}|{name}"
                if f"{key}|main" in cells:
                    pvals[key] = cells[f"{key}|main"]["p_t"]
    adj_m2 = rra.bh_adjust(pvals, m=M1_FAMILY)  # m₂ 分母=m₁ 全集=6（§5.1 保守条款）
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
    parser.add_argument("--face", default="/tmp/coach-run/goalx-ro.db", help="主库快照 sqlite（只读）")
    parser.add_argument("--corpus", default="/tmp/coach-run/corpus.duckdb", help="语料快照 duckdb（只读）")
    parser.add_argument("--bronze", default=str(bcf.BRONZE_JC_DEFAULT))
    args = parser.parse_args()
    corpus = Path(args.corpus)
    lines: list[str] = []
    say = lines.append
    say(
        f"=== 票 05 教练轴跑数 · stage={args.stage} · "
        f"{datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ==="
    )
    say(f"数据面：corpus={corpus} face={args.face} bronze={args.bronze}")
    say("embargo=窗界两侧 14 日（中点式，英超+英冠域边界，头注 §2）；读数样本=锚∧双侧覆盖∧embargo 幸存（头注 §3）")
    say("refit 网格=DEV_START 锚 28 日连续推进（头注 §6）；Shin 臂只报不判（头注 §7）")
    slices, audit = build_slices(corpus, args.face, args.bronze)
    REPORTS.mkdir(exist_ok=True)
    if args.stage == "selftest":
        name = "E0英超"
        dev = [r for r in slices[name] if r.window == "搜索"]
        say(f"selftest：{name} 拟合面 n={len(slices[name])}（搜索 {len(dev)}）——只跑开发窗 τ CV，不产读数")
        for step in STEP_ORDER:
            std = fra.Standardizer.fit(dev, STEP_FEATURES[step])
            means, best = rra.tau_cv(dev, std, STEP_FEATURES[step])
            say(f"  τ CV[{step}]：{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}")
        say("selftest ok：教练面装配+E-40 拟合器 τ CV 机械运转；验证/确认窗未触碰（读数未产出）")
        (REPORTS / "05-selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return
    if args.stage == "validation":
        results = stage_validation(slices, audit, say)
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
