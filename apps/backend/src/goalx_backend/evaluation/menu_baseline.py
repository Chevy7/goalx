"""
同拍完整菜单基线（quant-data-repair-20261128 票 03 覆盖目标）。

复审口径：运行面有竞彩官方报价的场次，按运行面开球取名义停售锚，逐场回放
归档原文重建锚时挂单（:func:`goalx_backend.data.jc_menu.menu_at_anchor`），
按玩法计「同拍完整菜单」与「锚前 15 分钟内」。11-28 复审用未入库脚本得到
680/230/716/716/228（HAD/HHAD/TTG/CRS/HAFU）；本模块把它落成可重跑的读口。
纯读，不写任何库。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import jc_menu
from goalx_backend.data.jc_menu import AnchorMenu, menu_at_anchor
from goalx_backend.evaluation.replay_clock import sale_stop_ms

MARKETS: tuple[str, ...] = ("had", "hhad", "ttg", "crs", "hafu")
DEFAULT_WINDOW_MS = 15 * 60_000


def _iso_to_ms(value: str) -> int | None:
    """运行库开球串 → epoch 毫秒（经 data 层同一把转换；无时区的串不接受）。"""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return jc_menu.iso_to_ms(value) if parsed.tzinfo is not None else None


def _zero() -> dict[str, int]:
    return {
        "fixtures_with_quotes": 0,
        "menu_at_anchor": 0,
        "on_sale": 0,
        "grid_complete": 0,
        "within_window": 0,
        "single_flagged": 0,
        # 复审口径（更严）：另要求锚前有该玩法的销售状态观测
        "market_status_seen": 0,
        "grid_complete_statused": 0,
        "within_window_statused": 0,
    }


def _count_market(
    menu: AnchorMenu,
    market: str,
    anchor_ms: int,
    window_ms: int,
    cell: dict[str, int],
    *,
    status_seen: bool,
) -> bool:
    """
    一个玩法在锚时的逐级计数。

    宽口径只看挂单本身；复审口径另要求锚前有该玩法的销售状态观测。
    返回是否同拍完整。
    """
    block = menu.market(market)
    if block is None:
        return False
    cell["menu_at_anchor"] += 1
    cell["market_status_seen"] += status_seen
    if block.sale_state != "on_sale":
        return False
    cell["on_sale"] += 1
    if not menu.grid_complete(market):
        return False
    cell["grid_complete"] += 1
    cell["grid_complete_statused"] += status_seen
    within = (
        block.last_seen_at is not None and block.last_seen_at >= anchor_ms - window_ms
    )
    cell["within_window"] += within
    cell["within_window_statused"] += within and status_seen
    if block.single_eligible:
        cell["single_flagged"] += 1
    return True


def _market_status_seen(
    conn: sqlite3.Connection, fixture_id: int, market: str, anchor_ms: int
) -> bool:
    """锚前是否有该玩法自身的销售状态观测（玩法级行；比赛级行不算）。"""
    row = fx_store.latest_sale_status_asof(
        conn, fixture_id, market, fx_store.ms_to_iso(anchor_ms)
    )
    return row is not None and str(row["market_code"] or "") == market


def menu_baseline(
    conn: sqlite3.Connection,
    raw_root: Path,
    *,
    window_ms: int = DEFAULT_WINDOW_MS,
    fixture_ids: set[int] | None = None,
    progress: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """
    逐场在名义停售锚回放原文，按玩法出同拍完整菜单计数。

    返回 ``by_market``（各玩法：母体场数 / 锚时有该玩法 / 在售 / 网格完整 /
    锚前 ``window_ms`` 内 / 单关旗）与逐场明细 ``detail``。没有开球的场
    进 ``excluded_no_kickoff``。
    """
    rows = fx_store.fixtures_with_official_quotes(conn)
    by_market: dict[str, dict[str, int]] = {m: _zero() for m in MARKETS}
    excluded: list[int] = []
    detail: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        fixture_id = int(row["fixture_id"])
        if fixture_ids is not None and fixture_id not in fixture_ids:
            continue
        quoted = {m for m in str(row["markets"] or "").split(",") if m}
        for market in quoted & set(MARKETS):
            by_market[market]["fixtures_with_quotes"] += 1
        kickoff_ms = _iso_to_ms(str(row["kickoff_utc"]))
        if kickoff_ms is None:
            excluded.append(fixture_id)
            continue
        anchor = sale_stop_ms(kickoff_ms)
        menu = menu_at_anchor(conn, raw_root, fixture_id, anchor)
        complete = [
            market
            for market in MARKETS
            if menu is not None
            and _count_market(
                menu,
                market,
                anchor,
                window_ms,
                by_market[market],
                status_seen=_market_status_seen(conn, fixture_id, market, anchor),
            )
        ]
        detail.append(
            {
                "fixture_id": fixture_id,
                "anchor_ms": anchor,
                "complete": complete,
                "skipped": dict(menu.skipped) if menu is not None else {},
                "no_listing": menu is None,
            }
        )
        if progress is not None and index % 100 == 0:
            progress(index)
    return {
        "window_ms": window_ms,
        "fixtures": len(detail),
        "excluded_no_kickoff": excluded,
        "by_market": by_market,
        "detail": detail,
    }
