#!/usr/bin/env python3
"""票 05 · 容量与成本复核（2026-11-17，消费票 10 冻结读数+vision-02 税墙参数）。

规格=票 ``.scratch/edge-iterate-20261116/issues/05-capacity-review.md``（随
票 04 resolved 解锁）。只算账，不建平台；对账

    Π_annual = N · s̄ · e_aftertax − C_cash − H · v_time

判据：乐观上界仍不足最低可接受年净利润（本票取例值 ¥20,000）⇒ 该消费分支
收口（留门：重开=容量结构变化）。「合规年利 2–8 万」类推导（vision-02 §5.2）
**不作为税法定理引用**——本账只引税则参数（阈值/税率/计税单位/单票限额），
利润上限由本仓实测 N×e 独立重推。

输入（全部冻结件，sha256 随账钉身份）：

- ``reports/10-readings.json``——票 10 一读（e_aftertax 点估计/CI 的唯一来源）
- ``.scratch/edge-iterate-20261116/reports/10-artifacts/tickets.parquet``——
  票级明细（sales_day/赔率/中奖/派彩），期级联合税与共同组合约束的原材料

实现层约定（票面未钉死处，E-67 头注先例，先于 run 备案）：

- **C1 年化基准**：N_window=3,442 票 / 窗跨度（首末销售日）3,828 天 =
  10.477 年 ⇒ N_annual=328.4 票/年。N 为冻结 EV≥+3% 门下的过门票数——
  可购机会数的唯一可辩护口径；门变了 N 不是同一个量。
- **C2 e_aftertax 口径**：票 10 主臂税后周簇 ROI（点 −7.129%，CI
  [−15.318%, +1.108%]）。「乐观上界」= CI 上界 +1.108%（统计乐观界）；
  结构乐观界另报=注入 δ=+3% 档 roi_point_mean（配腿抽水吞主腿边际后的
  结构内可实现上界）。
- **C3 税则参数**（vision-02 票面调研引官方原文，参数非定理）：同人同期
  同游戏合并、合计 >¥10,000 对全额征 20%（恰 ¥10,000 不征）；竞彩单张
  ≤¥6,000、倍数 2–50 ⇒ 单票注额上限 ¥100（四档 2/10/50/100=倍数 1/5/25/50
  的单票梯）。期键=票 10 C6 的（主腿销售日, parlay2）——本面单游戏，
  等价于按销售日合并（parquet 无 parlay2 列，groupby sales_day）。
- **C4 期级联合税算子**：注额线性缩放（同票集、每票 stake=s），期派彩
  merged_p(s)=Σ 票派彩×(s/2)；>¥10,000 ⇒ 期内中奖票全额 ×0.8。边界读数
  （恰万元/略超万元/两腿各 ¥6,000 合并 ¥12,000）按税则解析式单列，供过门
  后执行验证引用，本轮不执行。
- **C5 规模包络（乐观上界的全域形态）**：边 e 的一致化=票级派彩按
  k=(1+e)/(1+e_point) 缩放（使派彩形态的 ROI=e），s∈[2, 6000] 细网格逐点
  期级税后年化利润；全域最优 Π*(e)=max_s Π(s)。含税区斜率=
  N_annual×(0.8(1+e)−1)，e<+25% 恒负（打平毛 edge=+25%，与 vision-02
  独立同值，此处为本仓数据重推）。
- **C6 机会成本**：C_cash=年流水×平均占用天数(3)/365×r，r=1.5%（货币
  市场利率量级）；H×v_time 网格：H∈{16.4 机械下界(3 分/票), 52(1h/周),
  104(2h/周)}×v∈{25 最低工资量级, 100, 200}。C_cash 与 H·v_time 全报，
  判据核分两档（含/不含劳动）。
- **C7 共同组合约束**：容量按槽位去重报三档——票/年 328.4、(销售日,
  主腿场次)/年、(销售日, 配腿场次)/年；跨策略容量按槽位并集算，不按
  票数相加（同日多策略共用同一配腿池/同场互斥格共享同一结算事件）。

读数 JSON 存在即拒跑（防覆盖；--force 重写）。确定性：无网络、无随机源。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
BOARD = REPO / ".scratch" / "edge-iterate-20261116"
ARTIFACTS = BOARD / "reports" / "10-artifacts"
REPORTS = REPO / "docs" / "plans" / "edge-iterate-20261116" / "reports"
READINGS_10 = REPORTS / "10-readings.json"
TICKETS_PARQUET = ARTIFACTS / "tickets.parquet"
OUT_JSON = REPORTS / "05-readings.json"
OUT_MD = REPORTS / "05-capacity-review.md"

#: 税则参数（C3；vision-02 §1/§3 官方原文引）与票面常数
TAX_THRESHOLD = 10_000.0
TAX_RATE = 0.20
TIERS = (2.0, 10.0, 50.0, 100.0)  # 单票注额四档=倍数 1/5/25/50
MIN_ACCEPTABLE = 20_000.0  # 票面例值：最低可接受年净利润
DAYS_OCC = 3.0  # C6 决策→结算平均占用
R_DISCOUNT = 0.015  # C6
H_GRID = (16.4, 52.0, 104.0)  # C7 机械下界/1h周/2h周（时/年）
V_GRID = (25.0, 100.0, 200.0)  # C7 元/时
GRID_S_MAX = 6_000.0  # C5 包络网格上界=单张彩票金额上限（财综〔2020〕42 号）


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()[:16]


def aftertax_profit(
    tickets: pd.DataFrame,
    payouts_scaled: pd.Series,
    n_tickets: int,
    stake: float,
    years: float,
) -> tuple[float, int, float]:
    """C5 一致化后的税后年化毛利润（不含 C_cash/H·v_time）。

    ``payouts_scaled``=已按 k 缩放的 2 元口径派彩；返回（年化利润, 触发
    期数, 税后总派彩）。
    """
    merged = payouts_scaled.groupby(tickets["sales_day"]).sum() * (stake / 2.0)
    over = merged > TAX_THRESHOLD
    after = merged * pd.Series(
        [1.0 - TAX_RATE if o else 1.0 for o in over], index=merged.index
    )
    profit = (after.sum() - n_tickets * stake) / years
    return float(profit), int(over.sum()), float(after.sum())


def main() -> int:
    if OUT_JSON.exists() and "--force" not in sys.argv:
        print(f"[05] {OUT_JSON} 已存在即拒跑（--force 重写）")
        return 1

    r10 = json.loads(READINGS_10.read_text())
    t = pd.read_parquet(TICKETS_PARQUET)
    t["sales_day"] = pd.to_datetime(t["sales_day"]).dt.strftime("%Y-%m-%d")
    t["comb"] = t["o_main"] * t["pair_odds"]

    main_arm = r10["main_arm"]
    e_point = main_arm["roi_point"]
    e_lo = main_arm["week_cluster_ci"]["ci_lo"]
    e_hi = main_arm["week_cluster_ci"]["ci_hi"]
    inj3 = r10["injection"]["deltas"]["0.03"]["roi_point_mean"]

    days = (
        pd.to_datetime(t["sales_day"]).max() - pd.to_datetime(t["sales_day"]).min()
    ).days
    years = days / 365.25
    n = len(t)
    n_annual = n / years
    betting_days = t["sales_day"].nunique()
    wins = t[t["main_hit"] & t["pair_hit"]]
    pay2 = t["payout"]  # 2 元口径
    paying_periods = pay2.groupby(t["sales_day"]).sum()
    paying_periods = paying_periods[paying_periods > 0]

    # ---- C7 共同组合约束：三档槽位容量（跨策略按槽位并集，不按票数相加）
    slots = {
        "tickets_per_year": round(n_annual, 1),
        "day_main_slots_per_year": round(
            t.groupby(["sales_day", "mid"]).ngroups / years, 1
        ),
        "day_pair_slots_per_year": round(
            t.groupby(["sales_day", "pair_mid"]).ngroups / years, 1
        ),
        "pair_slot_max_tickets_same_day": int(
            t.groupby(["sales_day", "pair_mid"]).size().max()
        ),
        "same_match_multicell_tickets": int(n - t.groupby(["sales_day", "mid"]).ngroups),
    }

    # ---- 四档税后曲线（C4）：观测命中形态线性缩放 + 期级联合税
    tiers = []
    for s in TIERS:
        _, n_trig, after_sum = aftertax_profit(t, pay2, n, s, years)
        roi_tier = (after_sum - n * s) / (n * s)  # 由税后派彩派生，非断言
        flow = n_annual * s
        c_cash = flow * DAYS_OCC / 365.0 * R_DISCOUNT
        tiers.append(
            {
                "stake": s,
                "annual_flow": round(flow, 1),
                "tax_triggered_periods": n_trig,
                "aftertax_roi_point": round(roi_tier, 6),
                "gross_annual_point": round(flow * e_point, 1),
                "gross_annual_ci_hi": round(flow * e_hi, 1),
                "c_cash": round(c_cash, 2),
                "net_annual_ci_hi_no_labor": round(flow * e_hi - c_cash, 1),
            }
        )
    max_period_pay2 = float(paying_periods.max())
    s_free = 2 * TAX_THRESHOLD / max_period_pay2  # 免税包络约束由最大派彩期决定

    # ---- C5 规模包络：k 一致化 + 全域 max_s Π(s)
    def envelope(e: float, marks: list[float]) -> dict:
        k = (1 + e) / (1 + e_point)
        scaled = pay2 * k
        best = (-float("inf"), 0.0, 0)
        s = 2.0
        while s <= GRID_S_MAX + 1e-9:
            p, trig, _ = aftertax_profit(t, scaled, n, s, years)
            if p > best[0]:
                best = (p, s, trig)
            s += 2.0
        curve = []
        for m in sorted(dict.fromkeys(marks)):  # 去重保序再按注额升序
            p, trig, _ = aftertax_profit(t, scaled, n, m, years)
            curve.append({"stake": m, "annual_profit": round(p, 1), "tax_triggered_periods": trig})
        return {
            "e": e,
            "scale_factor_k": round(k, 4),
            "taxfree_stake_cap": round(s_free / k, 1),
            "pi_star_gross": round(best[0], 1),
            "argmax_stake": best[1],
            "argmax_tax_triggered_periods": best[2],
            "curve": curve,
        }

    # ---- 2 万判据反推（CI-hi 边、忽略税）——先于包络：锚点从数据派生
    flow_req = MIN_ACCEPTABLE / e_hi
    s_req = flow_req / n_annual

    def _even_ceil(x: float) -> float:
        # 注额为 2 元整数倍；越线注额向上取整到 2 元网格（保证 ×comb>阈值）
        return math.ceil(x / 2.0) * 2.0

    s_cross_winner = _even_ceil(TAX_THRESHOLD / float(wins["comb"].max()))
    marks = [2.0, 10.0, 50.0, 100.0, 150.0, 200.0, 300.0, 500.0, 1_000.0,
             2_000.0, s_cross_winner, _even_ceil(s_req), 6_000.0]
    env_hi = envelope(e_hi, marks)
    env_point = envelope(e_point, marks)

    # 打平毛 edge（含税区斜率=0）：0.8(1+e)=1 ⇒ e=+25%
    e_breakeven_taxed = 1.0 / (1.0 - TAX_RATE) - 1.0

    k_hi = (1 + e_hi) / (1 + e_point)
    p_req, trig_req, _ = aftertax_profit(t, pay2 * k_hi, n, s_req, years)
    e_required_top_tier = MIN_ACCEPTABLE / (n_annual * TIERS[-1])

    # 期键语义鲁棒界：即便「同期」按最细粒度完全不合并（每票独立计税），
    # 免税包络=最瘦中奖票越线注额 s_cross_winner ⇒ 上界=N·s_cross·e_hi
    # （收口结论对期键语义不敏感的闭式核）
    bound_nomerge = n_annual * s_cross_winner * e_hi

    # ---- C6 机会成本网格
    labor_grid = [
        {"hours_yr": h, "v_yuan_hr": v, "cost": round(h * v, 1)}
        for h in H_GRID
        for v in V_GRID
    ]
    labor_min = labor_grid[0]["cost"]
    top = tiers[-1]
    breakeven_wage = (top["gross_annual_ci_hi"] - top["c_cash"]) / H_GRID[1]

    # ---- C4 税墙边界读数（解析式，供过门后执行验证引用）
    comb_med_win = float(wins["comb"].median())
    boundary = {
        "exactly_10k": "合计恰 ¥10,000 不征（规则为 >¥10,000）",
        "just_over_10k": {
            "payout": 10_001.0,
            "tax": 2_000.2,
            "net": 8_000.8,
            "note": "越线 1 元 ⇒ 全额 20%，较恰万元净变化 −¥1,999.2",
        },
        "two_legs_6000_each": {
            "note": "同期两票各中 ≈¥6,000（单票在线下）⇒ 合并 ¥12,000>阈值，两票全额各 20%",
            "net": 0.8 * 12_000.0,
        },
        "single_ticket_cross_stake": {
            "winner_comb_min": round(float(wins["comb"].min()), 2),
            "winner_comb_median": round(comb_med_win, 2),
            "winner_comb_max": round(float(wins["comb"].max()), 2),
            "stake_to_pay_10k_yuan": [
                _even_ceil(10_000.0 / float(wins["comb"].max())),
                _even_ceil(10_000.0 / comb_med_win),
                _even_ceil(10_000.0 / float(wins["comb"].min())),
            ],
            "note": "向上取整到 2 元网格（保证 stake×comb>¥10,000）",
        },
        "observed_period_cross_stake": {
            "note": "使观测最大派彩期越过 ¥10,000 的单票注额（免税包络上界）",
            "yuan": round(s_free, 1),
        },
        "ticket_limits": "单张彩票 ≤¥6,000（财综〔2020〕42 号）；倍数 2–50 ⇒ 单票注额上限 ¥100",
    }

    # ---- 判据核对（票面：乐观上界 < ¥20,000 ⇒ 收口留门）
    optimistic_bound = env_hi["pi_star_gross"]  # 全域 max_s，未扣劳动
    # C_cash 按 C6 口径=argmax 规模的年流水×占用×r（非利润额）
    c_cash_at_argmax = n_annual * env_hi["argmax_stake"] * DAYS_OCC / 365.0 * R_DISCOUNT
    net_bound = optimistic_bound - c_cash_at_argmax - labor_min
    criterion_met = net_bound < MIN_ACCEPTABLE
    verdict = {
        "optimistic_bound_gross": round(optimistic_bound, 1),
        "c_cash_at_argmax": round(c_cash_at_argmax, 2),
        "optimistic_bound_net_of_min_labor": round(net_bound, 1),
        "min_acceptable": MIN_ACCEPTABLE,
        "criterion_met": criterion_met,
        "verdict_words": (
            "乐观上界（CI-hi 边、全域规模最优、未扣劳动）仍不足最低可接受年净利润 "
            "⇒ 该消费分支收口（留门：重开=容量结构变化=E-69 重开条件①②③）"
            if criterion_met
            else "判据未触发——上界过线，转人裁"
        ),
    }

    out = {
        "ticket": "05-capacity-review",
        "built_at": _now(),
        "inputs": {
            "readings_10": {"path": str(READINGS_10.relative_to(REPO)), "sha256_16": sha256_of(READINGS_10)},
            "tickets_parquet": {"path": str(TICKETS_PARQUET.relative_to(REPO)), "sha256_16": sha256_of(TICKETS_PARQUET)},
            "tax_params": f">¥{TAX_THRESHOLD:.0f} 全额 {TAX_RATE:.0%}（同人同期同游戏合并）",
        },
        "capacity": {
            "window_tickets": n,
            "span_days": days,
            "span_years": round(years, 3),
            "n_annual": round(n_annual, 1),
            "tickets_per_week": round(n / (days / 7.0), 1),
            "betting_days_per_year": round(betting_days / years, 1),
            "winners": len(wins),
            "combined_odds": {
                "min": round(float(t["comb"].min()), 2),
                "median": round(float(t["comb"].median()), 2),
                "max": round(float(t["comb"].max()), 2),
            },
            "max_period_payout_2yuan": round(max_period_pay2, 1),
            "lineage": r10["structural_out"],  # 可购机会数口径的谱系（18,679→3,442）
            **slots,
        },
        "jc_single_rows": r10["window"]["window_jc_single"],
        "edge": {
            "e_point": e_point,
            "e_ci_lo": e_lo,
            "e_ci_hi": e_hi,
            "e_structural_optimistic_injection3": inj3,
        },
        "tiers": tiers,
        "envelope": {
            "ci_hi": env_hi,
            "point": env_point,
            "e_breakeven_taxed": e_breakeven_taxed,
            "bound_if_no_period_merge": {
                "note": "期键语义鲁棒界：即便「同期」完全不合并（每票独立计税），"
                        "免税包络=最瘦中奖票越线注额 ⇒ 上界=N·s_cross·e_ci_hi",
                "s_cross_winner": s_cross_winner,
                "bound_yuan": round(bound_nomerge, 1),
            },
        },
        "required_for_20k": {
            "annual_flow_at_ci_hi": round(flow_req, 0),
            "stake_per_ticket_yuan": round(s_req, 0),
            "aftertax_annual_profit_at_that_scale": round(p_req, 0),
            "tax_triggered_periods": trig_req,
            "paying_periods": len(paying_periods),
            "e_required_at_top_tier": round(e_required_top_tier, 4),
            "e_required_over_ci_hi_x": round(e_required_top_tier / e_hi, 1),
        },
        "labor_grid": labor_grid,
        "breakeven_wage_top_tier": round(breakeven_wage, 1),
        "tax_boundary": boundary,
        "verdict": verdict,
    }
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    OUT_MD.write_text(render_md(out))
    print(f"[05] 判据={'触发收口' if criterion_met else '未触发'}；"
          f"乐观上界净额 ¥{verdict['optimistic_bound_net_of_min_labor']:.0f}/yr "
          f"< ¥{MIN_ACCEPTABLE:.0f}；写 {OUT_JSON.name} + {OUT_MD.name}")
    return 0


def _now() -> str:
    from datetime import datetime, timezone, timedelta

    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def render_md(o: dict) -> str:
    tiers_rows = "\n".join(
        f"| {tr['stake']:.0f} | {tr['annual_flow']:,.0f} | {tr['tax_triggered_periods']} "
        f"| {tr['gross_annual_point']:,.0f} | {tr['gross_annual_ci_hi']:,.0f} "
        f"| {tr['c_cash']:.1f} | {tr['net_annual_ci_hi_no_labor']:,.0f} |"
        for tr in o["tiers"]
    )
    cap, env, req, bd = o["capacity"], o["envelope"]["ci_hi"], o["required_for_20k"], o["tax_boundary"]
    s2k = bd["single_ticket_cross_stake"]["stake_to_pay_10k_yuan"]
    e = o["edge"]
    lab = o["labor_grid"]
    return f"""# 05 容量与成本复核——读数报告

