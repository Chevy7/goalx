"""
同拍完整菜单基线（quant-data-repair-20261128 票 03 覆盖目标）。

复审口径：运行面有竞彩官方报价的场次，按运行面开球取名义停售锚，逐场回放
归档原文重建锚时挂单（:func:`goalx_backend.data.jc_menu.menu_at_anchor`），
按玩法计「同拍完整菜单」与「锚前 15 分钟内」。11-28 复审用未入库脚本得到
680/230/716/716/228（HAD/HHAD/TTG/CRS/HAFU），其中 15 分钟内
217/170/229/229/168；本模块把它落成可重跑的读口。纯读，不写任何库。

两个「窗口内」列是两个定义，别混用：

- ``within_window``：锚时挂单那份抓取的时刻距锚 ≤ 窗（上一批的口径）；
- ``within_window_review``：复审口径——锚前**最后一条玩法级销售状态行**的时刻
  距锚 ≤ 窗（闭区间，下界由「不晚于锚」保证）。

两列在多数场上同值（状态行与挂单同出一拍）。上一批对不上复审的全部差额
（HAD 255 对 217，其余玩法各差 39）**不是定义差，是测量时点差**：复审在
2026-11-28 17:01 跑，当时另有 38–39 场的停售锚还没到、销售仍在进行，最后
一条状态行落在锚前三小时开外；到上一批重跑时这些场已停售，状态行自然靠近
锚。要复现复审那一列，把 ``as_of_ms``（测量时点）钉在复审时刻——晚于它的
抓取与状态行不算证据，母体不变、窗口列回到复审读数。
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
        # 复审「其中锚前 15 分钟内」：最后一条玩法级状态行距锚 ≤ 窗
        "within_window_review": 0,
    }


def _count_market(
    menu: AnchorMenu,
    market: str,
    anchor_ms: int,
    window_ms: int,
    cell: dict[str, int],
    *,
    status_row: sqlite3.Row | None,
) -> tuple[bool, int | None, bool]:
    """
    一个玩法在锚时的逐级计数。

    宽口径只看挂单本身；复审口径另要求锚前有该玩法的销售状态观测。
    返回 (是否同拍完整, 该玩法最后一条状态行的时刻 ms, 复审窗口内)。
    """
    block = menu.market(market)
    if block is None:
        return False, None, False
    status_at = (
        jc_menu.iso_to_ms(str(status_row["observed_at"]))
        if status_row is not None
        else None
    )
    cell["menu_at_anchor"] += 1
    cell["market_status_seen"] += status_row is not None
    if block.sale_state != "on_sale":
        return False, status_at, False
    cell["on_sale"] += 1
    if not menu.grid_complete(market):
        return False, status_at, False
    cell["grid_complete"] += 1
    within = (
        block.last_seen_at is not None and block.last_seen_at >= anchor_ms - window_ms
    )
    cell["within_window"] += within
    if status_row is None:
        return True, status_at, False
    cell["grid_complete_statused"] += 1
    cell["within_window_statused"] += within
    # 单关旗按复审定义取结构化玩法级状态行（原文里有开关但没落行的场不计）
    if status_row["single_eligible"]:
        cell["single_flagged"] += 1
    within_review = status_at is not None and 0 <= anchor_ms - status_at <= window_ms
    cell["within_window_review"] += within_review
    return True, status_at, within_review


def menu_baseline(
    conn: sqlite3.Connection,
    raw_root: Path,
    *,
    window_ms: int = DEFAULT_WINDOW_MS,
    fixture_ids: set[int] | None = None,
    progress: Callable[[int], None] | None = None,
    as_of_ms: int | None = None,
) -> dict[str, Any]:
    """
    逐场在名义停售锚回放原文，按玩法出同拍完整菜单计数。

    返回 ``by_market``（各玩法：母体场数 / 锚时有该玩法 / 在售 / 网格完整 /
    两个窗口列 / 单关旗）与逐场明细 ``detail``（含各玩法最后一条玩法级状态行
    的时刻）。没有开球的场进 ``excluded_no_kickoff``。

    ``as_of_ms`` 是测量时点（缺省不设=现在）：晚于它的抓取与销售状态行不是
    证据，钉在复审时刻即复现复审快照（见模块说明）。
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
        seen_until = anchor if as_of_ms is None else min(anchor, as_of_ms)
        as_of_iso = fx_store.ms_to_iso(seen_until)
        menu = menu_at_anchor(conn, raw_root, fixture_id, anchor, as_of_ms=as_of_ms)
        complete: list[str] = []
        in_review_window: list[str] = []
        status_at: dict[str, int | None] = {}
        for market in MARKETS:
            if menu is None:
                continue
            status_row = fx_store.latest_market_status_asof(
                conn, fixture_id, market, as_of_iso
            )
            done, seen_at, within_review = _count_market(
                menu,
                market,
                anchor,
                window_ms,
                by_market[market],
                status_row=status_row,
            )
            status_at[market] = seen_at
            if done:
                complete.append(market)
            if within_review:
                in_review_window.append(market)
        detail.append(
            {
                "fixture_id": fixture_id,
                "anchor_ms": anchor,
                "complete": complete,
                "skipped": dict(menu.skipped) if menu is not None else {},
                "no_listing": menu is None,
                # 各玩法最后一条玩法级状态行的时刻（None=锚前没有行）
                "status_at_ms": status_at,
                "within_window_review": in_review_window,
            }
        )
        if progress is not None and index % 100 == 0:
            progress(index)
    return {
        "window_ms": window_ms,
        "as_of_ms": as_of_ms,
        "fixtures": len(detail),
        "excluded_no_kickoff": excluded,
        "by_market": by_market,
        "detail": detail,
    }
