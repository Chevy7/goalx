#!/usr/bin/env python3
"""票 11 · 资格/轮换/状态转换运行期判读——prereg 08 冻结版逐字执行（Seam 3 研究脚本）。

规格=冻结预注册 docs/plans/edge-iterate-20261116/prereg/08-rotation-state-draft.md
（2026-11-17 人裁批准，唯一规格来源；仪器骨架=E-40 逐字——条件在 q 后的
log-loss 增量、BH 族、两段式 holdout、τ 网格 CV、embargo、σ_d 补齐、判读词
分立）。本脚本零新增规格自由度；实现层约定（预注册未显式钉死处）逐一备案
于本头（=run_coach.py E-44 头注同款约定的本线移植）：

1. **消融序**：⓪ 市场基线（p̂=q，零参数，不产增量读数）→ ① +rotation_
   weighted_diff（轮换幅度，出场序列加权）→ ② +六状态特征（dist_{title,
   europe,safety,relegation}/lines_crossed/prog_x_nearest；逐层只加不改，
   ①1+②6=7 特征，差形式主−客）。**③资格=规格注册不判读**（prereg §2③：
   库内无数据〔E-57 已裁〕，不进读数族不消耗 BH 自由度）；消融止于 ②。
2. **窗口**（prereg §2 写死=E-40 三窗）：搜索 2016/17–2021/22 / 验证
   2022/23–2023/24 / 确认 2024/25–2025/26，按语料 season 键归属；2015/16=
   热身不入面、2026/27 不入窗。**embargo**：窗界两侧各 14 日中点式；边界
   取英超+英冠域 fixtures（票面联赛域）；embargo 场次弃用（训练+读数全不入）。
3. **拟合面 vs 读数样本**：拟合面=切片内锚（桥∧PIT∧守卫——守卫内嵌于锚，
   build_rotation_face 头注 §4）∧非 embargo 场次——z 缺失→标准化后 0=贡献
   置零退回上一步（训练面含零回退行）；**读数样本=锚∧该步新增特征双侧
   覆盖∧embargo 幸存**（步级增量读数语义：步 k 的行集=步 k 新增特征非缺）。
4. **切片进入门槛机械复核**（prereg §2）：切分后逐窗（搜索/验证/确认）
   联合供给=该步读数样本计数 ≥200；<200 的（步×切片×窗）读数按覆盖不足
   剔除留痕（不硬判、不消耗 BH 自由度——族分母随剔除机械收缩）；确认窗
   族 m₂ 分母仍取 m₁ 全集=6（防选择性读数，保守）。**开发窗供给为零的步
   （τ CV 不可选）同规剔除留痕**——先拟合后读数次序不可倒（E-44 ③'/H13
   先例语义）。搜索窗无读数（τ CV=开发，非读数面），其复核数仅入账。
5. **τ 选择**（prereg §2=E-40 §1.3）：每步独立 τ∈{0.05,0.10,0.20}，开发窗
   28 日 expanding 月滚前瞻 CV 逐场合并 mean log-loss 最小者（并列取更小
   τ）；z 标准化=开发窗均值/sd 冻结（统计量随 validation 产物落盘，确认窗
   原样复用）；验证窗读数前冻结、确认窗沿用。
6. **refit 节奏**：28 日网格自 DEV_START(2016-08-01) 连续推进；段内场次用
   当前参数出预测，训练面=kickoff 严格早于网格点的一切拟合面行（expanding
   跨窗）；确认窗读数模型=τ 冻结后以「搜索+验证」为训练窗的单次 refit，
   确认窗内只出预测不更新参数。
7. **锚敏感性臂**：ARMS=(main, shin)——q 换 Shin 去水（JC SP 同价）重出
   主读数只报不判；特征不变，τ 沿用主口径各步冻结值（τ 按消融步选、不按
   臂选），训练面同步换臂 q。Shin 式=run_route_a.shin_probs 零改动复用；
   外锚 psc 臂不设（本线 JC 强覆盖域）。
8. **主读数**：逐场 log-loss 差（步 k vs k−1，配对），单侧配对 t 主判
   （改善方向）+DM(滞后1) 共报+RPS 差同口径共报（只报不判）；BH 族
   m₁={①,②}×{英伦合并,E0,E1}=6 写死（门槛剔除随 §4 机械收缩）；n<2 或
   SE 不可算者 p=1.0 入族（E-32 修订 C）；每读附 n/均值差/SE/MDE₈₀=2.802·SE。
9. **次读数**：k*=argmax p̂_k·o_SP,k，p̂·o>1.00 下注（1.02/1.05 共报），
   单位注额净收益率 Σ(o·1{胜}−1)/n_sel，op−1 口径不重复扣水；n_sel≥100
   才报 CI；o_SP=JC had SP 末笔三向（与 q 同价面）。
10. **确认窗 holdout 纪律**：两段式——--stage validation 产出验证窗读数+
    gate 判定先行落盘（读前落账）；--stage confirmation 读 validation 产物
    gate=PASS 才消费（一次性：存活读数=主+次+锚臂），FAIL 则拒绝并记
    「确认窗未消费」。
11. **σ_d 补齐（票面验收件）**：验证窗读数面为空时以确认窗读数样本（四重
    交∩embargo 后）+σ_d≈0.02（E-40 实测同族量级锚，E-44 §7 同款）给
    MDE₈₀=2.802·σ_d/√n 功效注记；**只报 log-loss 域数字，不作跨尺度参照
    句式**（总账 E-05 勘误纪律——弃用参照句式）。

数据面（全只读）：corpus duckdb read_only 直连（duckdb ro 不占写锁，与
build_coach_face CORPUS_DEFAULT 同法——无需 cp 快照）+研究库/主库 sqlite
快照 cp（--research/--main，缺省 /tmp/rotation-face/*-ro.db，mode=ro）+
bronze 源T XI/JC SP 史 ndjson 只读。仪器复用（零改动 import）：
build_rotation_face.py（票 11 面装配+覆盖账+锚共享件 guarded_anchors）、
fit_route_a.py（E-40 拟合器）、run_route_a.py（E-40 读数统计/τ CV/rolling
预测纯函数）、build_face.py（JC 锚装载）。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_PLAN = HERE.parents[1]  # edge-iterate-20261116
_E40_ROOT = _PLAN.parents[0] / "edge-research-20261112" / "research"
sys.path.insert(0, str(_E40_ROOT / "10-feature-surface"))  # fit_route_a/build_face
sys.path.insert(0, str(_E40_ROOT / "13-route-a-run"))  # run_route_a（纯函数复用）
sys.path.insert(0, str(_PLAN / "research" / "11-rotation-face"))  # build_rotation_face
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

import build_rotation_face as brf  # noqa: E402
import fit_route_a as fra  # noqa: E402
import run_route_a as rra  # noqa: E402
from goalx_backend.modelling.edge_features import devig_simple  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
EMBARGO_DAYS = 14  # prereg §2 写死（E-40 逐字）
ALPHA = 0.05  # 单侧 0.05
MDE80_K = 2.802
M1_FAMILY = 6  # m₁={①,②}×{英伦合并,E0,E1} 写死（门槛剔除随机械收缩）
ENTRY_THRESHOLD = 200  # prereg §2 逐窗联合供给门槛
REFIT_DAYS = fra.REFIT_STEP_DAYS
SLICES = brf.SLICES  # 英伦合并（主）/E0英超/E1英冠
STEP_FEATURES: dict[str, tuple[str, ...]] = {
    "①": brf.FEATURES_1,
    "②": (*brf.FEATURES_1, *brf.FEATURES_2),
}
STEP_NEW: dict[str, tuple[str, ...]] = {"①": brf.FEATURES_1, "②": brf.FEATURES_2}
STEP_ORDER = ("①", "②")
PREV_STEP = {"①": "⓪", "②": "①"}  # ⓪=市场基线 p̂=q
ARMS = ("main", "shin")  # prereg §5.3 同款（psc 臂不设）
SIGMA_D_ANCHOR = 0.02  # E-40 实测同族量级锚（E-44 §7 同款；功效注记用）
REPORTS = _PLAN / "reports"
RESULTS_VAL = REPORTS / "11-rotation-run-validation.json"
RESULTS_CONF = REPORTS / "11-rotation-run-confirmation.json"
RAW_OUT = REPORTS / "11-raw-output-run.txt"
DAY_MS = 86_400_000
SEARCH_SEASONS = tuple(f"{y}-{str(y + 1)[2:]}" for y in range(2016, 2022))
VAL_SEASONS = ("2022-23", "2023-24")
CONF_SEASONS = ("2024-25", "2025-26")


# --------------------------------------------------------------- 数据面


@dataclass(frozen=True)
class RotationRunRow:
    """拟合/读数面一行（run_route_a.RunRow 协议：q 两臂、z 七特征）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    window: str  # 搜索/验证/确认
    odds: tuple[float, float, float]  # JC had SP 末笔三向（次读数价格，与 q 同价面）
    q: tuple[float, float, float]  # 主口径：简单归一
    q_shin: tuple[float, float, float]  # Shin 去水臂（只报不判）
    outcome: int  # 0=主胜 1=平 2=客胜
    z: dict[str, float | None]  # 七特征（None=零回退）
    covered: dict[str, bool]  # 步级双侧覆盖（读数样本条件，头注 §3）