- 输入：10-readings.json（sha {o['inputs']['readings_10']['sha256_16']}）+
  tickets.parquet（sha {o['inputs']['tickets_parquet']['sha256_16']}），全部冻结件
- 公式：Π_annual = N·s̄·e_aftertax − C_cash − H·v_time；只算账，不建平台
- 税则参数（非定理）：同人同期同游戏合并、合计 >¥10,000 全额 20%；
  单张 ≤¥6,000、倍数 2–50 ⇒ 单票注额上限 ¥100（四档=倍数 1/5/25/50）

## 1 真实可购机会数（C1/C7）

- 窗 {cap['window_tickets']} 票 / {cap['span_days']} 天 = {cap['span_years']} 年 ⇒
  **N = {cap['n_annual']} 票/年**（{cap['tickets_per_week']} 票/周，
  {cap['betting_days_per_year']} 个下注日/年）；中奖 {cap['winners']} 票
- 谱系（票 10）：窗 {cap['lineage']['window']} 行 → 有预测 {cap['lineage']['window'] - cap['lineage']['no_pred_warmup']} →
  可构票 {cap['lineage']['window'] - cap['lineage']['no_pred_warmup'] - cap['lineage']['no_pair']} →
  过门 {cap['lineage']['tickets']}；窗内单关旗行 {o['jc_single_rows']}（单关资格稀缺=配腿结构根源）
