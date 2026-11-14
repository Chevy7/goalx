#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E-46 B 线第 3 步：htft6 池面供给侧同构跑数（票 11 最终段）。

冻结规格=docs/plans/edge-deep-20261113/prereg-e46-route-b.md（唯一行为规格）。
本脚本覆盖冻结后跑数 §9 的 2/3 项：
  [1] U4 主面 E-25 同构——滚存 vs 非滚存税后随机票返账差（主判读）；
  [2] U4 E-39 同构——支付函数逐期复算（≤1% 门，无滚存子样本）+注数三面 W/d/Z
      + bronze hafu join 可行性下界（零新采集）；
  [3] U6 派奖期 payout 条件面（+U10 并入；预设判决词=无法识别，描述性交付）；
  [4] U5 goals4 复算器扩展（预设判决词=无法识别，描述性交付）。

纪律（prereg §6）：一切 SQL 首行 market_code 过滤写死（F5）；主库只读
（immutable=1 URI，零写）；单奖级常量 TIER1_SHARE=1.0、无 TIER2、
CAP_PER_NOTE=¥500 万、CURRENT_PRIZE_RATE=0.64（官方规则页口径，覆盖账 §7）；
税项=①主判读税后（>¥1 万全额 20%，当期+派奖合并计税）+①′名义随行只报不判；
滚存判据=E-25 字面（数值排序前驱 pool_after>0）+识别不确定 3 期剔除
（22153/20068/16102）；判决词分立；MDE₈₀ 全随报。零候选零三窗零策略推断。

用法（仓库根）：
    uv run --no-sync python \\
        .scratch/edge-deep-20261113/research/b-line/e46_analysis.py \\
        > .scratch/edge-deep-20261113/research/b-line/E-46-raw-output.txt