def window_of(season: str) -> str | None:
    label = brf.WINDOW_BY_SEASON.get(season)  # E-40 同键（build_face 转出）
    return label if label in ("搜索", "验证", "确认") else None


def build_slices(
    corpus: Path, research: str, main: str, bronze_jc: str, bronze_srct: str
) -> tuple[dict[str, list[RotationRunRow]], dict[str, Any]]:
    """装配逐切片拟合面（build_rotation_face 装配链复用；embargo 剔除；全只读）。"""
    all_fixtures = brf.load_all_fixtures(corpus)
    gb = [f for f in all_fixtures if f["league"] in brf.GB_LEAGUES]
    xi = brf.load_xi_face(Path(bronze_srct))
    team_idx = brf.build_team_index(all_fixtures, xi)
    bridge = brf.load_bridge(research)
    standings_by_key = brf.load_standings(main)
    tables = {key: brf.StandingsTable(rows) for key, rows in standings_by_key.items()}

    anchors = brf.load_jc_bronze(Path(bronze_jc))
    anchors_by_jc = {a.match_id: a for a in anchors}
    # 锚共享件（build_rotation_face.guarded_anchors——与覆盖账同一逻辑单源）
    anchored, _guard_min_list, drops = brf.guarded_anchors(gb, bridge, anchors_by_jc)

    # 窗边界（英超+英冠域 fixtures；embargo 中点式）
    def kickoffs(seasons: tuple[str, ...]) -> list[int]:
        return [f["kickoff_ms"] for f in gb if f["season"] in seasons]

    boundaries = [
        (max(kickoffs(SEARCH_SEASONS)) + min(kickoffs(VAL_SEASONS))) / 2,
        (max(kickoffs(VAL_SEASONS)) + min(kickoffs(CONF_SEASONS))) / 2,
    ]
    embargo_ms = EMBARGO_DAYS * DAY_MS

    out: dict[str, list[RotationRunRow]] = {}
    audit: dict[str, Any] = {
        "universe_rows": len(gb),
        "anchor": {
            "bridge_tier124_linked_sids": len(bridge),
            **drops,
            "guard_passed": len(anchored),
        },
        "embargo_boundaries_ms": boundaries,
        "slices": {},
    }
    for name, leagues in SLICES.items():
        slice_rows: list[RotationRunRow] = []
        per_win: dict[str, dict[str, Any]] = {}
        dropped_embargo = 0
        for f in sorted((x for x in gb if x["league"] in leagues), key=lambda x: x["kickoff_ms"]):
            win = window_of(f["season"])
            if win is None:
                continue  # 热身 2015/16 / 未入窗 2026/27
            if any(abs(f["kickoff_ms"] - b) < embargo_ms for b in boundaries):
                dropped_embargo += 1
                continue
            anchor = anchored.get(f["sid"])
            if anchor is None:
                continue  # 基线 q 缺席（覆盖账已计，不冒充）
            row = brf.rotation_row(
                f, xi, team_idx, tables.get((f["league"], f["season"])), set()
            )
            if row is None:
                continue  # XI 缺场（搜索/验证窗死区主因，覆盖账已计）
            covered = {
                step: all(row.z[k] is not None for k in STEP_NEW[step]) for step in STEP_ORDER
            }
            bucket = per_win.setdefault(win, {"fit": 0, **{f"read_{s}": 0 for s in STEP_ORDER}})
            bucket["fit"] += 1
            for step in STEP_ORDER:
                bucket[f"read_{step}"] += int(covered[step])
            slice_rows.append(
                RotationRunRow(
                    sid=row.sid,
                    league=row.league,
                    season=row.season,
                    kickoff_ms=row.kickoff_ms,
                    window=win,
                    odds=anchor.odds,
                    q=devig_simple(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    q_shin=rra.shin_probs(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    outcome=f["outcome"],
                    z=dict(row.z),
                    covered=covered,
                )
            )
        slice_rows.sort(key=lambda r: (r.kickoff_ms, r.sid))
        out[name] = slice_rows
        threshold = {
            w: {
                **per_win.get(w, {"fit": 0, **{f"read_{s}": 0 for s in STEP_ORDER}}),
                "met": {
                    s: per_win.get(w, {f"read_{s}": 0})[f"read_{s}"] >= ENTRY_THRESHOLD
                    for s in STEP_ORDER
                },
            }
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


def stage_validation(slices: dict[str, list[RotationRunRow]], audit: dict[str, Any], say: Any) -> dict[str, Any]:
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
        say(
            f"--- 切片 {name}：拟合面 n={len(rows)}"
            + "（搜索 "
            + str(len(dev))
            + " / 验证读数样本 "
            + str(sum(1 for r in rows if r.window == "验证"))
            + " / 确认 "
            + str(sum(1 for r in rows if r.window == "确认"))
            + "）"
        )
        tau_tbl: dict[str, dict[float, float]] = {}
        taus: dict[str, float | None] = {}
        std_stats: dict[str, dict[str, float]] = {}
        dev_supply_zero: list[str] = []
        for step in STEP_ORDER:
            new_feats = STEP_NEW[step]
            dev_covered = sum(1 for r in dev if all(r.z[k] is not None for k in new_feats))
            if dev_covered == 0:
                # 开发窗供给为零——τ CV 不可选，步读数按供给剔除留痕（头注 §4）
                dev_supply_zero.append(step)
                taus[step] = None
                std_stats[step] = {}
                tau_tbl[step] = {}
                say(
                    f"  [开发窗供给剔除] {step}|{name}：搜索窗该步特征可派生 0 场——"
                    "τ 不可选（先拟合后读数次序不可倒，E-44 ③'/H13 先例），"
                    "本步全部读数按供给剔除留痕（非阴性）"
                )
                continue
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
        # §4 门槛机械复核：开发窗供给 0（τ 不可选）或验证窗读数样本 <200
        # → 剔除留痕（非阴性；头注 §4 无条件规则——τ=None 的步必剔防 KeyError 路）
        val_by_step = {
            s: [r for r in rows if r.window == "验证" and r.covered[s]] for s in STEP_ORDER
        }
        step_drops = [
            s for s in STEP_ORDER if taus[s] is None or len(val_by_step[s]) < ENTRY_THRESHOLD
        ]
        cells = [f"{s}|{name}" for s in step_drops]
        dropped_cells.extend(cells)
        for s in step_drops:
            results["threshold_drops"][f"{name}|验证|{s}"] = {
                "reading_n": len(val_by_step[s]),
                "dev_supply_zero": s in dev_supply_zero,
                "rule": "prereg §2/头注 §4：embargo 后逐窗联合供给 <200（含开发窗供给 0 的步）"
                "——读数按覆盖不足剔除留痕（不硬判、不消耗 BH 自由度）",
            }
            say(
                f"  [门槛剔除] {name} 验证窗 {s} 读数样本 {len(val_by_step[s])}<200"
                "——读数剔除留痕（非阴性）"
            )
        readings: dict[str, Any] = {}
        secondary: dict[str, Any] = {}
        for s in STEP_ORDER:
            if s in step_drops:
                continue
            if PREV_STEP[s] != "⓪" and taus.get(PREV_STEP[s]) is None:
                # 前步 τ 缺（开发窗供给 0）⇒ 增量 k vs k−1 不可定义——同规剔除留痕
                dropped_cells.append(f"{s}|{name}")
                results["threshold_drops"][f"{name}|验证|{s}"] = {
                    "reading_n": len(val_by_step[s]),
                    "rule": "前步开发窗供给 0（τ 缺）——增量读数不可定义，剔除留痕（非阴性）",
                }
                say(f"  [门槛剔除] {name} 验证窗 {s}：前步 τ 缺——读数剔除留痕（非阴性）")
                continue
            val = val_by_step[s]
            std = fra.Standardizer(mean=std_stats[s]["mean"], sd=std_stats[s]["sd"])
            val_probs: dict[str, dict[str, tuple[float, float, float]]] = {
                arm: rra.rolling_predictions(rows, val, std, STEP_FEATURES[s], taus[s], arm)
                for arm in ARMS
            }
            prev = PREV_STEP[s]
            prev_probs: dict[str, dict[str, tuple[float, float, float]]] = (
                {arm: rra.predict_probs(val, None, (), None, arm) for arm in ARMS}
                if prev == "⓪"
                else {
                    arm: rra.rolling_predictions(
                        rows, val, std, STEP_FEATURES[prev], taus[prev], arm
                    )
                    for arm in ARMS
                }
            )
            for arm in ARMS:
                entry: dict[str, Any] = {
                    "primary": rra.paired_reading(
                        rra.logloss_vec(val, prev_probs[arm]),
                        rra.logloss_vec(val, val_probs[s][arm]),
                    ),
                    "rps": rra.rps_reading(
                        rra.rps_vec(val, prev_probs[arm]),
                        rra.rps_vec(val, val_probs[s][arm]),
                    ),
                }
                readings[f"{s}|{name}|{arm}"] = entry
                if arm == "main":
                    say(f"  主读数[main] {s}|{name}: {rra.fmt_primary(entry['primary'])}")
            # 次读数标签=各模型自己的行集（步 k 行集上 k 与 ⓪ 基线；前步
            # 标签不在此重复——其自己的步迭代已产，防覆盖）
            sec_labels = [(s, val_probs)] + (
                [(prev, prev_probs)] if prev == "⓪" else []
            )
            for label, probs in sec_labels:
                for thr in (1.00, 1.02, 1.05):
                    secondary[f"{label}|{name}|net>{thr:.2f}"] = rra.secondary_reading(
                        val, probs["main"], thr
                    )
        results["slices"][name] = {
            "n_fit": len(rows),
            "n_by_window": {
                "搜索": len(dev),
                "验证": sum(1 for r in rows if r.window == "验证"),
                "确认": sum(1 for r in rows if r.window == "确认"),
            },
            "tau": taus,
            "tau_cv": tau_tbl,
            "std_frozen": std_stats,
            "readings": readings,
            "secondary": secondary,
        }
        # σ_d/MDE 功效注记（头注 §11）：验证窗读数面为空 ⇒ 以确认窗读数样本补
        conf_note = {}
        for s in STEP_ORDER:
            conf_n = sum(
                1 for r in rows if r.window == "确认" and r.covered[s]
            )
            if conf_n > 0:
                se = SIGMA_D_ANCHOR / (conf_n**0.5)
                conf_note[s] = {
                    "confirmation_reading_n": conf_n,
                    "sigma_d_anchor": SIGMA_D_ANCHOR,
                    "mde80_if_confirmed_read": MDE80_K * se,
                    "note": "log-loss 域功效注记（σ_d=E-40 同族实测锚）；确认窗实际未消费（gate 纪律）",
                }
        results["slices"][name]["power_note"] = conf_note
        for s, note in conf_note.items():
            say(
                f"  功效注记 {s}|{name}：确认窗读数样本 n={note['confirmation_reading_n']}"
                f" σ_d={SIGMA_D_ANCHOR} ⇒ MDE₈₀≈{note['mde80_if_confirmed_read']:.6f}（log-loss 域）"
            )
    # BH（验证窗族）：m₁=6 写死，门槛剔除细胞移出族（分母机械收缩）
    pvals = {
        f"{step}|{name}": results["slices"][name]["readings"][f"{step}|{name}|main"]["primary"]["p_t"]
        for name in slices
        for step in STEP_ORDER
        if f"{step}|{name}|main" in results["slices"][name]["readings"]
    }
    family_m = M1_FAMILY - len(dropped_cells)
    adj = rra.bh_adjust(pvals, m=family_m) if pvals else {}
    survivors = sorted(k for k, v in adj.items() if v < ALPHA)
    results["bh"] = {
        "family": (
            f"m₁={STEP_ORDER}×{list(SLICES)}={M1_FAMILY} 写死（prereg §2/头注 §8）；"
            f"门槛/开发窗供给剔除 {len(dropped_cells)} 细胞移出族（不消耗 BH 自由度）"
            f"→ 有效分母 m={family_m}"
        ),
        "pvals": pvals,
        "adj": adj,
        "effective_m": family_m,
        "alpha_one_sided": ALPHA,
    }
    results["gate"] = {
        "pass": bool(survivors),
        "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存在存活（prereg §4 方向 A：存活→确认窗一次消费）",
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
    slices: dict[str, list[RotationRunRow]], validation: dict[str, Any], say: Any
) -> dict[str, Any]:
    gate = validation["gate"]
    if not gate["pass"]:
        say("== --stage confirmation：GATE=FAIL——确认窗未消费（本行即落账）==")
        return {
            "stage": "confirmation",
            "consumed": False,
            "reason": "gate FAIL（验证窗零存活——供给剔除后无读数）",
            "sealed_windows": "确认窗保持密封（未产出任何确认窗读数）",
        }
    say(
        "== --stage confirmation：GATE=PASS（依据=11-rotation-run-validation.json 先行落账）"
        "== 确认窗一次性消费开始（主读数+次读数+Shin 锚臂）=="
    )
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    # face 一致性守卫（TOCTOU）：validation 产物证明的面 ≠ 本刻重建面 → 拒绝消费
    for name, rows in slices.items():
        recorded = validation.get("face_audit", {}).get("slices", {}).get(name, {}).get("n_fit")
        if recorded is not None and recorded != len(rows):
            raise SystemExit(
                f"face 漂移：切片 {name} n_fit validation 记录 {recorded} ≠ 本刻重建 "
                f"{len(rows)}——两段式血缘断裂，拒绝消费（重跑 validation 另开周期）"
            )
    survivors = set(gate["survivors"])
    for name, rows in slices.items():
        cell_steps = sorted(s.split("|")[0] for s in survivors if s.split("|")[1] == name)
        if not cell_steps:
            continue
        val_model = validation["slices"][name]
        train = [r for r in rows if r.window in ("搜索", "验证")]
        conf_by_step = {
            s: [r for r in rows if r.window == "确认" and r.covered[s]] for s in cell_steps
        }
        active = [s for s in cell_steps if len(conf_by_step[s]) >= ENTRY_THRESHOLD]
        for s in cell_steps:
            if s not in active:
                say(
                    f"--- 切片 {name}：{s} 确认窗读数样本 {len(conf_by_step[s])}<200"
                    "——剔除留痕，不消费"
                )
        if not active:
            results["cells"][name] = {"dropped": "确认窗全部步读数样本 <200（门槛剔除留痕）"}
            continue
        say(f"--- 切片 {name}（训练窗=搜索+验证 n={len(train)}，τ 沿用 {val_model['tau']}）")
        needed_prevs = {PREV_STEP[s] for s in active} - {"⓪"}
        conf_union = [r for s in active for r in conf_by_step[s]]
        probs_by_step: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {
            "⓪": {arm: rra.predict_probs(conf_union, None, (), None, arm) for arm in ARMS}
        }
        for step in (*active, *needed_prevs):
            feats = STEP_FEATURES[step]
            std = fra.Standardizer(
                mean=val_model["std_frozen"][step]["mean"],
                sd=val_model["std_frozen"][step]["sd"],
            )  # 冻结统计量原样复用（头注 §5）
            theta = rra.fit_theta(train, std, feats, val_model["tau"][step], "main")
            probs_by_step[step] = {
                arm: rra.predict_probs(conf_union, std, feats, theta, arm) for arm in ARMS
            }
        cells: dict[str, Any] = {}
        for step in active:
            conf = conf_by_step[step]
            prev = PREV_STEP[step]
            prev_probs = probs_by_step.get(prev) or probs_by_step["⓪"]
            for arm in ARMS:
                cells[f"{step}|{name}|{arm}"] = rra.paired_reading(
                    rra.logloss_vec(conf, prev_probs[arm]),
                    rra.logloss_vec(conf, probs_by_step[step][arm]),
                )
                say(
                    f"  确认主读数[{arm}] {step}|{name}: "
                    f"{rra.fmt_primary(cells[f'{step}|{name}|{arm}'])}"
                )
            for label in (step, prev):
                label_probs = probs_by_step.get(label) or probs_by_step["⓪"]
                for thr in (1.00, 1.02, 1.05):
                    cells[f"{label}|{name}|net>{thr:.2f}"] = rra.secondary_reading(
                        conf, label_probs["main"], thr
                    )
        results["cells"][name] = cells
    pvals = {}
    for name, cells in results["cells"].items():
        if isinstance(cells, dict) and "dropped" not in cells:
            for step in STEP_ORDER:
                key = f"{step}|{name}"
                if f"{key}|main" in cells:
                    pvals[key] = cells[f"{key}|main"]["p_t"]
    # 固定分母 BH：p=1.0 垫位到 m₂ 全集（mathematically=固定分母 step-up；
    # rra.bh_adjust 按 len 索引，len<m 会越界——垫位后取真键）
    padded = {**pvals, **{f"_pad_{i}": 1.0 for i in range(M1_FAMILY - len(pvals))}}
    adj_full = rra.bh_adjust(padded, m=M1_FAMILY) if padded else {}
    adj_m2 = {k: v for k, v in adj_full.items() if k in pvals}
    results["bh_m2"] = {
        "denominator": f"m₂ 分母=m₁ 全集={M1_FAMILY}（防确认窗选择性读数，保守；"
        "垫位 p=1.0 实现固定分母）",
        "pvals": pvals,
        "adj_m2": adj_m2,
        "alpha_one_sided": ALPHA,
    }
    return results


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "validation", "confirmation"), required=True)
    parser.add_argument("--corpus", default=str(brf.CORPUS_DEFAULT))
    parser.add_argument("--research", default=str(brf.RESEARCH_DEFAULT))
    parser.add_argument("--main", default=str(brf.MAIN_DEFAULT))
    parser.add_argument("--bronze-jc", default=str(brf.BRONZE_JC_DEFAULT))
    parser.add_argument("--bronze-srct", default=str(brf.BRONZE_SRCT_DEFAULT))
    args = parser.parse_args()
    corpus = Path(args.corpus)
    lines: list[str] = []
    say = lines.append
    say(
        f"=== 票 11 轮换/状态转换跑数 · stage={args.stage} · "
        f"{datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ==="
    )
    say(f"数据面：corpus={corpus} research={args.research} main={args.main}")
    say(
        "锚=桥 tier1/2/4∧PIT∧守卫（≤75min，守卫内嵌于锚）；读数样本=锚∧该步新增特征"
        "双侧覆盖∧embargo 幸存（头注 §3）"
    )
    say("embargo=窗界两侧 14 日（中点式，英超+英冠域边界，头注 §2）；Shin 臂只报不判（头注 §7）")
    slices, audit = build_slices(
        corpus, args.research, args.main, args.bronze_jc, args.bronze_srct
    )
    REPORTS.mkdir(exist_ok=True)
    if args.stage == "selftest":
        name = "英伦合并"
        dev = [r for r in slices[name] if r.window == "搜索"]
        say(
            f"selftest：{name} 拟合面 n={len(slices[name])}（搜索 {len(dev)}）——"
            "只跑①步开发窗 τ CV，不产读数"
        )
        for step in STEP_ORDER:
            covered = sum(1 for r in dev if r.covered[step])
            say(f"  {step} 搜索窗可派生 {covered} 场")
            if covered == 0:
                say(f"  τ CV[{step}] 跳过（开发窗供给 0——头注 §4 供给剔除路径）")
                continue
            std = fra.Standardizer.fit(dev, STEP_FEATURES[step])
            means, best = rra.tau_cv(dev, std, STEP_FEATURES[step])
            say(f"  τ CV[{step}]：{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}")
        say("selftest ok：面装配+E-40 拟合器机械运转；验证/确认窗读数未产出（holdout 纪律）")
        (REPORTS / "11-selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return
    if args.stage == "validation":
        if RESULTS_CONF.exists():
            prior = json.loads(RESULTS_CONF.read_text(encoding="utf-8"))
            if prior.get("consumed"):
                raise SystemExit(
                    "确认窗已消费——重跑 validation=违约（L-19；holdout 已终局，"
                    "如需另开周期先归档本周期产物）"
                )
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