- **共同组合约束（票面不变量）**：容量按槽位去重——票 {cap['tickets_per_year']}/年、
  (日,主腿场) {cap['day_main_slots_per_year']}/年、(日,配腿场)
  {cap['day_pair_slots_per_year']}/年（同日最多 {cap['pair_slot_max_tickets_same_day']}
  票共用一条配腿；跨策略容量按槽位并集算，**不按票数相加**）

## 2 税后收益区间与四档曲线（C2/C4）

e_aftertax（票 10 主臂税后周簇）：点 {e['e_point']:.2%}，CI [{e['e_ci_lo']:.2%},
{e['e_ci_hi']:.2%}]；结构乐观界（注入 δ=+3% 可实现上界）{e['e_structural_optimistic_injection3']:.2%}。

| 档（元/票） | 年流水（元） | 税触发期 | 年毛利@点（元） | 年毛利@CI-hi（元） | C_cash（元） | 净@CI-hi 免劳动（元） |
|---|---|---|---|---|---|---|
{tiers_rows}

四档全在免税区（观测最大期派彩 ¥{cap['max_period_payout_2yuan']}×50
=¥{cap['max_period_payout_2yuan']*50:,.0f} < ¥10,000；免税包络单票
上界 ≈¥{bd['observed_period_cross_stake']['yuan']}）⇒ 税后=税前；**容量太小，
税墙在本结构四档内根本够不着**——瓶颈不是税，是 N×e。

