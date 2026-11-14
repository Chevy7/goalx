#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""票 11 第 2 步（E-46 B 线）：覆盖账抽样对账——官方 V2 响应 vs 库内 prize_tiers。

覆盖账验收件（票面 US7）：抽样对账官方响应 vs 库内若干期。只读：出网走
zucai_official.fetch_draw_info（同一解析路径的反向核对），库内只读直连，
零写。样本=11 期（首期/无销量老期/滚存期/销量起点/封顶链/派奖 W=0/派奖
最高注/最新期 + 两个空号洞成因探查）。全部请求 3.2s 间距（20/min 护栏）。

用法（仓库根）：
    uv run --no-sync python .scratch/edge-deep-20261113/research/b-line/sample_reconcile.py \
        [data/goalx.db]
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time

import httpx

from goalx_backend.config import get_settings
from goalx_backend.data.ingest import zucai_official
from goalx_backend.data.ingest.shell import browser_ssl_context

DB = sys.argv[1] if len(sys.argv) > 1 else "data/goalx.db"
SAMPLES = [
    "06001",  # 史上首期（2006 试售段）
    "07030",  # 老期 W=0 无销量（pool_after=0 段）
    "13100",  # 2013 滚存期（pool_after=46,368）
    "16097",  # 最早带销量期
    "20079",  # 封顶链前驱（大滚存）
    "20080",  # 唯一 500 万封顶期
    "22133",  # 派奖段 W=0（派奖未付）
    "25215",  # 2025 派奖 40 万单注期
    "26226",  # 最新已开奖期
]
HOLES = ["22152", "20067"]  # 空号洞成因探查（年段表洞）
SLEEP = zucai_official.BACKFILL_SLEEP_SECONDS


def money(raw: object) -> float | None:
    return zucai_official._money(raw)  # noqa: SLF001 — 同解析器反向核对（研究脚本）


def main() -> None:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    settings = get_settings()
    ok = bad = 0
    with httpx.Client(verify=browser_ssl_context(), timeout=25.0) as client:
        for i, no in enumerate(SAMPLES + HOLES):
            if i:
                time.sleep(SLEEP)
            row = con.execute(
                """SELECT s.prize_tiers, (SELECT COUNT(*) FROM pool_matches m
                     JOIN pool_periods p2 ON p2.id=m.pool_period_id
                     WHERE p2.market_code='htft6' AND p2.period_no=?) AS n_matches
                   FROM pool_periods p JOIN pool_states s ON s.pool_period_id=p.id
                   WHERE p.market_code='htft6' AND p.period_no=?""",
                (no, no),
            ).fetchone()
            try:
                value = zucai_official.fetch_draw_info(
                    client, settings, zucai_official.GAME_HTFT6, no
                )
            except RuntimeError as exc:
                print(f"{no}: 官方端点确定性失败：{exc}")
                bad += 1
                continue
            if no in HOLES:
                keys = sorted(value.keys())
                print(
                    f"{no}[洞]: value 键={keys[:12]}；lotteryDrawNum="
                    f"{value.get('lotteryDrawNum')!r}；matchList 行数="
                    f"{len(value.get('matchList') or [])}；prizeLevelList 行数="
                    f"{len(value.get('prizeLevelList') or [])}"
                )
                continue
            if row is None or row["prize_tiers"] is None:
                print(f"{no}: 库内无 prize_tiers（异常——全档应 3,629 期带 tiers）")
                bad += 1
                continue
            face = json.loads(row["prize_tiers"]).get("bqc") or {}
            official_sale = money(value.get("totalSaleAmount"))
            official_pool = money(
                value.get("poolBalanceAfterDraw") or value.get("poolBalanceAfterdraw")
            )
            checks = {
                "total_sale": (official_sale, face.get("total_sale")),
                "pool_after": (official_pool, face.get("pool_after")),
                "matchList 行数": (
                    len(value.get("matchList") or []),
                    row["n_matches"],
                ),
            }
            off_tiers = zucai_official._tier_rows(value.get("prizeLevelList"))  # noqa: SLF001
            db_tiers = face.get("tiers") or []
            checks["奖级行数"] = (len(off_tiers), len(db_tiers))
            tier_ok = len(off_tiers) == len(db_tiers)
            if tier_ok:
                for a, b in zip(off_tiers, db_tiers, strict=True):
                    for k in ("level", "stake_count", "stake_amount", "prize_amount"):
                        if a[k] != b[k]:
                            tier_ok = False
            verdict = tier_ok and all(a == b for a, b in checks.values())
            ok += verdict
            bad += not verdict
            parts = "；".join(
                f"{k}={a if a == b else f'{a}≠{b} ✗'}" for k, (a, b) in checks.items()
            )
            print(
                f"{no}: {'✓ 全对' if verdict else '✗ 有差'}｜{parts}；"
                f"奖级行逐字段一致={'是' if tier_ok else '否'}"
            )
    con.close()
    print(f"\n对账结果：{ok}/{ok + bad} 期全字段一致（空号洞探查另计）")


if __name__ == "__main__":
    main()
