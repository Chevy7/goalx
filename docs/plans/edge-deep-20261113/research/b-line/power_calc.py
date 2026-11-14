#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""票 11 第 2 步（E-46 B 线）：功效核算——htft6 主面 n 与 s≈0.5 闭式 SE/MDE。

红线：只做 n 计数与闭式 MDE（预注册前允许的实测计数）；不计算任何判读
统计量（组间差、支付函数复算误差、注数模型拟合均不在本步）。MDE 闭式复用
E-23 prereg P4 / 03-power-audit-calc.py 先例：SE=s/√n、MDE₅₀=1.96·SE、
MDE₈₀=(Z_{0.975}+Φ⁻¹(0.80))·SE=2.8016·SE；两样本（E-25 同构滚存 vs 非滚存）
SE_diff=s·√(1/n₁+1/n₂)，等效样本 n_h=(1/n₁+1/n₂)⁻¹——「n≥400 标准」映射为
n_h≥400（⇔SE_diff≤0.0250⇔MDE₈₀≤7.0pp，与 E-23 重判门同一标尺）。
ICC 敏感性=E-23 P4 惯例 n_eff 折半档随报；诚实档=s=1.15（E-25 ttt14 实测
每期随机票返账率 SD，由已发表 ±0.0691/±0.061 反推，非本步 htft6 数据）。

用法（仓库根）：
    uv run --no-sync python .scratch/edge-deep-20261113/research/b-line/power_calc.py \
        [data/goalx.db]