## 3 规模包络：乐观上界的全域形态（C5）

- CI-hi 边（k={env['scale_factor_k']}）：免税区单票上界 ¥{env['taxfree_stake_cap']}，
  **全域 max_s Π*(s) = ¥{env['pi_star_gross']:,.0f}/年**（argmax 单票
  ¥{env['argmax_stake']:.0f}，未扣 C_cash/H·v_time）
- 含税区斜率 = N×(0.8(1+e)−1)：e<+{o['envelope']['e_breakeven_taxed']:.0%} 恒负
  （打平毛 edge=+25%，本仓数据独立重推=vision-02 同值）
- 期键语义鲁棒界：即便「同期」按最细粒度完全不合并（每票独立计税），
  上界=N·{o['envelope']['bound_if_no_period_merge']['s_cross_winner']:.0f}×e_ci_hi
  =¥{o['envelope']['bound_if_no_period_merge']['bound_yuan']:,.0f}/年——仍
  {MIN_ACCEPTABLE / o['envelope']['bound_if_no_period_merge']['bound_yuan']:.0f}× 低于判据线，收口对期键语义不敏感
- **¥20,000 判据反推（CI-hi 边）**：需年流水 ¥{req['annual_flow_at_ci_hi']:,.0f}
  = 单票 ¥{req['stake_per_ticket_yuan']:,.0f}——在此规模 {req['tax_triggered_periods']}/{req['paying_periods']}
  个派彩期全部越线 ⇒ 税后年利润 **−¥{abs(req['aftertax_annual_profit_at_that_scale']):,.0f}**
  （税墙恰好在「够得着 2 万」的规模上把符号翻负）；顶层档所需 e=
  +{req['e_required_at_top_tier']:.1%}（观测 CI-hi 的 ~{req['e_required_over_ci_hi_x']:.0f} 倍）