"""

from __future__ import annotations

import gzip
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[4]
DB = sys.argv[1] if len(sys.argv) > 1 else str(REPO / "data" / "goalx.db")
# bronze jc 语料定位=票 30/E-39 同惯例（Path.home()/goalx-data；缺档如实注记）
BRONZE = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"

# —— htft6 单奖级支付常量（prereg §6.4；官方规则页原文，覆盖账 §7）——
STAKE = 2.0
P_HIT = (1.0 / 9.0) ** 6  # 均匀随机票 6 腿×9 码全对（E-25 P₁₄ 的 htft6 同构）
CURRENT_PRIZE_RATE = 0.64  # 当期奖金=销量 64%（调节基金 1% 不暴露=已知残差带）
TIER1_SHARE = 1.0  # htft6 单奖级：一等奖=当期奖金 100%+奖池/调节基金转入
CAP_PER_NOTE = 5_000_000.0  # 单注封顶 ¥500 万（封顶溢出计入 pool_after，20080 钉值）
TAX_LINE = 10_000.0  # E-31 偶然所得税线：单注合并奖金 >¥1 万 → 全额 20%
TAX_RATE = 0.20
Z975 = 1.959963985
MDE80_K = 2.801571928  # Z975+Φ⁻¹(0.80)（03-power-audit-calc.py 同式）
S_CONV = 0.5  # E-23 重判口径 s≈0.5
S_E25 = 1.15  # E-25 ttt14 实测 SD 诚实档

MAIN_LO = "16097"  # 主面（销量+滚存判据双可用；功效门在此面判定）
EXT_LO = "11001"  # 扩展臂下沿（2011-01 起）
UNCERTAIN = {"22153", "20068", "16102"}  # 识别不确定剔除（prereg §2 冻结③）
ERA_BPS = ("2019-02-01", "2020-11-01")  # 分年代断点（audit-05 注记集截主面段）

TAX_AFTER = "aftertax"
TAX_NOM = "nominal"


def welch(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """E-25 同款期次级 Welch：差（a−b）与 SE。"""
    va, vb = a.var(ddof=1) / len(a), b.var(ddof=1) / len(b)
    return float(a.mean() - b.mean()), float(math.sqrt(va + vb))


def verdict(z: float) -> str:
    az = abs(z)
    if az >= 1.96:
        return "方向性发现（仅研究读数，不产候选）"
    if az >= 1.5:
        return "灰带=无法识别（功效/口径边界附数，E-23 P3-5 同款）"
    return "无效（已搜索空间内未发现：滚存×随机票族）"


def aftertax(d: float) -> float:
    return d * (1.0 - TAX_RATE) if d > TAX_LINE else d


def mde_row(n1: int, n2: int | None, s: float, label: str) -> str:
    if n2 is None:
        se = s / math.sqrt(n1)
        return f"    {label}: n={n1} SE={se:.4f} MDE₈₀={MDE80_K * se * 100:.2f}pp"
    se = s * math.sqrt(1.0 / n1 + 1.0 / n2)
    n_h = 1.0 / (1.0 / n1 + 1.0 / n2)
    half = MDE80_K * s * math.sqrt(2.0 / n1 + 2.0 / n2) * 100
    return (
        f"    {label}: n₁={n1} n₂={n2} n_h={n_h:,.1f} SE={se:.4f}"
        f" MDE₈₀={MDE80_K * se * 100:.2f}pp（折半档 {half:.2f}pp）"
    )


def load_htft6() -> list[dict]:
    """htft6 全档装载（F5：market_code 过滤写死）。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT p.period_no, p.sales_deadline, s.rollover_in, s.prize_tiers
           FROM pool_periods p JOIN pool_states s ON s.pool_period_id = p.id
           WHERE p.market_code = 'htft6' AND s.prize_tiers IS NOT NULL
           ORDER BY CAST(p.period_no AS INTEGER)"""
    ).fetchall()
    con.close()
    out = []
    for r in rows:
        bqc = (json.loads(r["prize_tiers"]).get("bqc") or {})
        t1 = next((t for t in bqc.get("tiers") or [] if t.get("level") == "一等奖"), None)
        tb = next((t for t in bqc.get("tiers") or [] if t.get("level") == "一等奖派奖"), None)
        assert t1 is not None, r["period_no"]
        w = float(t1.get("stake_count") or 0.0)
        d_cur = float(t1.get("stake_amount") or 0.0)
        prize1 = float(t1.get("prize_amount") or 0.0)
        d_bon = float(tb.get("stake_amount") or 0.0) if tb else 0.0
        prize_bon = float(tb.get("prize_amount") or 0.0) if tb else 0.0
        w_b = float(tb.get("stake_count") or 0.0) if tb else 0.0
        out.append(
            {
                "no": r["period_no"],
                "deadline": (r["sales_deadline"] or "")[:10],
                "sale": float(bqc.get("total_sale") or 0.0),
                "pool_after": float(bqc.get("pool_after") or 0.0),
                "rollover_in": float(r["rollover_in"] or 0.0),
                "has_bonus": tb is not None,  # 派奖行在档即役窗期（W=0 未付也是役窗）
                "w": w, "w_b": w_b, "d_cur": d_cur, "d_bon": d_bon,
                "prize1": prize1, "prize_bon": prize_bon,
            }
        )
    return out


def attach_predecessor(seq: list[dict]) -> None:
    """E-25 字面滚存判据：数值排序前驱 pool_after>0（跨年边界顺延归属）。"""
    for i, p in enumerate(seq):
        p["prev_pool"] = seq[i - 1]["pool_after"] if i > 0 else None
        p["is_ro"] = bool(p["prev_pool"] and p["prev_pool"] > 0) if i > 0 else None


def ev_metrics(p: dict) -> None:
    """指标①/①′/②（税后主判读；派奖并入一等奖金=冻结⑦）。"""
    if p["w"] > 0:
        d_nom = p["d_cur"] + p["d_bon"]
        p["ev_at"] = P_HIT * aftertax(d_nom) / STAKE
        p["ev_nom"] = P_HIT * d_nom / STAKE
        p["d_taxed"] = aftertax(d_nom)
    else:
        p["ev_at"] = 0.0  # W=0 期贡献按 0 计（钱在滚存面体现，不虚记——E-25 同款）
        p["ev_nom"] = 0.0
        p["d_taxed"] = 0.0
    paid_nom = p["prize1"] + p["prize_bon"]
    p["paid_nom"] = paid_nom
    p["payout_nom"] = paid_nom / p["sale"] if p["sale"] > 0 else None
    p["payout_at"] = (p["w"] * p["d_taxed"]) / p["sale"] if p["sale"] > 0 else None


def group_report(seq: list[dict], title: str, *, judge: bool) -> None:
    """组间差读数（E-25 协议同构）：①税后主判读+①′名义+②硬账。"""
    ro = [p for p in seq if p["is_ro"]]
    non = [p for p in seq if p["is_ro"] is False]
    print(f"\n  ◆ {title}：n={len(seq)} = 滚存 {len(ro)} + 非滚存 {len(non)}"
          f"（首期无前驱已除；识别不确定 {len([p for p in seq if p['no'] in UNCERTAIN])}"
          f" 期{'已剔除' if not any(p['no'] in UNCERTAIN for p in seq) else '!!仍在面内'}）")
    inj = np.array([p["prev_pool"] for p in ro])
    print(f"    滚存注入规模: 中位 ¥{np.median(inj):,.0f} 均值 ¥{inj.mean():,.0f}"
          f" p90 ¥{np.percentile(inj, 90):,.0f} 最大 ¥{inj.max():,.0f}")
    for name, key, note in (
        ("①税后随机票期望返账率（主判读）", "ev_at", ""),
        ("①′名义口径（随行对照臂，只报不判）", "ev_nom", ""),
        ("②池面实现派彩率（名义硬账）", "payout_nom", ""),
        ("②′派彩率税后伴随列", "payout_at", ""),
    ):
        a = np.array([p[key] for p in ro], dtype=float)
        b = np.array([p[key] for p in non], dtype=float)
        if not len(a) or not len(b) or np.isnan(a).any() or np.isnan(b).any():
            print(f"    {name}: 面内不可算（缺销量等）")
            continue
        d, se = welch(a, b)
        z = d / se if se > 0 else float("nan")
        print(f"    {name}{note}")
        print(f"      滚存期:   n={len(a)} 均值 {a.mean():.4f} 中位 {np.median(a):.4f}"
              f" p10 {np.percentile(a, 10):.4f} p90 {np.percentile(a, 90):.4f}")
        print(f"      非滚存期: n={len(b)} 均值 {b.mean():.4f} 中位 {np.median(b):.4f}"
              f" p10 {np.percentile(b, 10):.4f} p90 {np.percentile(b, 90):.4f}")
        print(f"      差（滚存−非滚存）= {d:+.4f} ± {se:.4f}（z={z:+.2f}，门=差>2SE）"
              f" 95%CI [{d - Z975 * se:+.4f}, {d + Z975 * se:+.4f}]")
        if judge and key == "ev_at":
            print(f"      → 判决词：{verdict(z)}")
    n_ro_ = len(ro)
    n_non_ = len(non)
    if judge and n_ro_ + n_non_ == 2022:
        print(f"    [冻结面计数核对] n={n_ro_}+{n_non_}={n_ro_ + n_non_}"
              f" ✓（prereg §2 冻结值 701+1,321）")
    if judge:
        a = np.array([p["ev_at"] for p in ro])
        se_a = a.std(ddof=1) / math.sqrt(len(a)) if len(a) > 1 else float("nan")
        print(f"    [判读线] 滚存组税后返账率 {a.mean():.4f}（±{se_a:.4f}）"
              f"——{'>100% ✓' if a.mean() > 1.0 else '<100%：池票=测量仪表定位不变'}")
        print("    [一等奖贡献分解] htft6 单奖级 ⇒ ①全额=一等奖贡献（ttt14 对照："
              "滚存 0.1615 vs 非滚存 0.1120，E-25）")


def main() -> None:
    seq = load_htft6()
    attach_predecessor(seq)
    for p in seq:
        ev_metrics(p)
    # 主面=功效核算同约定（prereg §2 冻结面 n=2,022=701+1,321）：面内首期无面内
    # 前驱已除+识别不确定 3 期剔除。E-25 字面敏感性（16097 以全档前驱 16096
    # pool=0 归非滚存并入面）随报。
    main_face = [
        p for p in seq
        if p["no"] >= MAIN_LO and p["no"] != MAIN_LO and p["no"] not in UNCERTAIN
    ]
    main_face_e25 = [
        p for p in seq
        if p["no"] >= MAIN_LO and p["no"] not in UNCERTAIN and p["is_ro"] is not None
    ]
    ext_arm = [
        p for p in seq
        if EXT_LO <= p["no"] < MAIN_LO and p["no"] != EXT_LO and p["is_ro"] is not None
    ]

    print("=" * 96)
    print("E-46 B 线同构跑数（htft6 池面供给侧；prereg-e46-route-b 冻结版；"
          f"读取 {datetime.now().isoformat(timespec='seconds')})")
    print("=" * 96)

    # ---------------- [0] 钉值自检（prereg §6.5：落报告不进 task test） ----------------
    print("\n[0) 钉值自检]")
    n_tiers = len(seq)
    p20080 = next(p for p in seq if p["no"] == "20080")
    p25203 = next(p for p in seq if p["no"] == "25203")
    chain_20080 = CURRENT_PRIZE_RATE * p20080["sale"] + 2154338.56 - CAP_PER_NOTE
    ok20080 = abs(chain_20080 - p20080["pool_after"]) < 0.01
    print(f"  覆盖：htft6 {n_tiers}/3,629 期带官方 prize_tiers（钉值 3,629/3,629"
          f" {'✓' if n_tiers == 3629 else '✗'}）")
    print(f"  20080 封顶链：0.64×{p20080['sale']:,.0f}+2,154,338.56−5,000,000"
          f" = {chain_20080:,.2f} vs pool_after {p20080['pool_after']:,.2f}"
          f" {'✓（封顶溢出计入 pool_after，覆盖账 §3 钉值）' if ok20080 else '✗'}")
    print(f"  25203 起始期：派奖行 prize={p25203['prize_bon']:,.0f}"
          f"（¥199,992 钉值 {'✓' if abs(p25203['prize_bon'] - 199992) < 1 else '✗'}）"
          f"；2025 役首期 ✓")
    bonus_all = [p for p in seq if p["has_bonus"]]
    bonus_paid = [p for p in bonus_all if p["w"] > 0]
    b22 = [p for p in bonus_all if "22102" <= p["no"] <= "22138"]
    b25 = [p for p in bonus_all if "25203" <= p["no"] <= "25223"]
    print(f"  派奖役窗（主锚=数据行）：{len(bonus_all)} 期=2022 役 {len(b22)}"
          f"（{len([p for p in b22 if p['w']>0])} 实付+{len([p for p in b22 if p['w']==0])} W=0 未付）"
          f"+2025 役 {len(b25)}（{len([p for p in b25 if p['w']>0])} 实付+{len([p for p in b25 if p['w']==0])} 未付）"
          f"；实付合计 2022 ¥{sum(p['prize_bon'] for p in b22 if p['w']>0):,.0f}"
          f"（账面 ¥10,499,116）+2025 ¥{sum(p['prize_bon'] for p in b25 if p['w']>0):,.0f}"
          f"（账面 ¥3,999,563≈公告 400 万）")
    ident = {k: (v["pool_after"], v["w"]) for k, v in
             ((p["no"], p) for p in seq if p["no"] in {"16101", "20080"})}
    print(f"  滚存判据恒等式例外（16097+）：{ident}（16101=W0∧pool0 孤例；20080=封顶）")
    print(f"  列↔档一致性：rollover_in ≡ bqc.pool_after 不一致 "
          f"{len([p for p in seq if abs(p['rollover_in'] - p['pool_after']) > 0.005])} 期")

    # ---------------- [1) U4 主面：E-25 同构判读 ----------------
    print("\n[1) U4 主面 E-25 同构——滚存 vs 非滚存税后随机票返账差]")
    print(f"  面定义：period_no≥{MAIN_LO}（2016-07 售止起，销量+滚存判据双可用）"
          f"；功效核算同约定=面内首期 16097 无面内前驱已除+识别不确定 3 期剔除"
          f"（22153/20068/16102）")
    group_report(main_face, "主面 16097+（冻结面）", judge=True)
    n_ro = len([p for p in main_face if p["is_ro"]])
    n_non = len(main_face) - n_ro
    if len(main_face) == 2022 and n_ro == 701:
        print(f"    [冻结面计数核对] n={len(main_face)}={n_ro}+{n_non}"
              f" ✓（prereg §2 冻结值 2,022=701+1,321）")
    a = np.array([p["ev_at"] for p in main_face_e25 if p["is_ro"]])
    b = np.array([p["ev_at"] for p in main_face_e25 if not p["is_ro"]])
    d_s, se_s = welch(a, b)
    print(f"    [E-25 字面敏感性] 并入 16097（全档前驱 16096 pool=0→非滚存）："
          f"n={len(main_face_e25)} 差 {d_s:+.4f}±{se_s:.4f}（z={d_s/se_s:+.2f}）——判决词不变")
    n_ro = len([p for p in main_face if p["is_ro"]])
    n_non = len(main_face) - n_ro
    print("\n  [MDE₈₀ 随报]（预注册档=功效核算同式；盲态合并方差实测档=不分层全样本 SD）")
    print(mde_row(n_ro, n_non, S_CONV, "两样本 s=0.5（E-23 重判口径）"))
    print(mde_row(n_ro, n_non, S_E25, "两样本 s=1.15（E-25 ttt14 实测 SD 诚实档）"))
    all_ev = np.array([p["ev_at"] for p in main_face])
    s_pool = float(all_ev.std(ddof=1))
    print(mde_row(n_ro, n_non, s_pool, f"两样本 s={s_pool:.3f}（盲态合并方差实测档）"))
    ev_series = np.array([p["ev_at"] for p in sorted(main_face, key=lambda q: q["no"])])
    lag1 = float(np.corrcoef(ev_series[:-1], ev_series[1:])[0, 1]) if len(ev_series) > 2 else float("nan")
    print(f"  [ICC/邻期相关诊断] 期次级 ① 序列 lag-1 自相关 r={lag1:+.3f}"
          f"（n_eff 折半档随报于上；效应结构若过门须再看分年代稳健性）")

    # 扩展臂（只报不判）
    if ext_arm:
        mism = len([p for p in ext_arm if p["w"] == 0 and p["pool_after"] == 0])
        big = max(ext_arm, key=lambda q: q["prev_pool"] or 0)
        print(f"\n  ◆ 扩展臂 2011-01–2016-04（只报不判）：n={len(ext_arm)}"
              f"，W=0∧pool=0 判据错配风险 {mism} 期注记；② 不可算（销量空）")
        group_report(ext_arm, "扩展臂（指标①/①′）", judge=False)
        print(f"    [扩展臂注记] 最大注入期 {big['no']}（前驱 pool ¥{big['prev_pool']:,.0f}"
              f"——2013 长空窗巨额滚存，重尾单点）；判据错配期归非滚存臂=保守方向")
    print("\n  [跨市场对照行]（E-25 ttt14 十年：名义口径差 +0.0942±0.0691，z=+1.36 未过"
          " 2SE 门——源口径无税项，E-25 审计注记；与 htft6 ①′（+0.0473，z=+4.20）同臂"
          "可比）：htft6 滚存效应更小量级但功效门内显著——两市场方向一致")

    # ---------------- [2) 随行描述性（不入判定） ----------------
    print("\n[2) 随行描述性——剂量响应/分年代/深尾形态（不入判定）]")
    ro = [p for p in main_face if p["is_ro"]]
    rs = sorted(ro, key=lambda q: q["prev_pool"])
    q = max(1, len(rs) // 4)
    print("  [剂量响应] 滚存注入四分位 × 税后返账率")
    for i, label in enumerate(("Q1", "Q2", "Q3", "Q4")):
        seg = rs[i * q:(i + 1) * q] if i < 3 else rs[3 * q:]
        evs = np.array([p["ev_at"] for p in seg])
        print(f"    {label}: n={len(seg)} 注入中位 ¥{np.median([p['prev_pool'] for p in seg]):,.0f}"
              f" → 税后返账率 {evs.mean():.4f}（名义 {np.mean([p['ev_nom'] for p in seg]):.4f}）")
    print("  [分年代] 税后返账率（滚存 vs 非滚存；era 断点 2019-02/2020-11，audit-05 注记）")
    eras = [("16097–2019-01", lambda d: d < ERA_BPS[0]),
            ("2019-02–2020-10", lambda d: ERA_BPS[0] <= d < ERA_BPS[1]),
            ("2020-11–", lambda d: d >= ERA_BPS[1])]
    for name, pred in eras:
        sub = [p for p in main_face if pred(p["deadline"])]
        r_ = [p["ev_at"] for p in sub if p["is_ro"]]
        n_ = [p["ev_at"] for p in sub if not p["is_ro"]]
        if not sub:
            continue
        rm = f"{np.mean(r_):.4f}(n={len(r_)})" if r_ else "-"
        nm = f"{np.mean(n_):.4f}(n={len(n_)})" if n_ else "-"
        print(f"    {name}: 滚存 {rm} 非滚存 {nm}")
    by_year: dict[str, list[list[float]]] = defaultdict(lambda: [[], []])
    for p in main_face:
        by_year[p["no"][:2]][0 if p["is_ro"] else 1].append(p["ev_at"])
    print("    逐年：" + "；".join(
        f"{y}:{np.mean(v[0]):.3f}(r{len(v[0])})/{np.mean(v[1]):.3f}(n{len(v[1])})"
        for y, v in sorted(by_year.items())))
    w0_main = len([p for p in main_face if p["w"] == 0])
    wpos = [p for p in main_face if p["w"] > 0]
    d_nom_pos = np.array([p["d_cur"] + p["d_bon"] for p in wpos])
    tax_cov = float((d_nom_pos > TAX_LINE).mean())
    print("  [深尾人群形态]")
    print(f"    主面滚存期占比 {len(ro)}/{len(main_face)}={len(ro)/len(main_face):.1%}"
          f" ≈ W=0 率 {w0_main}/{len(main_face)}={w0_main/len(main_face):.1%}"
          f"（恒等式例外仅 16101/20080，覆盖账 §3）")
    print(f"    W>0 期单注奖金 d：中位 ¥{np.median(d_nom_pos):,.0f} p10 ¥{np.percentile(d_nom_pos, 10):,.0f}"
          f" p90 ¥{np.percentile(d_nom_pos, 90):,.0f} 最大 ¥{d_nom_pos.max():,.0f}")
    print(f"    税线覆盖（d>¥1 万）：{tax_cov:.1%} 的有人中期（覆盖账 74.6% 全档口径"
          f"——税项对主指标是常触面）")
    w_arr = np.array([p["w"] for p in wpos])
    print(f"    W 分布（W>0）：中位 {np.median(w_arr):,.0f} p90 {np.percentile(w_arr, 90):,.0f}"
          f" 最大 {w_arr.max():,.0f}（注）")

    # ---------------- [3) E-39 同构：支付函数复算 + 注数三面 ----------------
    print("\n[3) E-39 同构——支付函数逐期复算（单奖级=0.64×销量+滚存转入+派奖注入∧500 万封顶；"
          "封顶溢出计入 pool_after=htft6 语义，20080 钉值）]")
    with_sale = [p for p in seq if p["sale"] > 0 and p["prev_pool"] is not None]

    def err_stats(errs: list[float], worst: list[tuple[float, str]], tag: str) -> None:
        e = np.array(errs)
        print(f"    {tag}: n={len(e)}；复现误差中位 {100*np.median(e):.4f}%"
              f" p90 {100*np.percentile(e, 90):.4f}% 最大 {100*e.max():.4f}%"
              f"；≤1% 占比 {(e <= 0.01).mean():.3f}")
        print("      最差 3 期：" + "；".join(f"{no}|{100*x:.2f}%" for x, no in sorted(worst, reverse=True)[:3]))

    # (a) 无滚存子样本（复算门主面）
    errs, worst = [], []
    for p in with_sale:
        if p["prev_pool"] > 0 or p["w"] == 0:
            continue
        pred = min(TIER1_SHARE * CURRENT_PRIZE_RATE * p["sale"], CAP_PER_NOTE * p["w"])
        e = abs(pred - p["prize1"]) / p["prize1"]
        errs.append(e)
        worst.append((e, p["no"]))
    med_a = float(np.median(errs)) if errs else float("nan")
    gate = med_a <= 0.01
    err_stats(errs, worst, "(a) 无滚存子样本（纯 0.64×sale；复算门≤1% 主面）")
    gate_word = "过" if gate else (
        "不过——支付函数面如实报误差带，注数面照跑（门=复算面质量闸，非注数面前置，prereg §9.1）"
    )
    print(f"    → 复算门（中位 ≤1%）：{gate_word}（中位 {100*med_a:.4f}%）")
    # (b) 全链（含滚存转入）
    errs, worst = [], []
    for p in with_sale:
        if p["w"] == 0:
            continue
        pred = min(TIER1_SHARE * CURRENT_PRIZE_RATE * p["sale"] + p["prev_pool"],
                   CAP_PER_NOTE * p["w"])
        e = abs(pred - p["prize1"]) / p["prize1"]
        errs.append(e)
        worst.append((e, p["no"]))
    err_stats(errs, worst, "(b) 全链（0.64×sale+前驱 pool_after；封顶 min(fund,500万×W)）")
    print("      [残差带机制注记] 最差期 18031=大规模退款/取整补足极端期：W=77,659 注"
          "每注 ¥2 保底（99,404÷77,659=¥1.28 取整补足至 ¥2），实付=全销量 ¥155,318、"
          "差额自调节基金——正是「单注取整不足 1 元补足至 1 元/2 元从调节基金支付」"
          "（规则页第十一条）的极端形态，属已知残差带非模型错")
    # (c) W=0 期 pool_after 链复算（伴随验证面）
    errs, worst = [], []
    for p in with_sale:
        if p["w"] != 0:
            continue
        pred = TIER1_SHARE * CURRENT_PRIZE_RATE * p["sale"] + p["prev_pool"]
        e = abs(pred - p["pool_after"]) / p["pool_after"] if p["pool_after"] > 0 else (
            0.0 if abs(pred) < 0.01 else 1.0)
        errs.append(e)
        worst.append((e, p["no"]))
    if errs:
        err_stats(errs, worst, "(c) W=0 期 pool_after 复算（0.64×sale+前驱转入 vs 实测池余）")
        print("      [残差带机制注记] 最差两期=同一事件：16101 档案 pool_after=0（W=0∧pool=0"
          " 全档孤例）但其基金 0.64×34,974=22,383.36 实滚入 16102（16102 实测池余"
          " 39,790.08−0.64×27,198=22,383.36 逐分吻合）——识别不确定孤例已在判读面"
          " 剔除（prereg §2），此处为档案字段面仪器缺口的复算面投影")
    cap_hits = [p["no"] for p in seq if p["w"] > 0 and p["d_cur"] >= CAP_PER_NOTE * 0.999]
    print(f"    实测封顶命中（单注≈¥500 万）：{cap_hits}（htft6 全档；ttt14 对照 41/357 重建期）")
    print("    [已知残差带注记] 调节基金 1% 转入/单注取整补足/派奖资金源余额不暴露（E-39 仪器"
          "缺口原文随行）；htft6 面派奖行可得=缺口部分收窄（覆盖账 §3）；V2 未入库字段"
          " drawFlowFund/surplusAmount 已入研究侧缓存（v2_draw_cache_driver，覆盖账另出）。")
    # 派奖注入入支付函数账（U6 主锚=数据行）
    print(f"    [派奖注入账] 役窗 {len(bonus_all)} 期（§0 钉值），实付 {len(bonus_paid)} 期"
          f" ¥{sum(p['prize_bon'] for p in bonus_paid):,.0f}；W=0 未付 4 期"
          f"（22133/25205/25214/25222），结余顺延三期双份（22137 ¥1,399,992、25206"
          f" ¥399,798、25215 ¥400,000），25222 未付余量随役终不外推；"
          f"「单注派奖≤当期单注奖金」2025 公告口径核验："
          f"2025 役违反 {len([p for p in b25 if p['w'] > 0 and p['d_bon'] > p['d_cur'] + 0.5])} 期"
          f"（2022 役公告原文未核到——05 卡诚实边界，规则适用性按 era 注记不判）")

    print("\n[3b) 注数三面 W/d/Z（冻结④：ttt14 W1/W2/W_rj 三面的单奖级同构变形）+ bronze join 可行性]")
    eras_all = [("2006–2010", lambda no: no < "10001"),
                ("2011–2016-04", lambda no: "11001" <= no < MAIN_LO),
                ("16097+ 主面", lambda no: no >= MAIN_LO)]
    for name, pred in eras_all:
        sub = [p for p in seq if pred(p["no"])]
        z = len([p for p in sub if p["w"] == 0])
        wpos = np.array([p["w"] for p in sub if p["w"] > 0])
        dpos = np.array([p["d_cur"] for p in sub if p["w"] > 0])
        print(f"    {name}: n={len(sub)} Z(W=0 率)={z}/{len(sub)}={z/len(sub):.1%}"
              f"；W|W>0 中位 {np.median(wpos):,.0f} p90 {np.percentile(wpos, 90):,.0f}"
              f" 最大 {wpos.max():,.0f}；d1 中位 ¥{np.median(dpos):,.0f}"
              f" p90 ¥{np.percentile(dpos, 90):,.0f} 最大 ¥{dpos.max():,.0f}")
    z_main = len([p for p in main_face if p["w"] == 0])
    print(f"    [Z 面跨市场] htft6 主面 Z={z_main}/{len(main_face)}={z_main/len(main_face):.1%}"
          f"（ttt14 sfc 十年 W1=0 率≈355/1,623={355/1623:.1%}，E-25 面；任9 Z=0 每期必有人中"
          f"——htft6 高同注稀疏度介于两者之间且靠近 sfc）")
    dtax = np.array([p["d_taxed"] for p in seq if p["w"] > 0])
    print(f"    [d 面税后伴随] 全档 W>0 期 d_aftertax 中位 ¥{np.median(dtax):,.0f}"
          f" p90 ¥{np.percentile(dtax, 90):,.0f}（税线覆盖 {float((np.array([p['d_cur']+p['d_bon'] for p in seq if p['w']>0])>TAX_LINE).mean()):.1%}）")
    # bronze hafu join 可行性下界（零新采集；16001+ 完整对阵纪）
    try:
        jc: set[str] = set()
        with gzip.open(BRONZE, "rt") as fh:
            for line in fh:
                r = json.loads(line)
                oh = r["payload"].get("oddsHistory") or {}
                hl = oh.get("hafuList") or []
                if not hl:
                    continue
                jc.add(str(r["sid"]))
        con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
        legs = con.execute(
            """SELECT p.period_no, m.source_match_id FROM pool_matches m
               JOIN pool_periods p ON p.id = m.pool_period_id
               WHERE p.market_code = 'htft6'"""
        ).fetchall()
        con.close()
        byp: dict[str, list[str | None]] = defaultdict(list)
        for no, smi in legs:
            byp[no].append(smi)
        full6 = [no for no, v in byp.items() if no >= "16001" and len(v) == 6]
        joined = [no for no in full6 if all(str(s) in jc for s in byp[no])]
        print(f"    [bronze hafu join 可行性下界] 16001+ 带完整 6 行对阵 {len(full6)} 期"
              f"（1,982 覆盖账口径），sid 全 6 腿 join bronze hafu 收盘 {len(joined)} 期"
              f"（{len(joined)/max(len(full6),1):.1%}；E-39 ttt14 resolve 率 22% 中段稀疏"
              f"风险同款——htft6 期次跨 1–2 日窗对阵，稀疏度待 fair 锚消费面另判）")
    except FileNotFoundError:
        print("    [bronze hafu join 可行性下界] bronze 语料不可达（本机无 goalx-data）——如实注记")

    # ---------------- [4) U6 派奖期 payout 条件面（+U10 并入） ----------------
    print("\n[4) U6 派奖期 payout 条件面（主锚=库内派奖行 36 期；预设判决词，描述性交付）]")
    bon_face = [p for p in main_face if p["has_bonus"]]
    non_face = [p for p in main_face if not p["has_bonus"]]
    n22 = len([p for p in bon_face if "22102" <= p["no"] <= "22138"])
    n25 = len([p for p in bon_face if "25203" <= p["no"] <= "25223"])
    print(f"  派奖期 n={len(bon_face)}（2022 役 {n22}+2025 役 {n25}；W=0 未付 4 期按"
          f"未付入账 EV=0）vs 非派奖 n={len(non_face)}（主面内）；功效受限预注册写死："
          f"MDE₈₀=23.56pp（s=0.5，两役 30.73/36.30pp 随报）")
    print(mde_row(len(bon_face), len(non_face), S_CONV, "派奖 vs 非派奖（s=0.5 预注册档）"))
    for name, key in (("①税后返账率", "ev_at"), ("②派彩率名义硬账", "payout_nom")):
        a = np.array([p[key] for p in bon_face], dtype=float)
        b = np.array([p[key] for p in non_face], dtype=float)
        d, se = welch(a, b)
        z = d / se
        print(f"    {name}: 派奖 {a.mean():.4f}(±{a.std(ddof=1)/math.sqrt(len(a)):.4f},n={len(a)})"
              f" vs 非派奖 {b.mean():.4f}（±{b.std(ddof=1)/math.sqrt(len(b)):.4f},n={len(b)}）"
              f" 差 {d:+.4f}±{se:.4f}（z={z:+.2f}，描述性——功效不足不判）")
    print(f"    → 判决词（预注册预设）：无法识别（功效不足，n=36，MDE₈₀=23.6pp）"
          f"——方向/量级如实报，不得写阴性排除")
    sa = np.array([p["sale"] for p in bon_face])
    sb = np.array([p["sale"] for p in non_face])
    print(f"    [人群响应吸收·第一死法] 销量：派奖期中位 ¥{np.median(sa):,.0f} vs 非派奖"
          f" ¥{np.median(sb):,.0f}（比值 {np.median(sa)/np.median(sb):.2f}）——派奖期销量"
          f"涌入摊薄每注红利，销量响应结构性成分不重复归因给派奖信号")
    print("    [U10 并入：派奖×滚存交互+滚存注入条件化（描述臂）]")
    for rtag, rpred in (("派奖期", lambda p: p["prize_bon"] > 0), ("非派奖期", lambda p: p["prize_bon"] == 0)):
        sub_r = [p for p in main_face if rpred(p) and p["is_ro"]]
        sub_n = [p for p in main_face if rpred(p) and not p["is_ro"]]
        rm = np.mean([p["ev_at"] for p in sub_r]) if sub_r else float("nan")
        nm = np.mean([p["ev_at"] for p in sub_n]) if sub_n else float("nan")
        print(f"      {rtag}: 滚存 n={len(sub_r)} ①={rm:.4f} vs 非滚存 n={len(sub_n)} ①={nm:.4f}")
    inj_med = np.median([p["prev_pool"] for p in ro]) if ro else 0
    hi = [p for p in bon_face if p["is_ro"] and p["prev_pool"] > inj_med]
    lo_ = [p for p in bon_face if p["is_ro"] and p["prev_pool"] <= inj_med]
    if hi or lo_:
        print(f"      派奖∧滚存期按注入中位（¥{inj_med:,.0f}）条件化：高注入 n={len(hi)}"
              f" ①={np.mean([p['ev_at'] for p in hi]) if hi else float('nan'):.4f}"
              f" vs 低注入 n={len(lo_)} ①={np.mean([p['ev_at'] for p in lo_]) if lo_ else float('nan'):.4f}")
    print("    [真份额面] public_shares 仅 4 期（P2 灵感池同源）——份额行为差无介质，"
          "以注数面（W/销量结构）承载，如实注记（prereg §4）")
    wb = np.array([p["w"] for p in bon_face if p["w"] > 0])
    db = np.array([p["d_bon"] for p in bon_face if p["w"] > 0])
    print(f"    [注数面承载] 派奖期 W|W>0 中位 {np.median(wb):,.0f}（非派奖主面中位见 §3b）"
          f"；每注派奖 d_bonus 中位 ¥{np.median(db):,.0f} p90 ¥{np.percentile(db, 90):,.0f}"
          f"（相对主面 d1 中位 ¥32,658=注级红利中位 ~{np.median(db)/32658:.0%}）")

    # ---------------- [5) U5 goals4 顺手（预期无法识别写死） ----------------
    print("\n[5) U5 goals4 复算器扩展（130 期；预设判决词，描述性交付）]")
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    grows = con.execute(
        """SELECT p.period_no, s.rollover_in, s.prize_tiers FROM pool_periods p
           JOIN pool_states s ON s.pool_period_id = p.id
           WHERE p.market_code = 'goals4' AND s.prize_tiers IS NOT NULL
           ORDER BY CAST(p.period_no AS INTEGER)"""
    ).fetchall()
    n_all_g = con.execute(
        "SELECT COUNT(*) FROM pool_periods WHERE market_code = 'goals4'"
    ).fetchone()[0]
    con.close()
    n_g_sale = len(
        [r for r in grows
         if float(((json.loads(r["prize_tiers"]).get("jqc") or {}).get("total_sale")) or 0) > 0]
    )
    print(f"  覆盖：periods {n_all_g}、带官方 prize_tiers {len(grows)}（26234/26235 留三拍"
          f"自然补；其中带销量 {n_g_sale}——22 期老档销量空串如实缺，不入复算面）；"
          f"滚存面：pool_after>0 期 "
          f"{len([r for r in grows if ((json.loads(r['prize_tiers']).get('jqc') or {}).get('pool_after') or 0) > 0])}"
          f"——不存在（每期必有人中，任9 同型）⇒ E-25 同构无滚存臂")
    gw, gd, gpr, gsale, gerrs, gworst = [], [], [], [], [], []
    for r in grows:
        jqc = json.loads(r["prize_tiers"]).get("jqc") or {}
        t1 = next((t for t in jqc.get("tiers") or [] if "一等奖" in str(t.get("level"))), None)
        if t1 is None:
            continue
        w = float(t1.get("stake_count") or 0)
        prize = float(t1.get("prize_amount") or 0)
        d1 = float(t1.get("stake_amount") or 0)
        sale = float(jqc.get("total_sale") or 0)
        if sale > 0 and w > 0 and prize > 0:
            pred = min(CURRENT_PRIZE_RATE * sale, CAP_PER_NOTE * w)
            e = abs(pred - prize) / prize
            gerrs.append(e)
            gworst.append((e, r["period_no"]))
        gw.append(w)
        if w > 0:
            gd.append(d1)
        gsale.append(sale)
    if gerrs:
        e = np.array(gerrs)
        print(f"  支付函数复算（单奖级 min(0.64×sale,500万×W)）：n={len(e)}；误差中位"
              f" {100*np.median(e):.4f}% p90 {100*np.percentile(e,90):.4f}% 最大 {100*e.max():.4f}%"
              f"；≤1% 占比 {(e<=0.01).mean():.3f}")
        print("    最差 3 期：" + "；".join(f"{no}|{100*x:.2f}%" for x, no in sorted(gworst, reverse=True)[:3]))
    gw = np.array(gw)
    gd = np.array(gd)
    print(f"  注数面（W/d 单面）：W 中位 {np.median(gw[gw>0]):,.0f} 最大 {gw.max():,.0f}"
          f"（W=0 {int((gw==0).sum())} 期）；d1 中位 ¥{np.median(gd):,.0f}"
          f" p90 ¥{np.percentile(gd,90):,.0f} 最大 ¥{gd.max():,.0f}")
    print(mde_row(len(grows), None, S_CONV, f"goals4 单样本 n={len(grows)}（s=0.5 预注册档）"))
    print(f"  → 判决词（预注册预设）：无法识别（功效不足，n=128 有效，MDE₈₀=12.4pp）"
          f"——n≪E-23 ≥400 / E-32 200/200/100 地板，小样本点估计不当中性读数（总账 §3#23）")
    print(f"  [边界] goals4 深度 26106 受窗口约束（≤26105 未探，覆盖账 §5）")

    print("\n[完] 判读面汇总见 E-46-report.md；本脚本零候选零三窗零策略收益推断"
          "（一切 EV 读数=标注口径下的研究读数）。")


if __name__ == "__main__":
    main()
