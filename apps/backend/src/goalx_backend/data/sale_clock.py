"""竞彩销售日与固定停售锚（纯函数叶子模块，供 data/gold 与 evaluation 共用）。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))

#: 销售日起售界（票 09 考据 ~11:30；fixtures.SALE_WINDOW_DEFAULT_OPEN 同源值）
SALE_DAY_OPEN = time(11, 30)
#: 销售日收市界（票 09 考据 ~22:00；fixtures.SALE_WINDOW_DEFAULT_CLOSE 同源值）
SALE_DAY_CLOSE = time(22, 0)
#: 晚间场临场停售提前量（票 09 probe：显式停售提前量最小档 ≤1h）
INPLAY_LEAD_MS = 3_600_000


def sale_day_of(kickoff_ms: int) -> date:
    """Kickoff 所属销售日（北京墙钟 <起售界 ⇒ 前一自然日=凌晨场前夜销售）。"""
    wall = datetime.fromtimestamp(kickoff_ms / 1000, tz=BEIJING)
    if wall.time() >= SALE_DAY_OPEN:
        return wall.date()
    return wall.date() - timedelta(days=1)


def sale_stop_ms(kickoff_ms: int) -> int:
    """
    固定停售锚 t_stop（kickoff 的纯函数；决策锚=竞彩停售非开球）。

    = min(开球 − 临场提前量, 销售日 22:00 收市)。
    """
    sale_day = sale_day_of(kickoff_ms)
    close_ms = int(
        datetime.combine(sale_day, SALE_DAY_CLOSE, tzinfo=BEIJING).timestamp() * 1000
    )
    return min(kickoff_ms - INPLAY_LEAD_MS, close_ms)
