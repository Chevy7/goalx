#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E-60 滚存补贴结构边（feature-mining 票 27）——冻结协议单次历史回放。

唯一行为规格=docs/plans/feature-mining-20261115/research/27-osc-program-prereg.md
E-60 段（2026-11-15 冻结）：「假设：滚存轮奖池=新注+滚存金；若滚存/新增注金比
>抽水率⇒平均注 EV>0（补贴数学），高于平均的预测者严格为正。检验：十年池面
历史逐轮算（滚存比/实际回报分布/含封顶溢出口径 poolBalanceAfterDraw 先例）；
主统计量=滚存轮平均注 ROI 的 Bootstrap CI vs 0 与 vs 抽水线；供给门=滚存轮
n≥30。判决词两向：CI 下界>抽水线⇒「结构性补贴候选」转池面验证票；否则
「补贴不足以越抽水」归档留门（重开=池面结构变化）。」

冻结口径（票 27 覆盖账段 §1-§2，先于主统计量读数定版）：

- **到账口径滚存识别**（含封顶溢出红线）：期 t 滚存到账
  ``R_in(t) = p1(t) + tl_T1(t) − 0.448×S(t)``（clip ≥0；htft6 单奖级
  ``R_in = p1 + pool_after − 0.64×S``）。由本期自身档案推出奖池恒等式
  ``奖池=新注+滚存金`` 的滚存项——封顶溢出（ttt14 18121→18122 ¥966 万
  先例：poolBalanceAfterDraw 端点记 0，E-39）与年缝断链（19180→20001
  ¥17.35M 未入 2020 池）均自动按实到账处理；W2=0 双滚期从 pool_after
  剥离 0.192×S 的二等奖份（17087 型，30% 缺口=0.192/0.64）。
- **滚存轮判据** ``R_in ≥ ¥10,000``：crumb/真滚存经验间隙内
  （sfc：crumbs 全部 <¥10k，真滚存最小 ¥144,658；htft6：crumbs 最大
  ¥9,673，真滚存最小 ¥10,025）——找零（W×⌊fund/W⌋ 取整残渣）不入滚存面。
- **抽水线** = 0.36（池面当期奖金率 0.64 的补；五玩法支付线在账：
  sfc 一等 0.448/二等 0.192、rj/jqc/bqc 0.64——E-39/E-46 支付函数复算门
  钉值，中位误差 ≤0.0047%；总账 §1「池面 35% 彩池抽水（返奖率 65%）」
  为名义口径注记）。净 ROI 量纲下抽水线 = −0.36。
- **税项**（总账 §3#1 口径纪律：池面要税后）：单注奖级合并（当期+派奖，
  E-46 冻结⑦）后 >¥10,000 全额 20%（E-31 偶然所得税线）。主统计量=税后；
  名义随行只报不判。
- **面**：ttt14-sfc（14场两级，17001–26163 带奖级全档、销量全可用）+
  htft6-bqc（6场半全场单奖级，销量可用面 16097+）；rj（任9）/jqc（进球4）
  pool_after≡0 无滚存臂（覆盖账面）。供给门=滚存轮 n≥30 逐面判。
- **Bootstrap**：期层次非参数重抽样，B=10,000、seed=20261115、
  percentile 95% CI；主统计量=滚存轮平均注 ROI（逐轮 ROI 的未加权均值，
  每轮=该期全体注的平均回报）。

纪律：主库只读（mode=ro&immutable=1 URI）；一读不回头——主统计量与判决
在本面单次产出；零策略收益推断（一切 EV=研究读数；E-22 修正口径随行：
禁任何「池面转正」表述）。

用法（仓库根）：
    uv run --no-sync python \\
        docs/plans/feature-mining-20261115/research/27-e60-rollover/e60_rollover.py \\
        [主库 goalx.db 路径] > .../reports/27-e60-raw-output.txt
    --gate：仅跑钉值自检（GOLD 常数回归，供 CI/测试面）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[5]
DB = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else str(
    REPO / "data" / "goalx.db"
)
GATE = "--gate" in sys.argv

# —— 冻结常数（改动即冻结面漂移，必须过人裁） ——
T1_RATE = 0.448  # sfc 一等奖当期奖金=销量 44.8%（E-39 复算门）
T2_RATE = 0.192  # sfc 二等奖当期奖金=销量 19.2%（E-39 中位误差 0.0045%）
POOL_RATE = 0.64  # 单奖级玩法当期奖金=销量 64%（E-39/E-46，调节基金 1% 不暴露）
RAKE = 1.0 - POOL_RATE  # 抽水线 0.36（名义线，非净 ROI 量纲）
CAP_PER_NOTE = 5_000_000.0  # 单注封顶 ¥500 万（sfc 一等/单奖级全覆盖）
TAX_LINE = 10_000.0  # E-31 偶然所得税线：单注合并奖金 >¥1 万 → 全额 20%
TAX_RATE = 0.20
CRUMB_THRESHOLD = 10_000.0  # 滚存轮判据（crumb/真滚存间隙内，见模块 docstring）
B_BOOTSTRAP = 10_000
SEED = 20261115
SUPPLY_GATE_N = 30  # prereg 供给门：滚存轮 n≥30
Z975 = 1.959963985