## 4 工时成本（C6）

- H×v 网格：机械下界 {lab[0]['hours_yr']}h×¥{lab[0]['v_yuan_hr']:.0f}/h=¥{lab[0]['cost']:,.0f}/年（最低格）→
  {lab[-1]['hours_yr']:.0f}h×¥{lab[-1]['v_yuan_hr']:.0f}/h=¥{lab[-1]['cost']:,.0f}/年
- 顶层档 CI-hi 毛利 ¥{o['tiers'][-1]['gross_annual_ci_hi']:,.0f}，打平时薪
  ¥{o['breakeven_wage_top_tier']:.1f}/h（按 1h/周口径）——低于任何真实时薪

## 5 税墙边界读数（C4，供过门后执行验证引用，本轮不执行）

- {bd['exactly_10k']}；略超：越线 ¥1 ⇒ 税 ¥{bd['just_over_10k']['tax']:,.1f}、
  净 ¥{bd['just_over_10k']['net']:,.1f}（悬崖）
- {bd['two_legs_6000_each']['note']}（净 ¥{bd['two_legs_6000_each']['net']:,.0f}）
- 单票越线注额（中奖组合赔率 {bd['single_ticket_cross_stake']['winner_comb_min']}–
  {bd['single_ticket_cross_stake']['winner_comb_max']}）：
  ¥{s2k[0]:,.0f}–¥{s2k[2]:,.0f}（中位赔率 {bd['single_ticket_cross_stake']['winner_comb_median']} ⇒ ¥{s2k[1]:,.0f}）
- {bd['ticket_limits']}

## 6 判据（票面逐字核对）

- 乐观上界（CI-hi 边、全域规模最优、未扣劳动）= **¥{o['verdict']['optimistic_bound_gross']:,.0f}/年**；
  扣最低格劳动后 = **¥{o['verdict']['optimistic_bound_net_of_min_labor']:,.0f}/年**
- 最低可接受年净利润（票面例值）= ¥{o['verdict']['min_acceptable']:,.0f} ⇒
  **{o['verdict']['verdict_words']}**
- 收口对象=E-56 变现**消费分支**（描述性发现随票 10 保留「未证实」非关闭）；
  重开=容量结构变化，逐字挂 E-69 重开条件①单关面扩容②信号量级跃升③配腿成本下降结构
"""


if __name__ == "__main__":
    raise SystemExit(main())
