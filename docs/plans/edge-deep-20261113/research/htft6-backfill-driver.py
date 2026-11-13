#!/usr/bin/env python3
"""票 11（B 线/E-46 第 1 步）：htft6（六场半全场，game=98）官方彩果回填驱动。

【运行前置】本文件须随票 11 走三轴 review + PR base=main **合并 main 后**
才可执行（调度进程每次 run 重导工作树代码，分支未合即跑会让 serve 行为
即时漂移——goalx-quant/issues/44:104 前科）；从仓库根运行（config 的
data/goalx.db 钉相对 CWD 路径）：

    uv run python docs/plans/edge-deep-20261113/research/htft6-backfill-driver.py

写主库 data/goalx.db。与 pool-snapshot flow cron（20 10,16,22 * * *）并发
写主库：两者幂等且 SQLite 串行化，不阻塞——回填覆盖账须记此并发事实。

【为什么不用 pool-backfill CLI / 照抄 sfc 十年驱动】CLI 从当期号直线下
倒查，跨年号段烧上千无效请求（autoresearch-20261107/pool_backfill_tenyear.py
前车）；且 sfc 先例的 start=YY180/periods=190 隐含「年期内号 ≤180」，
对 htft6 不成立——2026-11-13 实测当年已至 26227（四张期票并行在售）。
本驱动逐年先**二分探测该年最大已开奖期号**（drawn=prizeLevelList 非空，
探测请求同 3.2s 间距），再 start=YY{max} periods=max 精确走完该年：
零跨界无效请求，仅二分开销（~9 请求/年）。

【幂等口径】已落期判据=该期已有官方 prize_tiers（_has_official_state）
——断点/重跑只花二分探测请求，已落期零请求零损耗；重跑=增量补新开奖期。
老期空串字段如实落 None（totalSaleAmount 2007 段实测空串），不造数。

【礼貌护栏】全部出网请求间距 BACKFILL_SLEEP_SECONDS=3.2s（20/min 等效）；
预算 ≈ 存量期数（05 卡外推 ~1,500–2,000，以实测为准）+ 二分 ~190 请求
≈ 一夜 1.5–2 小时。games=(98,)——goals4（94）夜跑默认循环已在覆盖，
不加车。

【实测锚点（2026-11-13 探针，票 11）】V1 param=98,0 独供 bqcMatch 当期面
（当前 26227、并行 26227–26230；face 档案键 "bqc" 由此而来）；V2 98|07001
存档有数据（2007-01-02 首期、单奖级一等奖）；2006-08 试售/2006-09 转正常
设（research/05 卡 §a）——年段从 06 起扫，无数据自动跳过留痕。
"""

from __future__ import annotations

import time

import httpx
from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data.ingest import zucai_official
from goalx_backend.data.ingest.shell import browser_ssl_context
from goalx_backend.db import connect, migrate

YEARS = range(26, 5, -1)  # 2026 → 2006（06 含试售段，空年自动跳过）
#: 年顶二分上界：2026 至 26227+余周冗余（年内号超上界时调大重跑即可补）
_CEILING_HI = 349
#: 探测请求间距（与回填循环同 20/min 护栏）
_PROBE_SLEEP = zucai_official.BACKFILL_SLEEP_SECONDS


def _drawn(client: httpx.Client, settings: Settings, period_no: str) -> bool:
    """一期是否已开奖（prizeLevelList 非空；在售/空期均按未开奖）。"""
    try:
        value = zucai_official.fetch_draw_info(
            client, settings, zucai_official.GAME_HTFT6, period_no
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("htft6 探测 {} 失败，按未开奖处理: {}", period_no, exc)
        return False
    return bool(value.get("prizeLevelList"))


def _year_max_drawn(client: httpx.Client, settings: Settings, yy: int) -> int:
    """二分探测该年最大已开奖期号（期号 YY001..YYn 单调，n 外未开奖）。"""

    def probe(idx: int) -> bool:
        drawn = _drawn(client, settings, f"{yy:02d}{idx:03d}")
        time.sleep(_PROBE_SLEEP)
        return drawn

    if not probe(1):
        return 0
    lo, hi = 1, _CEILING_HI
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if probe(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def main() -> None:
    settings = get_settings()
    conn = connect()
    try:
        migrate(conn)
        with httpx.Client(verify=browser_ssl_context()) as client:
            for yy in YEARS:
                top = _year_max_drawn(client, settings, yy)
                if top == 0:
                    logger.warning("htft6 年段 {} 无已开奖数据，跳过", yy)
                    continue
                logger.info("htft6 年段 {}：年顶={}，回填 {} 期", yy, top, top)
                stats = zucai_official.backfill_draws(
                    conn,
                    settings,
                    client,
                    periods=top,
                    start=f"{yy:02d}{top:03d}",
                    games=(zucai_official.GAME_HTFT6,),
                )
                logger.info(
                    "htft6 年段 {} 完成：pages={} periods={} empty={}",
                    yy,
                    stats.pages,
                    len(stats.period_nos),
                    stats.empty_periods,
                )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
