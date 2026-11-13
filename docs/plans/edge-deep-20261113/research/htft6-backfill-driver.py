#!/usr/bin/env python3
"""票 11（B 线/E-46 第 1 步）：htft6（六场半全场，game=98）官方彩果回填驱动。

【运行前置】本文件须随票 11 走三轴 review + PR base=main **合并 main 后**
才可执行（调度进程每次 run 重导工作树代码，分支未合即跑会让 serve 行为
即时漂移——goalx-quant/issues/44:104 前科）；从仓库根运行（config 的
data/goalx.db 钉相对 CWD 路径）：

    uv run python docs/plans/edge-deep-20261113/research/htft6-backfill-driver.py

写主库 data/goalx.db。并发语义（三轴 review F3 改写）：回填段事务持
SQLite 写锁横跨网络+sleep（~200 期/段 × 3.2s ≈ 11 分钟/段），撞上
pool-snapshot 拍（cron 20 10,16,22 * * *，Asia/Shanghai）会让该拍
database is locked fail-loud、下拍自愈——不动生产事务语义，驱动每段
开始前墙钟避拍窗（_avoid_snapshot_beats：拍 ±10 分钟内睡到窗外再开段）。

【为什么不用 pool-backfill CLI / 照抄 sfc 十年驱动】CLI 从当期号直线下
倒查，跨年号段烧上千无效请求（autoresearch-20261107/pool_backfill_tenyear.py
前车）；且 sfc 先例的 start=YY180/periods=190 隐含「年期内号 ≤180」，
对 htft6 不成立——2026-11-13 实测当年已至 26227（四张期票并行在售）。
本驱动逐年先**二分探测该年最大已开奖期号**（drawn=prizeLevelList 非空，
探测请求同 3.2s 间距；网络两错记 unknown 不当未开奖用，二分收敛后另
前扫 lo+1..lo+30 容存档洞——三轴 review F2），再 start=YY{max}
periods=max 精确走完该年：零跨界无效请求，仅探测开销（二分 ~9 +
前扫 ≤30 请求/年）。

【幂等口径】已落期判据=该期已有官方 prize_tiers（_has_official_state）
——断点/重跑只花二分探测请求，已落期零请求零损耗；重跑=增量补新开奖期。
老期空串字段如实落 None（totalSaleAmount 2007 段实测空串），不造数。

【礼貌护栏】全部出网请求间距 BACKFILL_SLEEP_SECONDS=3.2s（20/min 等效）；
预算 ≈ 存量期数（05 卡外推 ~1,500–2,000，以实测为准）+ 探测 ~800 请求
（二分+容洞前扫，21 年段）≈ 一夜 2–2.5 小时。htft6 段 games=(98,)；
goals4（94）现实覆盖=三拍 pool_snapshot 的 sync_current 当期面 +
pool-backfill CLI 手跑历史循环（**无 cron，不存在夜跑默认循环**——三轴
review P2-1）——末尾同车 backfill_draws(90/94, periods=130) 兜 goals4
近档缺口（幂等跳过，全档已填则近零成本），满足 spec「goals4 94 同车」。

【下游记账（三轴 review F5）】htft6 落库后次日 edge_scan 日扫 S5 将
first-run 涌入全量 htft6 观测（run_s5 无 market 过滤）——票 11 第 2 步
分析脚本须显式按 market_code 过滤，覆盖账记此突增。

【实测锚点（2026-11-13 探针，票 11）】V1 param=98,0 独供 bqcMatch 当期面
（当前 26227、并行 26227–26230；face 档案键 "bqc" 由此而来）；V2 98|07001
存档有数据（2007-01-02 首期、单奖级一等奖）；2006-08 试售/2006-09 转正常
设（research/05 卡 §a）——年段从 06 起扫，无数据自动跳过留痕。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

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
#: 二分收敛后容洞前扫上限（三轴 review F2）：官方存档有洞时二分会把年顶
#: 永久压在洞前——全窗扫 lo+1..lo+30，洞后再起的已开奖期把 max 顶回去
_HOLE_SCAN_LIMIT = 30
#: pool-snapshot 三拍（cron 20 10,16,22 * * *，schedules.py 钉上海时区）
#: 与段前避让半窗：撞拍=该拍 fail-loud 下拍自愈，驱动侧礼貌避让
_SNAPSHOT_BEATS = ((10, 20), (16, 20), (22, 20))
_SNAPSHOT_TZ = ZoneInfo("Asia/Shanghai")
_BEAT_GUARD_SECONDS = 10 * 60


def _drawn(client: httpx.Client, settings: Settings, period_no: str) -> bool | None:
    """一期是否已开奖（prizeLevelList 非空；在售/空期均按未开奖）。

    httpx 瞬时错重试一次，两次都错返回 None=unknown（三轴 review F2：
    unknown 折成 False 会喂给二分当「n 外未开奖」，把年顶永久压低）；
    success=false 属端点确定性应答，仍按未开奖。
    """
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            value = zucai_official.fetch_draw_info(
                client, settings, zucai_official.GAME_HTFT6, period_no
            )
        except httpx.HTTPError as exc:
            last_exc = exc
            logger.warning(
                "htft6 探测 {} 网络错（第 {} 次）: {}", period_no, attempt + 1, exc
            )
            continue
        except RuntimeError as exc:
            logger.warning("htft6 探测 {} success=false，按未开奖: {}", period_no, exc)
            return False
        return bool(value.get("prizeLevelList"))
    logger.warning("htft6 探测 {} 两次网络错，记 unknown: {}", period_no, last_exc)
    return None


def _year_max_drawn(
    client: httpx.Client,
    settings: Settings,
    yy: int,
    probe: Callable[[int], bool | None] | None = None,
) -> int | None:
    """二分探测该年最大已开奖期号（期号 YY001..YYn 单调，n 外未开奖）。

    返回 None=probe(1) unknown（网络两错）——调用方记账待重跑，不静默
    当空年（三轴 review F2）；0=该年无已开奖数据。probe 可注入（离线
    自测洞/unknown 场景免改 _drawn）；默认 _drawn+探测间距。
    """

    def default_probe(idx: int) -> bool | None:
        drawn = _drawn(client, settings, f"{yy:02d}{idx:03d}")
        time.sleep(_PROBE_SLEEP)
        return drawn

    do_probe = probe or default_probe
    first = do_probe(1)
    if first is None:
        return None
    if not first:
        return 0
    lo, hi = 1, _CEILING_HI
    while lo < hi:
        mid = (lo + hi + 1) // 2
        drawn = do_probe(mid)
        if drawn is None:
            logger.warning("htft6 年段 {} 二分 {} unknown，本年探测作废待重跑", yy, mid)
            return None
        if drawn:
            lo = mid
        else:
            hi = mid - 1
    if lo == _CEILING_HI:
        # 三轴 review F4：二分被上界静默封顶——真实年顶可能 ≥349
        logger.warning(
            "htft6 年段 {} 二分触上界 {}：真实年顶可能更高，调大 _CEILING_HI 重跑补尾",
            yy,
            _CEILING_HI,
        )
    # 容洞前扫（三轴 review F2）：全窗扫 lo+1..lo+30——洞=未开奖期夹在
    # 已开奖段中间，遇 False 不能停（那正是洞），更高的已开奖期把 max
    # 顶上去；unknown 不当 False 用（止扫保留已得 max 并告警）。
    hole_max = lo
    for offset in range(1, _HOLE_SCAN_LIMIT + 1):
        drawn = do_probe(lo + offset)
        if drawn is None:
            logger.warning(
                "htft6 年段 {} 容洞扫描 {} unknown，止扫（max={} 或低估）",
                yy,
                lo + offset,
                hole_max,
            )
            break
        if drawn:
            hole_max = lo + offset
    if hole_max >= lo + _HOLE_SCAN_LIMIT:
        logger.warning(
            "htft6 年段 {} 容洞扫描达 {} 期上限仍在开奖：max={} 或仍低估，"
            "加大 _HOLE_SCAN_LIMIT 重跑",
            yy,
            _HOLE_SCAN_LIMIT,
            hole_max,
        )
    return hole_max


def _avoid_snapshot_beats() -> None:
    """段前墙钟避拍窗（三轴 review F3）：回填段持写锁 ~11 分钟，撞上
    pool-snapshot 拍会让该拍 database is locked fail-loud——落在三拍
    ±10 分钟窗内即睡到窗外再开段（生产事务语义不动，驱动侧避让）。"""
    while True:
        now = datetime.now(_SNAPSHOT_TZ)
        wait = 0.0
        for hour, minute in _SNAPSHOT_BEATS:
            beat = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            delta = (now - beat).total_seconds()
            if abs(delta) <= _BEAT_GUARD_SECONDS:
                wait = max(wait, _BEAT_GUARD_SECONDS - delta)
        if wait <= 0:
            return
        logger.info("htft6 驱动：pool-snapshot 拍窗内，睡 {:.0f}s 后开段", wait)
        time.sleep(wait)


def main() -> None:
    settings = get_settings()
    conn = connect()
    probe_failed_years: list[int] = []
    try:
        migrate(conn)
        with httpx.Client(verify=browser_ssl_context()) as client:
            for yy in YEARS:
                top = _year_max_drawn(client, settings, yy)
                if top is None:
                    # probe(1) unknown 不静默跳过（三轴 review F2）：记账待重跑
                    probe_failed_years.append(yy)
                    logger.warning("htft6 年段 {} probe(1) unknown，本轮跳过待重跑", yy)
                    continue
                if top == 0:
                    logger.warning("htft6 年段 {} 无已开奖数据，跳过", yy)
                    continue
                logger.info("htft6 年段 {}：年顶={}，回填 {} 期", yy, top, top)
                _avoid_snapshot_beats()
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
            # goals4（94）同车兜底（三轴 review P2-1）：现实覆盖=三拍
            # sync_current 当期面 + pool-backfill CLI 手跑循环（无 cron）——
            # 近 130 期幂等补缺，已填期零请求零损耗。
            _avoid_snapshot_beats()
            stats = zucai_official.backfill_draws(
                conn,
                settings,
                client,
                periods=130,
                games=(zucai_official.GAME_SFC, zucai_official.GAME_JQC),
            )
            logger.info(
                "goals4/sfc 近档兜底完成：pages={} periods={} empty={}",
                stats.pages,
                len(stats.period_nos),
                stats.empty_periods,
            )
        if probe_failed_years:
            logger.warning(
                "htft6 回填汇总：probe 失败年段={}（网络性，重跑即补）",
                probe_failed_years,
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
