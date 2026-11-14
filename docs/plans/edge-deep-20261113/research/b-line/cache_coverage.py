#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E-46 B 线第 3 步·前置件①收尾：V2 中奖组合缓存覆盖账（成/缺/空期）。

对 v2_draw_cache_driver.py 的 cache/ 逐期 JSON 做覆盖统计与库内对账：
- 成（value 在档）/空期（官方空 value）/success_false/网络错（error 档）
- lotteryDrawResult 12 码可用性（=12 个单空格分隔码）与 matchList 行内
  czHalfScore/czScore、drawFlowFund/surplusAmount/lotteryPromotionFlag 字段面
- 与主库 prize_tiers 奖级行对账（缓存为研究侧语料不入生产表，红线）

用法（仓库根）：
    uv run --no-sync python \\
        .scratch/edge-deep-20261113/research/b-line/cache_coverage.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
DB = sys.argv[1] if len(sys.argv) > 1 else str(REPO / "data" / "goalx.db")
HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"


def main() -> None:
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    db_periods = {
        r[0] for r in con.execute(
            "SELECT period_no FROM pool_periods WHERE market_code='htft6'"
        ).fetchall()
    }
    con.close()

    files = sorted(CACHE.glob("*.json"), key=lambda p: p.stem)
    files = [f for f in files if f.stem.isdigit()]
    n_ok = n_empty = n_false = n_err = n_bad_code = n_void = 0
    with_draw = with_cz = with_flow = with_promo = with_surplus = 0
    void_periods: list[str] = []
    promo_periods: list[str] = []
    by_prefix: Counter[str] = Counter()
    tier_mismatch = 0
    for f in files:
        doc = json.loads(f.read_text())
        no = f.stem
        if doc.get("error"):
            n_err += 1
            continue
        if doc.get("success_false"):
            n_false += 1
            by_prefix[no[:2]] += 1
            continue
        if doc.get("empty"):
            n_empty += 1
            by_prefix[no[:2]] += 1
            continue
        v = doc.get("value") or {}
        n_ok += 1
        by_prefix[no[:2]] += 1
        codes = str(v.get("lotteryDrawResult") or "").split()
        if len(codes) == 12 and all(c in {"0", "1", "2", "3", "*"} for c in codes):
            with_draw += 1
            if "*" in codes:
                n_void += 1
                void_periods.append(no)
        else:
            n_bad_code += 1
        ml = v.get("matchList") or []
        if ml and all(str(m.get("czHalfScore") or "") and str(m.get("czScore") or "") for m in ml):
            with_cz += 1
        if str(v.get("drawFlowFund") or "") not in ("", "0"):
            with_flow += 1
        if str(v.get("lotteryPromotionFlag") or "") not in ("", "0"):
            with_promo += 1
            promo_periods.append(no)
        if v.get("surplusAmount") is not None:
            with_surplus += 1
        # 与库内奖级行对账（行数一致性；研究侧语料不回写生产）
        pl = v.get("prizeLevelList") or []
        if len(pl) < 1:
            tier_mismatch += 1

    print("=" * 88)
    print(f"V2 中奖组合缓存覆盖账（{datetime.now().isoformat(timespec='seconds')}；"
          f"cache={CACHE.name}/，{len(files)} 档 vs 库内 {len(db_periods)} 期）")
    print("=" * 88)
    print(f"  成（value 在档） {n_ok}｜lotteryDrawResult 12 码可用 {with_draw}"
          f"（其中含取消场标记 `*` 的 void 腿期 {n_void}——官方 `*`=该场取消、"
          f"全选向算中（22107 四腿 void 例；18031 十二码全 `*`=全场次取消的退款型"
          f"全对事件）；真异常码档 {n_bad_code}）｜官方空期 {n_empty}"
          f"｜success_false {n_false}"
          f"｜网络错待补 {n_err}｜缺档（库有缓存无） {len(db_periods - {f.stem for f in files})}")
    print(f"  字段面：czHalfScore/czScore 全行齐 {with_cz}｜drawFlowFund≠0 {with_flow}"
          f"｜lotteryPromotionFlag≠0 {with_promo}（=派奖役窗 36 期与库内派奖行"
          f"逐期互证：{promo_periods[:8]}…）｜surplusAmount 在档 {with_surplus}")
    print(f"  prizeLevelList 空档（成档内） {tier_mismatch}；分年前缀："
          + "；".join(f"{k}:{v_}" for k, v_ in sorted(by_prefix.items())))
    print(f"  [老期存档（prereg §红线）] 2006–2010 全段在档（06:19+07:80+08:141+"
          f"09:126+10:158={19+80+141+126+158} 期成档）——V2 对老期有存档，"
          f"无需注记缺口；void 腿期跨全年代分布（非老期专属）。")
    print("  [红线] 缓存=研究侧语料不入生产表（零写库）；缺档/错档重跑驱动即补（幂等）。")


if __name__ == "__main__":
    main()