# E-46 冻结 htft6 面（对照口径；本票到账口径的 reconciliation 面）
E46_HTFT6_FACE = ("16097", {"22153", "20068", "16102"}, 2022, 701, 1321)
E46_CAP_OVERFLOW_PIN = 9_654_537.26  # 18121→18122 封顶溢出到账（¥966 万先例，到账口径首读值）
E25_RAW_ROLLOVER_N = 355  # E-25 裸口径（前驱 pool_after>0）滚存期数


def aftertax(amount: float) -> float:
    """E-31/E-46 口径：>¥1 万全额 20%。"""
    return amount * (1.0 - TAX_RATE) if amount > TAX_LINE else amount


def verdict_line(ci_lo: float, line: float) -> bool:
    """判决线：CI 下界>抽水线（净 ROI 量纲 line=−RAKE）。"""
    return ci_lo > line


def boot_ci(values: np.ndarray, *, b: int = B_BOOTSTRAP, seed: int = SEED) -> tuple[float, float, float]:
    """期层次非参数 Bootstrap：均值与 percentile 95% CI（固定种子可复算）。"""
    mean = float(values.mean())
    if len(values) < 2:
        return mean, mean, mean
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(values), size=(b, len(values)))
    means = values[idx].mean(axis=1)
    return mean, float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def boot_ci_weighted(
    payouts: np.ndarray, sales: np.ndarray, *, b: int = B_BOOTSTRAP, seed: int = SEED
) -> tuple[float, float, float]:
    """按注加权伴随臂（只报不判，F1 更正批）：随机票=全体滚存轮销量中抽一注。

    加权均值=Σ派彩/Σ销量−1；Bootstrap 同种子同重抽指标矩阵（与轮单元臂
    逐重抽配对，coherent），逐重抽内算合并比值。
    """
    mean = float(payouts.sum() / sales.sum() - 1.0)
    if len(payouts) < 2:
        return mean, mean, mean
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(payouts), size=(b, len(payouts)))
    stats = payouts[idx].sum(axis=1) / sales[idx].sum(axis=1) - 1.0
    return mean, float(np.percentile(stats, 2.5)), float(np.percentile(stats, 97.5))