"""

from __future__ import annotations

import math
import sqlite3
import sys
from collections import Counter

from scipy import stats

DB = sys.argv[1] if len(sys.argv) > 1 else "data/goalx.db"
Z975 = 1.959963985
MDE80_K = Z975 + stats.norm.ppf(0.80)  # = 2.8016（03-power-audit-calc.py 同式）
S_CONV = 0.5  # E-23 重判口径 s≈0.5（二值指示最保守方差约定）
S_E25 = 1.15  # E-25 ttt14 实测每期 SD（账面 ±0.0691（Welch）与 ±0.061 反推）
N_GATE = 400  # E-23 重判门（账本 E-23 审计注记：重判样本量升为 ≥400）


def mde_rows(n1: int, n2: int | None, *, label: str, s: float) -> None:
    """单样本（n2=None）或两样本（滚存 vs 非滚存）SE/MDE 三档随报。"""
    if n2 is None:
        n_h, se = n1, s / math.sqrt(n1)
    else:
        n_h = 1.0 / (1.0 / n1 + 1.0 / n2)
        se = s * math.sqrt(1.0 / n1 + 1.0 / n2)
    print(
        f"    {label}: n₁={n1}" + (f" n₂={n2}" if n2 else "")
        + f" → n_h={n_h:,.1f}  SE={se:.4f}  MDE₅₀={Z975 * se * 100:.2f}pp"
        f"  MDE₈₀={MDE80_K * se * 100:.2f}pp"
        f"  门（n_h≥{N_GATE}）={'过' if n_h >= N_GATE else '不过'}"
    )
    if n2 is not None:  # 折半档（ICC 敏感性，E-23 P4 惯例随报）
        n_h2 = n_h / 2
        se2 = s * math.sqrt(2.0 / n1 + 2.0 / n2)
        print(
            f"      ↳ n_eff 折半档：n_h={n_h2:,.1f}  SE={se2:.4f}"
            f"  MDE₈₀={MDE80_K * se2 * 100:.2f}pp"
            f"  门={'过' if n_h2 >= N_GATE else '不过（灰带随报）'}"
        )


def htft6_strata(con: sqlite3.Connection) -> dict[str, tuple[int, int]]:
    """各 era 的（滚存, 非滚存）计数——E-25 字面口径：数值排序前驱 pool_after>0。"""
    rows = con.execute(
        """SELECT p.period_no, s.prize_tiers FROM pool_periods p
           JOIN pool_states s ON s.pool_period_id=p.id
           WHERE p.market_code='htft6' AND s.prize_tiers IS NOT NULL
           ORDER BY CAST(p.period_no AS INTEGER)"""
    ).fetchall()
    import json

    seq = [(r["period_no"], ((json.loads(r["prize_tiers"]).get("bqc") or {}).get("pool_after") or 0))
           for r in rows]
    out: dict[str, tuple[int, int]] = {}
    for name, lo in (
        ("全档", "00000"),
        ("2011+", "11001"),
        ("16097+", "16097"),
    ):
        sub = [x for x in seq if x[0] >= lo]
        ro = sum(1 for i in range(1, len(sub)) if sub[i - 1][1] > 0)
        out[name] = (ro, len(sub) - 1 - ro)
    out["n_all"] = (len(seq), 0)  # 全档总期数占位
    return out


def main() -> None:
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    strata = htft6_strata(con)
    n_all = strata.pop("n_all")[0]

    print("=" * 96)
    print(f"htft6 功效核算（E-46 B 线第 2 步；实测 n 计数 + s≈0.5 闭式 MDE；"
          f"MDE80_K={MDE80_K:.4f}）")
    print("=" * 96)
    print(f"E-23 重判门标尺：n≥400 ⇒ SE=0.0250 ⇒ MDE₅₀=4.9pp / MDE₈₀=7.0pp"
          f"（两样本映射 n_h≥400）\n")

    print("[主面：E-25 同构判读面（滚存 vs 非滚存，期次级 Welch 同构）]")
    for name, (ro, non) in strata.items():
        print(f"  ◆ era={name}（E-25 字面前驱判据；首期排除）")
        mde_rows(ro, non, label="两样本 s=0.5", s=S_CONV)
        mde_rows(ro, non, label=f"两样本 s={S_E25}（E-25 ttt14 实测 SD 诚实档）", s=S_E25)
    print(f"  ◆ 全档单样本（不分层，参照）")
    mde_rows(n_all, None, label="单样本 s=0.5", s=S_CONV)

    print("\n[U6 派奖期条件面：功效受限情景表（派奖期 vs 非派奖期，n₂=1,990 近似）]")
    for n_boost, tag in ((15, "2022 单役"), (21, "2025 单役"), (36, "两役合并（在库全量）")):
        mde_rows(n_boost, 2026 - n_boost, label=f"n派奖={n_boost}（{tag}）", s=S_CONV)

    print("\n[U5 goals4：预期无法识别（单样本，无滚存分层——pool 每期清空）]")
    n_g = con.execute(
        """SELECT COUNT(*) FROM pool_periods p JOIN pool_states s ON s.pool_period_id=p.id
           WHERE p.market_code='goals4' AND s.prize_tiers IS NOT NULL"""
    ).fetchone()[0]
    n_g_all = con.execute(
        "SELECT COUNT(*) FROM pool_periods WHERE market_code='goals4'"
    ).fetchone()[0]
    n_g_pool = con.execute(
        """SELECT COUNT(*) FROM pool_periods p JOIN pool_states s ON s.pool_period_id=p.id
           WHERE p.market_code='goals4' AND s.prize_tiers IS NOT NULL
           AND s.rollover_in > 0"""
    ).fetchone()[0]
    print(f"  goals4: periods={n_g_all}、带官方 prize_tiers={n_g}、pool_after>0 期数={n_g_pool}"
          f"（滚存面={'存在' if n_g_pool else '不存在——每期清空'}）")
    mde_rows(n_g, None, label=f"单样本 n={n_g} s=0.5", s=S_CONV)

    print("\n[E-39 同构可行性面（注数三面；只报覆盖下界不判读）]")
    m6 = con.execute(
        """SELECT COUNT(*) FROM (
             SELECT p.id, COUNT(m.id) c FROM pool_periods p
             LEFT JOIN pool_matches m ON m.pool_period_id=p.id
             WHERE p.market_code='htft6' GROUP BY p.id HAVING c=6)"""
    ).fetchone()[0]
    m6_16 = con.execute(
        """SELECT COUNT(*) FROM (
             SELECT p.id, COUNT(m.id) c FROM pool_periods p
             LEFT JOIN pool_matches m ON m.pool_period_id=p.id
             WHERE p.market_code='htft6' AND p.period_no>='16001'
             GROUP BY p.id HAVING c=6)"""
    ).fetchone()[0]
    print(f"  带完整 6 行对阵：全档 {m6}/3,629；16001+（bronze jc 锚覆盖纪）{m6_16} 期"
          f"（bronze hafu 锚 join 的实际注数面 n 待同构跑数步随报）")

    import datetime as dt

    print(f"\n[指纹] 读取时刻 {dt.datetime.now().isoformat()}；DB={DB}")
    con.close()


if __name__ == "__main__":
    main()
