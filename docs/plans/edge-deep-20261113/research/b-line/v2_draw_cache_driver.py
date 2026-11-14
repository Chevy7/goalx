#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E-46 B 线第 3 步·前置件①：V2 中奖组合（lotteryDrawResult 12 码）研究侧重取。

冻结依据=prereg-e46-route-b.md §3（⑤ 已批准）+ §6.3（礼貌护栏）：htft6
3,629 期逐期重取官方 V2 彩果响应，**只落研究侧语料缓存**（JSON 逐期，
本目录 cache/，gitignored），零生产改动、零写库、不动生产 ingest——
当期滚动同步不在本票（票面缺口挂号维持）。

- 出网壳=zucai_official 形态（browser_ssl_context + UA/Referer/Origin/Accept
  同序同值），独立脚本直 fetch（httpx），不 import 生产 fetch 路径——
  请求形态与回填驱动逐字同源（shell.py 只读复用）。
- 幂等=cache/{period}.json 已存在且非 error 即跳过（重跑零请求零损耗；
  网络错写 {"error": true} 占位，重跑自动重试；success=false/空 value=
  端点确定性应答，如实落档不重试）。
- 护栏=全部请求 3.2s 间距（20/min，zucai_official 族）+ pool-snapshot
  三拍避窗（10:20/16:20/22:20 ±10min，Asia/Shanghai——htft6-backfill-driver
  `_avoid_snapshot_beats` 同款；本研究纯出网不持库锁，避窗=对生产拍窗的
  礼貌让行，非锁语义）。
- 老期（2006–2010）若无存档→如实落空档标记，覆盖账注记，不硬造
  （prereg §红线）。

用法（仓库根，uv 环境）：
    uv run --no-sync python \\
        .scratch/edge-deep-20261113/research/b-line/v2_draw_cache_driver.py

进度=log 落 cache/cache-run.log；完成后覆盖账另出（成/缺/空期）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from goalx_backend.data.ingest.shell import (
    MAC_CHROME_UA,
    browser_ssl_context,
)

REPO = Path(__file__).resolve().parents[4]
DB = sys.argv[1] if len(sys.argv) > 1 else str(REPO / "data" / "goalx.db")
HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
CACHE.mkdir(exist_ok=True)
LOG = CACHE / "cache-run.log"

DRAW_INFO_URL = (
    "https://webapi.sporttery.cn/gateway/lottery/getFootBallDrawInfoByDrawNumV2.qry"
)
DRAW_REFERER = "https://www.sporttery.cn/ctzc/kjgg/"
ACCEPT = "application/json, text/plain, */*"
SLEEP_SECONDS = 3.2  # 20/min（zucai_official.BACKFILL_SLEEP_SECONDS 同值）
GAME_HTFT6 = "98"

_SNAPSHOT_BEATS = ((10, 20), (16, 20), (22, 20))
_SNAPSHOT_TZ = ZoneInfo("Asia/Shanghai")
_BEAT_GUARD_SECONDS = 10 * 60


def log(msg: str) -> None:
    line = f"{datetime.now(_SNAPSHOT_TZ).isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def headers() -> dict[str, str]:
    """键序=zucai_official._headers 原文形态（UA/Referer/Origin/Accept）。"""
    return {
        "User-Agent": MAC_CHROME_UA,
        "Referer": DRAW_REFERER,
        "Origin": "https://www.sporttery.cn",
        "Accept": ACCEPT,
    }


def avoid_snapshot_beats() -> None:
    """三拍 ±10min 窗内睡到窗外（htft6-backfill-driver 同款）。"""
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
        log(f"拍窗内，睡 {wait:.0f}s 后继续")
        time.sleep(wait)


def load_periods() -> list[str]:
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    rows = con.execute(
        "SELECT period_no FROM pool_periods WHERE market_code='htft6' "
        "ORDER BY CAST(period_no AS INTEGER) DESC"
    ).fetchall()
    con.close()
    return [r[0] for r in rows]


def cache_path(period: str) -> Path:
    return CACHE / f"{period}.json"


def cached_ok(period: str) -> bool:
    p = cache_path(period)
    if not p.exists():
        return False
    try:
        doc = json.loads(p.read_text())
    except json.JSONDecodeError:
        return False
    return not doc.get("error")  # error 占位=重跑重试；empty/success_false=确定档


def fetch_one(client: httpx.Client, period: str) -> dict:
    """单期 V2 彩果响应→缓存档（error 档重跑重试；其余确定性落档）。"""
    last_exc: Exception | None = None
    for attempt in (1, 2):
        try:
            resp = client.get(
                DRAW_INFO_URL,
                params={
                    "isVerify": "1",
                    "lotteryGameNum": GAME_HTFT6,
                    "lotteryDrawNum": period,
                },
                headers=headers(),
                timeout=25.0,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            log(f"{period} 网络错（第 {attempt} 次）: {exc}")
            continue
        if not payload.get("success"):
            return {"period": period, "success_false": True,
                    "detail": str(payload.get("errorMessage"))[:200]}
        value = payload.get("value") or {}
        if not value.get("lotteryDrawNum"):
            # 官方空期（存档洞/未开期）——success=true 空 value，如实落档
            return {"period": period, "empty": True}
        return {"period": period, "value": value}
    return {"period": period, "error": True, "detail": repr(last_exc)[:200]}


def main() -> None:
    periods = load_periods()
    todo = [p for p in periods if not cached_ok(p)]
    log(f"V2 中奖组合缓存驱动启动：库内 {len(periods)} 期，待取 {len(todo)}"
        f"（已缓存 {len(periods) - len(todo)}）")
    n_new = n_empty = n_false = n_err = 0
    t0 = time.monotonic()
    with httpx.Client(verify=browser_ssl_context()) as client:
        for i, period in enumerate(todo):
            avoid_snapshot_beats()
            doc = fetch_one(client, period)
            doc["fetched_at"] = datetime.now(_SNAPSHOT_TZ).isoformat(timespec="seconds")
            cache_path(period).write_text(
                json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
            )
            if doc.get("error"):
                n_err += 1
            elif doc.get("empty"):
                n_empty += 1
            elif doc.get("success_false"):
                n_false += 1
            else:
                n_new += 1
            if (i + 1) % 100 == 0 or i + 1 == len(todo):
                rate = (i + 1) / (time.monotonic() - t0)
                eta_min = (len(todo) - i - 1) / max(rate, 1e-9) / 60
                log(f"进度 {i + 1}/{len(todo)}（成 {n_new} 空 {n_empty} "
                    f"success_false {n_false} 错 {n_err}）"
                    f" {rate * 60:.1f} 期/min ETA {eta_min:.0f}min")
            time.sleep(SLEEP_SECONDS)
    log(f"收官：新增 {n_new}、空期 {n_empty}、success_false {n_false}、"
        f"网络错 {n_err}（重跑即补）；缓存目录 {CACHE}")


if __name__ == "__main__":
    main()