def load_face(market: str, face: str) -> list[dict]:
    """一玩法全档装载（market_code 过滤写死；数值序；tiers 按 level 首现去重——
    V2 老 sfc 档内嵌任9 行且偶有重复，非本面奖级不消费）。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        f"""SELECT p.period_no, p.sales_deadline, s.prize_tiers FROM pool_states s
            JOIN pool_periods p ON s.pool_period_id = p.id
            WHERE p.market_code = '{market}' AND s.prize_tiers IS NOT NULL
            ORDER BY CAST(p.period_no AS INTEGER)"""  # noqa: S608 常量拼接
    ).fetchall()
    con.close()
    out: list[dict] = []
    for r in rows:
        blob = json.loads(r["prize_tiers"])
        f = blob.get(face) or {}
        by: dict[str, dict] = {}
        for t in f.get("tiers") or []:
            by.setdefault(str(t.get("level") or ""), t)

        def g(level: str, key: str) -> float:
            return float((by.get(level) or {}).get(key) or 0.0)

        out.append(
            {
                "no": r["period_no"],
                "deadline": (r["sales_deadline"] or "")[:10],
                "sale": float(f.get("total_sale") or 0.0),
                "rec": float(f.get("pool_after") or 0.0),
                "w1": g(face_tier1(market), "stake_count"),
                "d1": g(face_tier1(market), "stake_amount"),
                "p1": g(face_tier1(market), "prize_amount"),
                "w2": g("二等奖", "stake_count"),
                "d2": g("二等奖", "stake_amount"),
                "p2": g("二等奖", "prize_amount"),
                "wb": g("一等奖派奖", "stake_count"),
                "db": g("一等奖派奖", "stake_amount"),
                "pb": g("一等奖派奖", "prize_amount"),
                "has_bon": "一等奖派奖" in by,
            }
        )
    return out


def face_tier1(market: str) -> str:
    """主奖级 level 键（sfc/bqc 档同用「一等奖」；jqc 面不在本分析）。"""
    return "一等奖"


def attach_sfc(rows: list[dict]) -> None:
    """sfc 到账口径：R_in = p1 + tl_T1 − 0.448×S（clip≥0）。

    tl_T1 = pool_after −（W2=0 时 0.192×S 的二等奖滚存份）；W1=0∧rec=0
    档案孤例按 tl=0 计（保守：17097/17132/17171/18080，census 留痕）。
    """
    for p in rows:
        t2_share = T2_RATE * p["sale"] if (p["w2"] == 0 and p["rec"] > 0) else 0.0
        tl_t1 = max(0.0, p["rec"] - t2_share)
        p["R_in"] = max(0.0, p["p1"] + tl_t1 - T1_RATE * p["sale"]) if p["sale"] > 0 else 0.0
        p["is_ro"] = p["sale"] > 0 and p["R_in"] >= CRUMB_THRESHOLD
        p["anomaly_w0_rec0"] = p["w1"] == 0 and p["rec"] == 0


def attach_bqc(rows: list[dict]) -> None:
    """htft6 到账口径（单奖级，档案 pool_after 含封顶溢出=20080 钉值语义）。"""
    for p in rows:
        p["R_in"] = max(0.0, p["p1"] + p["rec"] - POOL_RATE * p["sale"]) if p["sale"] > 0 else 0.0
        p["is_ro"] = p["sale"] > 0 and p["R_in"] >= CRUMB_THRESHOLD


def roi_metrics(p: dict, *, single_tier: bool) -> None:
    """逐轮平均注回报（名义+税后）：平均注=该期全体注，回报=派彩/销量。

    税后按奖级逐级、单注合并（当期+派奖，E-46 冻结⑦）计税。
    """
    if single_tier:
        payout_nom = p["p1"] + p["pb"]
        payout_at = p["w1"] * aftertax(p["d1"] + p["db"])
    else:
        payout_nom = p["p1"] + p["p2"] + p["pb"]
        payout_at = p["w1"] * aftertax(p["d1"] + p["db"]) + p["w2"] * aftertax(p["d2"])
    p["payout_nom"] = payout_nom
    p["payout_at"] = payout_at
    p["roi_nom"] = payout_nom / p["sale"] - 1.0 if p["sale"] > 0 else float("nan")
    p["roi_at"] = payout_at / p["sale"] - 1.0 if p["sale"] > 0 else float("nan")


def fmt_ci(m: float, lo: float, hi: float) -> str:
    return f"{m:+.4f} [{lo:+.4f}, {hi:+.4f}]"


def main() -> None:
    ran_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ledger: dict[str, object] = {"ticket": "fm-27", "experiment": "E-60", "ran_at": ran_at}

    print("=" * 96)
    print("E-60 滚存补贴结构边单次回放（prereg-27 E-60 冻结版；票 27）"
          f" 读取 {ran_at}")
    print("=" * 96)

    sfc_all = load_face("ttt14", "sfc")
    bqc_all = load_face("htft6", "bqc")
    attach_sfc(sfc_all)
    attach_bqc(bqc_all)
    sfc = [p for p in sfc_all if p["sale"] > 0]
    bqc = [p for p in bqc_all if p["sale"] > 0]
    for p in sfc:
        roi_metrics(p, single_tier=False)
    for p in bqc:
        roi_metrics(p, single_tier=True)

    # ---------------- [0] 钉值自检（复现门；GATE 模式即本面） ----------------
    print("\n[0) 钉值自检（支付函数恒等式 + 先例复现 + 覆盖钉值）]")
    # (a) T1 无滚存期：p1 ≈ min(0.448×S, 500万×W1)
    e1 = np.array(
        [
            abs(p["p1"] - min(T1_RATE * p["sale"], CAP_PER_NOTE * p["w1"])) / max(p["p1"], 1.0)
            for p in sfc
            if p["w1"] > 0 and p["R_in"] < CRUMB_THRESHOLD and p["p1"] > 0
        ]
    )
    # (b) T2：p2 ≈ 0.192×S（W2>0 期）
    e2 = np.array(
        [
            abs(p["p2"] - T2_RATE * p["sale"]) / (T2_RATE * p["sale"])
            for p in sfc
            if p["w2"] > 0 and p["sale"] > 0
        ]
    )
    # (c) W1=0∧W2>0 期：pool_after ≈ 0.448×S + R_in（到账口径内检）
    e0 = np.array(
        [
            abs(p["rec"] - (T1_RATE * p["sale"] + p["R_in"])) / max(p["rec"], 1.0)
            for p in sfc
            if p["w1"] == 0 and p["w2"] > 0 and p["rec"] > 0
        ]
    )
    # (d) htft6 无滚存期：p1 ≈ min(0.64×S, 500万×W)
    e3 = np.array(
        [
            abs(p["p1"] - min(POOL_RATE * p["sale"], CAP_PER_NOTE * p["w1"])) / max(p["p1"], 1.0)
            for p in bqc
            if p["w1"] > 0 and p["R_in"] < CRUMB_THRESHOLD and p["p1"] > 0
        ]
    )
    print(f"  (a) sfc T1 无滚存期 p1≈min(0.448S,500万×W1)：n={len(e1)} 中位误差"
          f" {np.median(e1) * 100:.4f}% p90 {np.percentile(e1, 90) * 100:.4f}%")
    print(f"  (b) sfc T2 W2>0 期 p2≈0.192×S：n={len(e2)} 中位 {np.median(e2) * 100:.4f}%"
          f" p90 {np.percentile(e2, 90) * 100:.4f}%")
    print(f"  (c) sfc W1=0∧W2>0 期 pool_after≈0.448S+R_in：n={len(e0)} 中位"
          f" {np.median(e0) * 100:.4f}%（相对误差分母保护 rec≥1 元）")
    print(f"  (d) htft6 无滚存期 p1≈min(0.64S,500万×W)：n={len(e3)} 中位"
          f" {np.median(e3) * 100:.4f}% p90 {np.percentile(e3, 90) * 100:.4f}%")
    # (e) ¥966 万先例复现（18121 溢出到账 → 18122 奖池）
    p18122 = next(p for p in sfc if p["no"] == "18122")
    ok_e66 = abs(p18122["R_in"] - E46_CAP_OVERFLOW_PIN) / E46_CAP_OVERFLOW_PIN < 0.01
    print(f"  (e) 18121→18122 封顶溢出到账 R_in={p18122['R_in']:,.0f}"
          f"（先例 ¥9,654,537 ±1% {'✓' if ok_e66 else '✗'}——poolBalanceAfterDraw"
          " 端点记 0 的封顶溢出口径已含，E-39）")
    # (f) htft6 20080 封顶链（E-46 钉值：0.64S+2,154,338.56−500万≡pool_after）
    p20080 = next(p for p in bqc_all if p["no"] == "20080")
    chain_20080 = POOL_RATE * p20080["sale"] + 2_154_338.56 - CAP_PER_NOTE
    ok_20080 = abs(chain_20080 - p20080["rec"]) < 0.01
    print(f"  (f) htft6 20080 封顶链 0.64×S+2,154,338.56−5,000,000"
          f"={chain_20080:,.2f} vs pool_after {p20080['rec']:,.2f}"
          f" {'✓（溢出计入 pool_after 的 htft6 语义，E-46）' if ok_20080 else '✗'}")
    ledger["gate_identities"] = {
        "t1_n": int(len(e1)), "t1_med": float(np.median(e1)),
        "t2_n": int(len(e2)), "t2_med": float(np.median(e2)),
        "w0_n": int(len(e0)), "w0_med": float(np.median(e0)),
        "bqc_n": int(len(e3)), "bqc_med": float(np.median(e3)),
        "e66_arrival_18122": float(p18122["R_in"]),
        "chain_20080_ok": bool(ok_20080),
    }

    if GATE:
        gold_check(ledger, identity_only=True)
        return

    # ---------------- [1) 覆盖账（供给门） ----------------
    print("\n[1) 覆盖账——四玩法池面供给与滚存轮识别口径 census]")
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    n_periods = dict(
        con.execute(
            "SELECT market_code, COUNT(*) FROM pool_periods GROUP BY market_code"
        ).fetchall()
    )
    con.close()
    rj_pos, rj_amt = rj_face_census()
    jqc_pos, jqc_n = jqc_face_census()
    ro_sfc = [p for p in sfc if p["is_ro"]]
    ro_bqc = [p for p in bqc if p["is_ro"]]
    print(f"  期次档：ttt14 {n_periods.get('ttt14', 0):,} 期（sfc 带奖级 {len(sfc_all):,}、"
          f"销量可用 {len(sfc):,}）；htft6 {n_periods.get('htft6', 0):,} 期"
          f"（带奖级 {len(bqc_all):,}、销量可用 {len(bqc):,}=2016-07 售止起）；"
          f"goals4 {n_periods.get('goals4', 0):,} 期")
    print(f"  无滚存臂玩法（覆盖账面，不入判读）：任9 rj 面 pool_after>0 {rj_pos} 期"
          f"（rj_amounts {rj_amt} 期全查，E-25「任9 每期必有人中」互证）；"
          f"进球4 jqc 面 pool_after>0 {jqc_pos}/{jqc_n} 期")
    print(f"  滚存轮（到账口径 R_in≥¥{CRUMB_THRESHOLD:,.0f}）：sfc {len(ro_sfc)} 轮"
          f"（E-25 裸口径 {E25_RAW_ROLLOVER_N}）+ htft6 {len(ro_bqc)} 轮"
          f"（E-46 rec 口径 {E46_HTFT6_FACE[3]}）")
    for name, face, n in (("sfc", ro_sfc, len(sfc)), ("htft6", ro_bqc, len(bqc))):
        gate_ok = len(face) >= SUPPLY_GATE_N
        print(f"    供给门 {name}：n={len(face)} {'≥' if gate_ok else '<'}30"
              f" {'✓入判读' if gate_ok else '✗无法识别（供给未达）'}")
    # crumb/真滚存间隙证据（判据定版依据）
    for name, face_all in (("sfc", sfc), ("htft6", bqc)):
        pos = np.array([p["R_in"] for p in face_all if p["R_in"] > 0])
        crumbs = pos[pos < CRUMB_THRESHOLD]
        real = pos[pos >= CRUMB_THRESHOLD]
        print(f"    [{name} 判据间隙] crumbs（0<R_in<1万）{len(crumbs)} 个最大"
              f" ¥{crumbs.max():,.0f}；真滚存最小 ¥{real.min():,.0f}"
              f"——阈值 ¥10,000 落在间隙内")
    # 与 E-25/E-46 对照口径的对称差机制 census
    raw_ro = {
        p["no"]
        for i, p in enumerate(sfc)
        if i > 0 and sfc[i - 1]["rec"] > 0
    }
    arrival_ro = {p["no"] for p in ro_sfc}
    only_arrival = sorted(arrival_ro - raw_ro)
    only_raw = sorted(raw_ro - arrival_ro)
    print(f"    [sfc 口径差 vs E-25 裸口径] 仅到账口径 {len(only_arrival)} 轮"
          f"（封顶溢出到账/W1=0∧rec=0 重建/首期前史到账：{only_arrival[:8]}…）；"
          f"仅裸口径 {len(only_raw)} 轮（年缝断链/rec 未实到：{only_raw[:8]}…）")
    bqc_face = [
        p for p in bqc_all
        if p["no"] >= E46_HTFT6_FACE[0] and p["no"] != E46_HTFT6_FACE[0]
        and p["no"] not in E46_HTFT6_FACE[1]
    ]
    raw_ro_h = {
        p["no"]
        for i, p in enumerate(bqc_all)
        if i > 0 and bqc_all[i - 1]["rec"] > 0 and p in bqc_face
    }
    arrival_ro_h = {p["no"] for p in bqc_face if p["is_ro"]}
    delta_h = sorted(raw_ro_h ^ arrival_ro_h)
    print(f"    [htft6 口径差 vs E-46 rec 口径] 对称差 {len(delta_h)} 轮"
          f"（{delta_h[:12]}；含 18031 全对退款特殊期）——reconciliation 注记，"
          "不另开第二判读面")
    w0r0 = [p["no"] for p in sfc_all if p["anomaly_w0_rec0"]]
    print(f"    [sfc 档案孤例] W1=0∧pool_after=0 {len(w0r0)} 期（{w0r0}，"
          "保守按无到账计，census 留痕）")
    w2roll = sum(1 for p in sfc if p["w2"] == 0)
    print(f"    [sfc W2=0 双滚期] {w2roll} 期（pool_after 含 0.192S 二等奖份已剥离）")
    print("    [年缝断链先例] 19180→20001：2019 末 ¥17,348,716 滚存未入 2020 池"
          "（到账口径自动排除该伪滚存轮）")
    ledger["coverage"] = {
        "periods": n_periods,
        "sfc_tiers": len(sfc_all), "sfc_sale": len(sfc),
        "bqc_tiers": len(bqc_all), "bqc_sale": len(bqc),
        "rj_pool_after_pos": rj_pos, "rj_amounts_n": rj_amt,
        "jqc_pool_after_pos": jqc_pos, "jqc_n": jqc_n,
        "rollover_n_sfc": len(ro_sfc), "rollover_n_bqc": len(ro_bqc),
        "supply_gate_sfc": len(ro_sfc) >= SUPPLY_GATE_N,
        "supply_gate_bqc": len(ro_bqc) >= SUPPLY_GATE_N,
        "sfc_only_arrival": only_arrival, "sfc_only_raw": only_raw,
        "bqc_symmetric_delta": delta_h,
        "sfc_w0_rec0_anomalies": w0r0, "sfc_w2roll_periods": w2roll,
    }

    # ---------------- [2) 逐轮补贴数学（滚存比/抽水线对照） ----------------
    print("\n[2) 逐轮补贴数学——滚存比 R/S 对照抽水线 0.36（prereg 假设句）]")
    subsidy: dict[str, object] = {}
    for name, ro in (("sfc", ro_sfc), ("htft6", ro_bqc)):
        rs = np.array([p["R_in"] / p["sale"] for p in ro])
        m, lo, hi = boot_ci(rs)
        over = (rs > RAKE).mean()
        print(f"  ◆ {name}：滚存比 R/S 中位 {np.median(rs):.4f} 均值 {rs.mean():.4f}"
              f" p10 {np.percentile(rs, 10):.4f} p90 {np.percentile(rs, 90):.4f}"
              f" 最大 {rs.max():.4f}")
        print(f"    均值 Bootstrap 95%CI [{lo:.4f}, {hi:.4f}] vs 抽水线 {RAKE:.2f}："
              f"{'CI 下界>线 ✓（逐轮平均补贴越抽水）' if lo > RAKE else 'CI 下界≤线（补贴均值不足以越抽水）'}")
        print(f"    逐轮补贴条件满足率 R/S>0.36：{over:.1%}（{int((rs > RAKE).sum())}/{len(rs)} 轮）"
              f"——ex ante 补贴数学只在满足轮成立（平均注 EV=R/S−0.36>0）")
        subsidy[name] = {
            "n": int(len(rs)), "median": float(np.median(rs)), "mean": float(rs.mean()),
            "p10": float(np.percentile(rs, 10)), "p90": float(np.percentile(rs, 90)),
            "max": float(rs.max()), "ci_lo": lo, "ci_hi": hi,
            "share_over_rake": float(over), "n_over_rake": int((rs > RAKE).sum()),
        }
    ledger["subsidy_math"] = subsidy

    # ---------------- [3) 主统计量：滚存轮平均注 ROI Bootstrap CI ----------------
    print("\n[3) 主统计量——滚存轮平均注 ROI（税后主判读；名义随行）Bootstrap 95%CI"
          f"（B={B_BOOTSTRAP:,} seed={SEED}）")
    results: dict[str, object] = {}
    for name, ro, non in (
        ("sfc", ro_sfc, [p for p in sfc if not p["is_ro"]]),
        ("htft6", ro_bqc, [p for p in bqc if not p["is_ro"]]),
    ):
        vals = np.array([p["roi_at"] for p in ro], dtype=float)
        m, lo, hi = boot_ci(vals)
        vs0 = "CI 上界≤0（排除 EV>0）" if hi <= 0 else (
            "CI 含 0（EV>0 未被识别）" if lo <= 0 <= hi else "CI 下界>0（EV>0）"
        )
        line = -RAKE
        verdict_candidate = verdict_line(lo, line)
        print(f"  ◆ {name} 税后（主判读）：mean {fmt_ci(m, lo, hi)}"
              f"｜vs 0：{vs0}｜vs 抽水线（净 ROI 量纲 {line:+.2f}）："
              f"{'CI 下界>抽水线 ⇒ 结构性补贴候选' if verdict_candidate else 'CI 下界≤抽水线'}")
        results[name] = {
            "n": int(len(vals)), "mean": m, "ci_lo": lo, "ci_hi": hi,
            "excl_zero": bool(lo > 0 or hi < 0),
            "verdict_candidate": bool(verdict_candidate),
        }
        vals_nom = np.array([p["roi_nom"] for p in ro], dtype=float)
        mn, lon, hin = boot_ci(vals_nom)
        print(f"    {name} 名义（随行只报不判）：mean {fmt_ci(mn, lon, hin)}")
        results[f"{name}_nominal"] = {"mean": mn, "ci_lo": lon, "ci_hi": hin}
        # 实际回报分布（prereg「实际回报分布」项）
        vals = np.array([p["roi_at"] for p in ro], dtype=float)
        print(f"    实际回报分布（税后逐轮 ROI）：p10 {np.percentile(vals, 10):+.4f}"
              f" 中位 {np.median(vals):+.4f} p90 {np.percentile(vals, 90):+.4f}"
              f" 最差 {vals.min():+.4f} 最好 {vals.max():+.4f}")
        results[f"{name}_dist"] = {
            "p10": float(np.percentile(vals, 10)), "median": float(np.median(vals)),
            "p90": float(np.percentile(vals, 90)),
            "min": float(vals.min()), "max": float(vals.max()),
        }
        # 非滚存对照（实证抽水线伴随；E-25 ②/E-46 ② 同构列）
        for tag, key in (("税后", "roi_at"), ("名义", "roi_nom")):
            nv = np.array([p[key] for p in non], dtype=float)
            print(f"    非滚存对照（{tag}）：mean {nv.mean():+.4f}"
                  f" 中位 {np.median(nv):+.4f}（n={len(nv)}）")
            results[f"{name}_nonro_{tag}"] = {"mean": float(nv.mean()), "n": int(len(nv))}
    # pooled 伴随面（两玩法滚存轮合并；描述性不另判）
    pooled = np.array([p["roi_at"] for p in ro_sfc + ro_bqc], dtype=float)
    pm, plo, phi = boot_ci(pooled)
    print(f"  ◆ pooled（sfc+htft6 滚存轮合并，描述性伴随）：mean {fmt_ci(pm, plo, phi)}"
          f" vs 0 与 vs −0.36 同式对照（CI 下界{'>' if plo > -RAKE else '≤'}抽水线）")
    results["pooled"] = {"n": int(len(pooled)), "mean": pm, "ci_lo": plo, "ci_hi": phi}

    # 按注加权伴随臂（只报不判；F1 更正批——「平均注 ROI」两读中的字面读法：
    # 随机票从全体滚存轮**销量**中抽取=按注加权；冻结主统计量=轮单元未加权）
    print("  ◆ 按注加权伴随臂（只报不判；随机票=全体滚存轮销量中抽一注）")
    for name, ro, non in (
        ("sfc", ro_sfc, [p for p in sfc if not p["is_ro"]]),
        ("htft6", ro_bqc, [p for p in bqc if not p["is_ro"]]),
    ):
        pay_at = np.array([p["payout_at"] for p in ro], dtype=float)
        pay_nm = np.array([p["payout_nom"] for p in ro], dtype=float)
        sales = np.array([p["sale"] for p in ro], dtype=float)
        wm, wlo, whi = boot_ci_weighted(pay_at, sales)
        wmn, wlon, whin = boot_ci_weighted(pay_nm, sales)
        line = -RAKE
        clear = wlo > line
        med_ro = float(np.median(sales))
        med_non = float(np.median([p["sale"] for p in non]))
        big = sorted(ro, key=lambda q: -q["sale"])[:3]
        big_txt = "；".join(
            f"{q['no']}(S ¥{q['sale']/1e6:,.0f}M ROI {q['roi_at']:+.4f})" for q in big
        )
        print(f"    {name} 税后加权：mean {fmt_ci(wm, wlo, whi)}"
              f"｜vs 抽水线 {line:+.2f}：CI 下界{'>' if clear else '≤'}线"
              f"{'（字面读法下越线）' if clear else ''}；名义加权 {fmt_ci(wmn, wlon, whin)}")
        print(f"      机制：滚存轮销量中位 ¥{med_ro/1e6:,.1f}M vs 非滚存 ¥{med_non/1e6:,.1f}M"
              f"（{med_ro/med_non:.2f}× 涌入）；最大量滚存轮 {big_txt}——"
              "大滚存轮销量涌入且实现回报更好，加权读法向其倾斜")
        results[f"{name}_weighted"] = {
            "mean": wm, "ci_lo": wlo, "ci_hi": whi, "ci_clears_line": bool(clear),
            "nominal_mean": wmn, "nominal_ci_lo": wlon, "nominal_ci_hi": whin,
            "sales_median_ro": med_ro, "sales_median_non": med_non,
            "sales_ratio": med_ro / med_non,
            "top_volume_rounds": [
                {"no": q["no"], "sale": q["sale"], "roi_at": q["roi_at"]} for q in big
            ],
        }

    # ---------------- [4) 判决词（prereg 两向） ----------------
    print("\n[4) 判决词（prereg E-60 两向，逐面+程序级）]")
    overall = False
    for name in ("sfc", "htft6"):
        r = results[name]
        if r["verdict_candidate"]:
            word = "结构性补贴候选——转池面验证票"
            overall = True
        else:
            word = "补贴不足以越抽水——归档留门（重开=池面结构变化）"
        print(f"  {name}（n={r['n']}）：{word}"
              f"（税后平均注 ROI CI [{r['ci_lo']:+.4f}, {r['ci_hi']:+.4f}]"
              f" vs 抽水线 −{RAKE:.2f}；vs 0：{'CI 上界≤0 ⇒ EV>0 被排除' if r['ci_hi'] <= 0 else 'CI 含 0'}）")
    program = (
        "结构性补贴候选（≥1 面过线）——转池面验证票"
        if overall
        else "补贴不足以越抽水——归档留门（重开=池面结构变化）"
    )
    print(f"  程序级：{program}")
    ledger["main_statistic"] = results
    ledger["verdict"] = {
        "sfc": results["sfc"]["verdict_candidate"],
        "htft6": results["htft6"]["verdict_candidate"],
        "program": program, "program_candidate": overall,
    }

    gold_check(ledger, quiet=True)

    out = Path(__file__).resolve().parents[2] / "reports" / "27-e60-machine-ledger.json"
    out.write_text(
        json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"\n[完] 机器账={out}；零策略收益推断（E-22 修正口径随行：禁任何「池面转正」表述）。")


def rj_face_census() -> tuple[int, int]:
    """任9 面 census：rj_amounts/rj 档内 pool_after>0 计数（无滚存臂证据）。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT s.prize_tiers FROM pool_states s
           JOIN pool_periods p ON s.pool_period_id = p.id
           WHERE p.market_code = 'ttt14' AND s.prize_tiers IS NOT NULL"""
    ).fetchall()
    con.close()
    pos = amt = 0
    for r in rows:
        pt = json.loads(r["prize_tiers"])
        ra = pt.get("rj_amounts") or {}
        if ra:
            amt += 1
            if (ra.get("pool_after") or 0) > 0:
                pos += 1
        rj = pt.get("rj") or {}
        if (rj.get("pool_after") or 0) > 0:
            pos += 1
    return pos, amt


def jqc_face_census() -> tuple[int, int]:
    """进球4 面 census：jqc pool_after>0 计数。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT s.prize_tiers FROM pool_states s
           JOIN pool_periods p ON s.pool_period_id = p.id
           WHERE p.market_code = 'goals4' AND s.prize_tiers IS NOT NULL"""
    ).fetchall()
    con.close()
    pos = 0
    for r in rows:
        jqc = json.loads(r["prize_tiers"]).get("jqc") or {}
        if (jqc.get("pool_after") or 0) > 0:
            pos += 1
    return pos, len(rows)


# —— GOLD 钉值（首读落账后回填；--gate 模式与测试面消费，防 DB/解析漂移） ——
GOLD: dict[str, float | int | bool] = {
    "sfc_tiers": 1626,
    "sfc_sale": 1626,
    "bqc_tiers": 3629,
    "bqc_sale": 2026,
    "rollover_n_sfc": 362,
    "rollover_n_bqc": 693,
    "e66_arrival_18122": 9_654_537.26,
    "sfc_mean_roi_at": -0.35057710602889747,  # 首读值（2026-11-15，种子固定可复算）
    "sfc_ci_lo_roi_at": -0.3761194184771327,
    "htft6_mean_roi_at": -0.41952357250723177,
    "htft6_ci_lo_roi_at": -0.44794680469004905,
}


def gold_check(ledger: dict, *, quiet: bool = False, identity_only: bool = False) -> None:
    """钉值回归（--gate/测试面）：机器账关键字段 vs GOLD。

    identity_only：--gate 早退路径只查恒等式面（coverage/main 未算）。
    """
    cov = ledger.get("coverage") or {}
    ident = ledger.get("gate_identities") or {}
    main = ledger.get("main_statistic") or {}
    pairs = [
        ("sfc_tiers", cov.get("sfc_tiers")),
        ("sfc_sale", cov.get("sfc_sale")),
        ("bqc_tiers", cov.get("bqc_tiers")),
        ("bqc_sale", cov.get("bqc_sale")),
        ("rollover_n_sfc", cov.get("rollover_n_sfc")),
        ("rollover_n_bqc", cov.get("rollover_n_bqc")),
        ("e66_arrival_18122", ident.get("e66_arrival_18122")),
        ("sfc_mean_roi_at", (main.get("sfc") or {}).get("mean")),
        ("sfc_ci_lo_roi_at", (main.get("sfc") or {}).get("ci_lo")),
        ("htft6_mean_roi_at", (main.get("htft6") or {}).get("mean")),
        ("htft6_ci_lo_roi_at", (main.get("htft6") or {}).get("ci_lo")),
    ]
    if identity_only:
        pairs = [(k, v) for k, v in pairs if k == "e66_arrival_18122"]
    bad = []
    for key, got in pairs:
        want = GOLD[key]
        if got is None:
            bad.append(f"{key}: want {want} got None（面未算）")
            continue
        if isinstance(want, float):
            ok = abs(float(got) - want) <= max(1e-6, abs(want) * 1e-9)
        else:
            ok = got == want
        if not ok:
            bad.append(f"{key}: want {want} got {got}")
    if bad:
        raise SystemExit("GOLD 漂移：\n  " + "\n  ".join(bad))
    if not quiet:
        print("  GOLD 钉值自检 ✓（首读值回归一致）")


if __name__ == "__main__":
    main()
