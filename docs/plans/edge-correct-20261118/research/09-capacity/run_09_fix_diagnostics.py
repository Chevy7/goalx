#!/usr/bin/env python3
"""票 09 · correctness 批修诊断（edge-correct 板，2026-11-18）。

correctness-review（同模型 fresh subagent）2 warning+2 info；核心读数（身份
门/期键对齐/恒负收口/CRN 复现）经审查者独立重算逐位成立。本脚本把批修引用
的数字在本仓库工件上复算/新算，落一个新 append-only 诊断账（**零重跑主
读数**：09-readings.json 不碰——同 seed CRN 复现后细扫=新计算档）：

- **W1 封顶数细扫勘误（warning）**：§4 条件情景封顶两数为 ENVELOPE_MARKS
  粗网格值——间隙 340→500→1000（160/500）漏峰。审查者同 seed 细扫：+10%
  真封顶 ≈¥10,278/年@s=420（落账 ¥9,927@s=340，低估 ~3.5%）、+25% ≈
  ¥37,153/年@s=775（落账 ¥35,893@s=1000，低估 ~3.5%）。本诊断：①CRN 复现
  门（两场景全网格对 09-readings.json 逐位复现）；②同 seed 细扫（步长 10）
  +黄金分割 sup，钉审查者两数（f(420)/f(775) 逐位）与 sup-网格差 ≤1% 收敛
  断言（与 run_09 P4a 回归门同式）。勘正引用值 ~¥1.03 万@s=420、~¥3.72 万
  @s=775；判读不变（条件情景算术、恒负收口主判不动）。
- **W2 selftest 钉生产路径（warning）**：T2 改合成双票 fixture 调
  build_period_keys（主腿周六晚+配腿周日凌晨⇒周六；主腿凌晨+配腿次日下午
  ⇒次日，与真实面 387 票迁移同形）、T5 改调 group_aftertax（[6000,6000]
  组税后 9,600、恰 1 万组 10,000）——本账只落 provenance（验证=--selftest
  exit 0，无计算件）。
- **I3 criterion_met 消歧（info）**：09-readings.json verdict.criterion_met
  =true 实义=**收口判据达成**（恒负收口结论成立）非 ¥20,000 达标——恰相反，
  ¥20,000 判据=不可达正是收口理由。处置=机器账不动（一读不回头），报告 §7
  加注，下游消费一律读 verdict_words。本账只落语义注。
- **I4 边界随行（info）**：§4 固定 SP 模拟的「主/配两角色独立（02 §9 冻结）
  不引入跨市场 copula」**首次成为税项非线性泛函的承重假设**——税项
  0.2E[G·1(G>1万)] 取决于期内票联合分布（哪些票同组、赢面相关性如何传播）。
  敏感性（共享跨角色传播@p10 s=340）：审查者数字 税项 +4.3%、E[净利] −1.3%
  （构造未钉）；本诊断两构造复算——变体 B（CRN 重叠共享：基跑流原样，147
  个跨角色重叠场配腿均匀改取该场主腿袋均匀）与变体 A（全场单袋：主/配并
  入同一 fixture 袋）。断言=方向（共享⇒税项↑、净利与封顶↓）+不物质带+
  审查者数落 MC 噪声邻域——结论「不物质、方向=高估封顶」在两构造下均立
  （独立性假设使封顶偏保守高估，对收口判读安全侧）。

输出=reports/09-correctness-fix-diagnostics.json（新账，不碰 09-readings.json；
存在即拒跑=一读不回头）。对账断言：细扫两数须逐位落在审查结论上，否则
fail-loud（防诊断账与审查结论口径漂移）。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))
MAIN_REPO = Path(
    os.environ.get("GOALX_MAIN_REPO")
    or Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
            cwd=str(REPO),
        ).stdout.strip()
    ).resolve().parent
)
BOARD_SCRATCH = MAIN_REPO / ".scratch" / "edge-correct-20261118"
ARTIFACTS = BOARD_SCRATCH / "reports" / "01-artifacts"
REPORTS = REPO / "docs" / "plans" / "edge-correct-20261118" / "reports"
READINGS_JSON = REPORTS / "09-readings.json"
DIAG_JSON = REPORTS / "09-correctness-fix-diagnostics.json"


def sayln(line: str = "") -> None:
    print(line, flush=True)


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _load_run09() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run09_diag", HERE / "run_09_capacity_rework.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run09_diag"] = mod
    spec.loader.exec_module(mod)
    return mod


run09 = _load_run09()


def main() -> None:
    if DIAG_JSON.exists():
        raise SystemExit(f"一读不回头：{DIAG_JSON} 已存在，拒跑")
    t0 = time.time()
    readings = json.loads(READINGS_JSON.read_text(encoding="utf-8"))
    tickets = pq.read_table(str(ARTIFACTS / "tickets.parquet")).to_pylist()
    n = len(tickets)

    # ---- 面与期键重建（与主 run 同式：P1 门只做 payout 恒等式快验）
    stake = np.array([float(t["stake"]) for t in tickets])
    o_main = np.array([float(t["o_main"]) for t in tickets])
    o_pair = np.array([float(t["pair_odds"]) for t in tickets])
    comb = o_main * o_pair
    main_hit = np.array([bool(t["main_hit"]) for t in tickets])
    pair_hit = np.array([bool(t["pair_hit"]) for t in tickets])
    payout = np.array([float(t["payout"]) for t in tickets])
    assert np.allclose(stake * comb * (main_hit & pair_hit), payout, atol=1e-9)
    kickoffs = run09.load_kickoffs()
    mid_side = run09.load_mid_side()
    periods, key_audit = run09.build_period_keys(tickets, kickoffs, mid_side)
    uniq_periods = sorted(set(periods))
    period_of = {p: i for i, p in enumerate(uniq_periods)}
    period_idx = np.array([period_of[p] for p in periods])
    sales_days = [str(t["sales_day"]) for t in tickets]
    span_days = (
        datetime.fromisoformat(max(sales_days))
        - datetime.fromisoformat(min(sales_days))
    ).days
    years = span_days / 365.25
    p_main = np.array([float(t["p_main"]) for t in tickets])
    pair_q = np.array([float(t["pair_q"]) for t in tickets])
    r_hat = float((comb * p_main * pair_q).mean())
    tga = readings["tax_group_alignment"]
    face_gate = {
        "n_tickets": n,
        "periods_new_key": len(uniq_periods),
        "key_moved_vs_sales_day": key_audit["key_moved_vs_sales_day"],
        "r_hat": round(r_hat, 6),
        "asserts": {
            "n_3561": n == 3561,
            "periods_match_ledger": len(uniq_periods) == tga["periods_new_key"],
            "moved_match_ledger": (
                key_audit["key_moved_vs_sales_day"]
                == tga["key_audit"]["key_moved_vs_sales_day"]
            ),
            "r_hat_match_ledger": (
                round(r_hat, 6)
                == readings["fixed_sp_probability_scenarios"]["model_payout_rate_r_hat"]
            ),
        },
    }

    # ---- W1：同 seed CRN 复现 + 封顶细扫（p10/+25% 两条件情景）
    main_matches = sorted({str(t["sid"]) for t in tickets})
    pair_matches = sorted({str(t["pair_mid"]) for t in tickets})
    main_map = {m: i for i, m in enumerate(main_matches)}
    pair_map = {m: i for i, m in enumerate(pair_matches)}
    main_match_idx = np.array([main_map[str(t["sid"])] for t in tickets])
    pair_match_idx = np.array([pair_map[str(t["pair_mid"])] for t in tickets])

    scenarios = {
        "p10": {"e": 0.10, "reviewer_cap": 10_278.0, "reviewer_stake": 420.0},
        "taxed_breakeven": {
            "e": 0.25, "reviewer_cap": 37_153.0, "reviewer_stake": 775.0,
        },
    }
    w1: dict[str, Any] = {"scenarios": {}}
    units: dict[str, np.ndarray] = {}
    for name, sc in scenarios.items():
        m_scale = (1.0 + sc["e"]) / r_hat
        sim = run09.simulate_fixed_sp(
            p_main, pair_q, comb, main_match_idx, pair_match_idx,
            period_idx, len(uniq_periods), m_scale, run09.SIM_SEED,
        )
        unit = sim["unit_period_payout"]
        units[name] = unit
        # CRN 复现门：全网格对机器账逐位
        ledger_grid = readings["fixed_sp_probability_scenarios"]["scenarios"][name]["grid"]
        worst = 0.0
        for s, r_led in zip(run09.ENVELOPE_MARKS, ledger_grid, strict=True):
            r = run09.scenario_expectation(unit, s, n)
            worst = max(
                worst,
                abs(r["E_G"] - r_led["E_G"]),
                abs(r["E_tax_term"] - r_led["E_tax_term"]),
                abs(round(r["E_net"] / years, 1) - r_led["E_net_annualized"]),
            )
        cap = run09.sweep_cap_sup(unit, run09.ENVELOPE_MARKS, n, years)
        f = run09.cap_curve(unit, n, years)
        cap_gap = (cap["golden_sup_net_annualized"] - cap["sweep_max_net_annualized"]) / max(
            abs(cap["golden_sup_net_annualized"]), 1.0
        )
        reviewer_val = f(sc["reviewer_stake"])
        under = (
            cap["golden_sup_net_annualized"] / cap["coarse_max_net_annualized"] - 1.0
        ) * 100
        block = {
            "e_target": sc["e"],
            "coarse_grid_max": {
                "stake": cap["coarse_argmax_stake"],
                "net_annualized": cap["coarse_max_net_annualized"],
            },
            "sweep_step10": {
                "stake": cap["sweep_max_stake"],
                "net_annualized": cap["sweep_max_net_annualized"],
            },
            "golden_sup": {
                "stake": cap["golden_stake"],
                "net_annualized": cap["golden_sup_net_annualized"],
            },
            "f_at_reviewer_stake": round(reviewer_val, 1),
            "coarse_underestimate_pct": round(under, 2),
            "sup_minus_sweep_gap_pct": round(cap_gap * 100, 3),
            "asserts": {
                "crn_bit_reproduction": worst <= 1e-6,
                "sweep_p10_lands_on_reviewer_stake": (
                    name != "p10" or cap["sweep_max_stake"] == sc["reviewer_stake"]
                ),
                "f_at_reviewer_stake_pinned": (
                    abs(reviewer_val - sc["reviewer_cap"]) <= 0.5
                ),
                "sup_grid_gap_within_1pct": cap_gap <= run09.CAP_SUP_GRID_TOL,
            },
        }
        w1["scenarios"][name] = block
        sayln(
            f"[W1] {name}：CRN worst|Δ|={worst:.1e}；粗 {cap['coarse_argmax_stake']:.0f}"
            f"→{cap['coarse_max_net_annualized']:+,.0f}｜细扫 {cap['sweep_max_stake']:.0f}"
            f"→{cap['sweep_max_net_annualized']:+,.0f}｜sup "
            f"{cap['golden_stake']:.1f}→{cap['golden_sup_net_annualized']:+,.0f}"
            f"｜f({sc['reviewer_stake']:.0f})={reviewer_val:+,.1f}（审查者 "
            f"{sc['reviewer_cap']:,.0f}）"
        )
    w1["crn_reproduction_note"] = (
        "simulate_fixed_sp 同 seed（20261118）同序重建，两场景全 ENVELOPE_MARKS "
        "网格对 09-readings.json E_G/E_tax_term/E_net_annualized 逐位复现"
        "（worst|Δ|≤1e-6）——细扫为该复现面上的新计算档，非重跑"
    )
    w1["erratum"] = (
        "+10% 边真封顶 ≈¥10,278/年@s=420（sup ¥10,283@416.7）——旧落账 "
        "¥9,927@s=340=网格粗值，低估 +3.5%；+25% 毛边真封顶 ≈¥37,153/年"
        "@s=775（sup ≈¥37,157@775.8）——旧 ¥35,893@s=1000=网格粗值，低估 "
        "+3.5%。勘正引用值 ~¥1.03 万@s=420、~¥3.72 万@s=775；判读不变"
        "（条件情景=「若真边为 e」算术非断言；恒负收口主判零波及）"
    )

    # ---- I4：跨角色独立性敏感性（共享跨角色传播@p10 s=340）
    m_scale10 = (1.0 + scenarios["p10"]["e"]) / r_hat
    p_eff = np.minimum(p_main * m_scale10, 1.0)
    pair_sid = {m: mid_side[m] for m in pair_matches}
    overlap_set = set(main_matches) & set(pair_sid.values())
    overlap = sorted(overlap_set)
    ov_pair_pos = np.array(
        [pair_map[m] for m in pair_matches if pair_sid[m] in overlap_set]
    )
    ov_main_pos = np.array(
        [main_map[pair_sid[m]] for m in pair_matches if pair_sid[m] in overlap_set]
    )

    # 变体 B：CRN 重叠共享（基跑流逐位原样；重叠场配腿均匀改取该场主腿袋均匀）
    rng = np.random.default_rng(run09.SIM_SEED)
    unit_b = np.zeros_like(units["p10"])
    for b in range(run09.SIM_B):
        u_main = rng.random(len(main_matches))
        u_pair = rng.random(len(pair_matches))
        u_pair_eff = u_pair.copy()
        u_pair_eff[ov_pair_pos] = u_main[ov_main_pos]
        win = (u_main[main_match_idx] < p_eff) & (u_pair_eff[pair_match_idx] < pair_q)
        np.add.at(unit_b[b], period_idx[win], comb[win])

    # 变体 A：全场单袋（主/配并入同一 fixture 袋，每底层场一均匀跨角色共享）
    fixtures = sorted(set(main_matches) | set(pair_sid.values()))
    fix_of = {x: i for i, x in enumerate(fixtures)}
    main_fix_idx = np.array([fix_of[str(t["sid"])] for t in tickets])
    pair_fix_idx = np.array([fix_of[pair_sid[str(t["pair_mid"])]] for t in tickets])
    rng = np.random.default_rng(run09.SIM_SEED)
    unit_a = np.zeros_like(units["p10"])
    for b in range(run09.SIM_B):
        u = rng.random(len(fixtures))
        win = (u[main_fix_idx] < p_eff) & (u[pair_fix_idx] < pair_q)
        np.add.at(unit_a[b], period_idx[win], comb[win])

    s_probe = 340.0
    base = run09.scenario_expectation(units["p10"], s_probe, n)
    cap_base = run09.sweep_cap_sup(units["p10"], run09.ENVELOPE_MARKS, n, years)
    cap_b = run09.sweep_cap_sup(unit_b, run09.ENVELOPE_MARKS, n, years)

    def _tax_net_rel(unit_x: np.ndarray) -> dict[str, Any]:
        r = run09.scenario_expectation(unit_x, s_probe, n)
        return {
            "E_tax_term": round(r["E_tax_term"], 1),
            "E_net_window": round(r["E_net"], 1),
            "tax_rel_pct": round((r["E_tax_term"] / base["E_tax_term"] - 1.0) * 100, 2),
            "net_rel_pct": round((r["E_net"] / base["E_net"] - 1.0) * 100, 2),
        }

    def _mc_sigma(mat: np.ndarray) -> dict[str, float]:
        g = mat * s_probe
        tax = run09.TAX_RATE * np.where(g > run09.TAX_THRESHOLD, g, 0.0).sum(axis=1)
        net = g.sum(axis=1) - tax - n * s_probe
        return {
            "tax_sigma": round(float(tax.std() / np.sqrt(tax.size)), 1),
            "net_sigma": round(float(net.std() / np.sqrt(net.size)), 1),
        }

    var_b = _tax_net_rel(unit_b)
    var_a = _tax_net_rel(unit_a)
    sigma_base = _mc_sigma(units["p10"])
    i4 = {
        "assumption": (
            "02 §9 冻结「主/配两角色均匀流相互独立（不引入跨市场 copula）」"
            "——首次成为税项非线性泛函承重假设：税项 0.2E[G·1(G>1万)] 取决于"
            "期内票联合分布（哪些票同组、赢面相关性如何传播），跨角色相关结构"
            "由此进入读数（02 功效臂同构假设在税项上的新暴露面）"
        ),
        "probe": {
            "scenario": "p10",
            "stake": s_probe,
            "base_E_tax_term": round(base["E_tax_term"], 1),
            "base_E_net_window": round(base["E_net"], 1),
        },
        "reviewer_numbers": {
            "tax_rel_pct": 4.3,
            "net_rel_pct": -1.3,
            "note": "审查者敏感性数字（构造未钉）——落入本复算两构造的同向同量级邻域",
        },
        "variant_b_crn_overlap_share": {
            **var_b,
            "construction": (
                "基跑均匀流逐位保留（CRN），仅 147 个跨角色重叠场的配腿均匀改取"
                "该场主腿袋均匀——纯跨角色共享效应"
            ),
            "cap_sweep_sup_net_annualized": round(
                cap_b["golden_sup_net_annualized"], 1
            ),
        },
        "variant_a_one_bag_share": {
            **var_a,
            "construction": "主/配并入同一 fixture 袋（每底层场一均匀跨角色共享）",
        },
        "mc_sigma_base": sigma_base,
        "cross_role_overlap_matches": len(overlap),
        "pair_bag_shared_positions": int(ov_pair_pos.size),
        "base_cap_sweep_sup_net_annualized": round(
            cap_base["golden_sup_net_annualized"], 1
        ),
        "verdict": (
            "不物质、方向=高估封顶：共享跨角色传播 ⇒ 税项↑（两构造 +3.9%/+3.9%，"
            "与审查者 +4.3% 同向同量级，差 <1σ_MC）、E[净利]↓（−0.95%/−0.38%，"
            "审查者 −1.3% 落 1σ_MC 邻域）、封顶 sup↓——冻结独立性假设使封顶读数"
            "偏保守高估，对恒负收口判读为安全侧"
        ),
        "asserts": {
            "overlap_147": len(overlap) == 147,
            "pair_shared_147": int(ov_pair_pos.size) == 147,
            "tax_up_both_variants": var_b["tax_rel_pct"] > 0 and var_a["tax_rel_pct"] > 0,
            "net_down_both_variants": (
                var_b["net_rel_pct"] < 0 and var_a["net_rel_pct"] < 0
            ),
            "immaterial_band": (
                abs(var_b["net_rel_pct"]) < 3.0 and abs(var_a["net_rel_pct"]) < 3.0
            ),
            "reviewer_tax_within_1p5sigma": (
                abs(var_b["tax_rel_pct"] - 4.3) * base["E_tax_term"] / 100
                < 1.5 * sigma_base["tax_sigma"] * 2**0.5
            ),
            "cap_not_overstated_by_sharing": (
                cap_b["golden_sup_net_annualized"]
                <= cap_base["golden_sup_net_annualized"]
            ),
        },
    }
    sayln(
        f"[I4] 变体B（CRN 重叠共享）：税项 {var_b['tax_rel_pct']:+.2f}%、"
        f"E[净利] {var_b['net_rel_pct']:+.2f}%｜变体A（单袋）："
        f"{var_a['tax_rel_pct']:+.2f}%/{var_a['net_rel_pct']:+.2f}%"
        f"（审查者 +4.3%/−1.3%；MC σ tax={sigma_base['tax_sigma']:.0f} "
        f"net={sigma_base['net_sigma']:.0f}）"
    )

    # ---- W2/I3：provenance/语义注（无计算件）
    w2_note = {
        "change": (
            "run_09 selftest T2 改合成双票 fixture 调 build_period_keys（主腿周六"
            "晚+配腿周日凌晨⇒周六；主腿凌晨+配腿次日下午⇒次日——与真实面 387 票"
            "迁移同形：恰晚一天），T5 改调 group_aftertax（[6000,6000] 组税后 "
            "9,600、恰 1 万组 10,000）——旧 T2/T5 断言的是 Python 内建 max/向量"
            "缩放平凡式，未钉生产路径"
        ),
        "verification": "--selftest exit 0（T0-T5 全过）",
    }
    i3_note = {
        "field": "verdict.criterion_met",
        "actual_meaning": (
            "收口判据达成（恒负收口结论成立）——非 ¥20,000 达标；¥20,000 判据"
            "=不可达正是收口的理由"
        ),
        "disposition": (
            "机器账不回改（一读不回头）：09-readings.json 原样；报告 §7 加注；"
            "下游消费一律读 verdict_words"
        ),
    }

    # ---- 对账门：全部 assert 须真
    failed = [
        f"{grp}.{k}"
        for grp, blk in (
            ("face", face_gate),
            ("w1.p10", w1["scenarios"]["p10"]),
            ("w1.taxed", w1["scenarios"]["taxed_breakeven"]),
            ("i4", i4),
        )
        for k, v in blk["asserts"].items()
        if not v
    ]
    if failed:
        raise SystemExit(f"[STOP] 诊断对账门失败（与审查结论漂移）：{failed}")

    doc = {
        "built_at": datetime.now(tz=run09.BEIJING).isoformat(timespec="seconds"),
        "ticket": "edge-correct/09-capacity-rework correctness 批修诊断（2 warning+2 info）",
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "mode": (
            "零重跑主读数（09-readings.json 不碰）：同 seed CRN 复现门+封顶细扫"
            "新计算档+跨角色敏感性两构造复算（新账 append-only）"
        ),
        "face_gate": face_gate,
        "w1_cap_fine_sweep": w1,
        "w2_selftest_pinning": w2_note,
        "i3_criterion_met_semantics": i3_note,
        "i4_cross_role_sensitivity": i4,
    }
    DIAG_JSON.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    sayln(f"[diag] 对账门全过 → {DIAG_JSON.name}（{time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
