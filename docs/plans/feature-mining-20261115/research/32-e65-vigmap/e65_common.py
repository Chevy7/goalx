"""E-65 有效抽水地图——共享纯函数库（票 32；prereg-29 E-65 段冻结件）。

**纯描述性零判读门零判决词**（E-62 同款 forking paths 防线）：本库与
消费脚本不跑任何判据、不产任何判决词；「最低抽水格」只列不开票，
候选格待人裁。全部产出标注描述性·禁判读。

冻结口径（prereg-29 E-65 段字面）：

- 逐格（玩法×赔率带×联赛×年）：有效抽水 = Σ(JC 隐含)−1——JC 各玩法
  价面（had/hhad 三腿、ttg 八档）的账面和超出公平账面（归一和=1）的
  超额量；sharp top-8 中位收盘共识为场级公平参照与准入（≥5 书，
  E-55 ``CONSENSUS_MIN_BOOKS`` 同款），不进公式数值（sharp 公平归一
  和=1，Σ(JC)−1 即对公平的超额——prereg 公式字面）。
- 产出=地图+「最低抽水格」清单+名义 13% 偏离度热力+覆盖账。

实现层约定（prereg 未显式钉死处，逐条备案；E-55 e55_common 头注同款）：

1. **JC 价时点**=各玩法**最终 SP**（silver ``jc_sp_change_event`` 轨迹
   末笔有效值）：had/hhad=末笔 h/d/a 全 >1.0 的三元组（hhad 携
   goal_line 只注记不进公式）；ttg=八档各取末笔 sp>1.0、八档齐备才
   成行。哨兵价（≤1.0）照票 05 消费红线读侧自滤，缺腿/缺档行剔除
   入覆盖账。
2. **赔率带**=玩法账面的**热门腿价**（末笔 SP 三腿/八档最小值）分带，
   固定切点 1.50/2.00/2.50/3.50/5.00（(lo, hi] 半开，首带 ≤1.50、
   末带 >5.00）——账面级价格锚（vig 是账面和，带必须锚整账面；
   E-51 热门共识公允概率带先例的 JC 直读版）。
3. **联赛**=canonical（fixture_universe/jc_srct_identity 折 CorpusScope）；
   **年**=北京墙钟开球日历年（fixture kickoff 为北京 naive 墙钟，
   close_alignment 同源；「年」字面=比赛发生年，非赛季标签）。
4. **机械供给门**（与 p 无关，E-55 §4 先例）：桥 linked 行；sharp 共识
   可得（top-8、odds>1.0 全向筛后 ≥5 书）；开球早于分析日（票 05
   消费红线自筛，北京日界）；赛果在案（goals 齐——赛果为票面输入，
   未赛/缺果行不进地图）；JC isCancel 场剔除（桥 meta 注记）。
5. **描述表地板** n≥200（E-51/E-55 描述格同款）：只裁**展示**（排序
   清单与热力表入格线），全格（含 n<200）照落 CSV 工件不藏。
6. 分布统计=均值/中位/p25/p75（线性插值分位，numpy 默认）；名义
   13% 偏离=中位 vig−0.13（热力主维）与均值偏离（CSV 并列）。
"""

from __future__ import annotations

import math
from typing import Any

# —— 复现门金值（票 05 验收面；票 32 跑前重建须逐值命中，fail-loud） ——
GOLD_BOOK_CLOSE_ROWS = 8_470_926  # book_close_alignment 面行数
GOLD_INVALID_ODDS_ROWS = 64  # 哨兵价行（odds ≤1.0，面忠实保留）
GOLD_EQUAL_KICKOFF_PAIRS = 20_941  # published_at == kickoff 的 (sid, 书) 对
GOLD_COVERAGE_MIN = 0.987  # top-8×14 覆盖最小格（票 05 验收线 0.98 同门）

# —— 冻结常数（prereg-29 E-65 段/备案 4） ——
NOMINAL_VIG = 0.13  # 名义抽水带（E-64 同值；偏离度热力基准）
CONSENSUS_MIN_BOOKS = 5  # sharp 共识准入（E-55 §4 供给门槛同款）
SUPPLY_N_FLOOR = 200  # 描述表地板（备案 5：只裁展示不藏格）
ANALYSIS_DAY = "2026-11-15"  # 分析日（北京日界；开球 < 此日才入图）

#: 赔率带切点（备案 2：热门腿价，(lo, hi] 半开）
BAND_EDGES: tuple[float, ...] = (1.50, 2.00, 2.50, 3.50, 5.00)
BAND_LABELS: tuple[str, ...] = (
    "fav≤1.50",
    "1.50-2.00",
    "2.00-2.50",
    "2.50-3.50",
    "3.50-5.00",
    ">5.00",
)

#: ttg 档位全集（s0~s7；jc_silver._TTG_OUTCOMES 同源）
TTG_OUTCOMES: tuple[str, ...] = tuple(str(i) for i in range(8))

#: 玩法清单（票面 bronze had/hhad/ttg）
PLAYTYPES: tuple[str, ...] = ("had", "hhad", "ttg")

#: top-8 书验收面（close_alignment.TOP8_BOOK_NAMES 同集；e55_common 同款）
TOP8_BOOK_NAMES: tuple[str, ...] = (
    "Bet 365",
    "Pinnacle",
    "William Hill",
    "Ladbrokes",
    "Crown",
    "Interwetten",
    "1xBet",
    "Betfair",
)


def book_vig(odds: tuple[float, ...]) -> float:
    """有效抽水=Σ(JC 隐含)−1（账面和超出公平归一和 1 的超额量）。"""
    implied = sum(1.0 / o for o in odds)
    return implied - 1.0


def favourite_odds(odds: tuple[float, ...]) -> float:
    """热门腿价（账面最小 SP；赔率带锚，备案 2）。"""
    return min(odds)


def band_of(fav: float) -> str:
    """热门腿价 → 赔率带标签（(lo, hi] 半开，首带含下沿 ≤1.50）。"""
    for edge, label in zip(BAND_EDGES, BAND_LABELS, strict=False):
        if fav <= edge:
            return label
    return BAND_LABELS[-1]


def year_of(kickoff_naive: str) -> int:
    """北京 naive 开球墙钟 → 日历年（「年」=比赛发生年，备案 3）。"""
    return int(kickoff_naive[:4])


def quantile_linear(sorted_vals: list[float], q: float) -> float:
    """线性插值分位（numpy percentile 默认式；纯实现钉值可测）。"""
    n = len(sorted_vals)
    if n == 0:
        raise ValueError("quantile of empty")
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[int(pos)]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def cell_stats(vigs: list[float]) -> dict[str, float | int]:
    """一格有效抽水分布（n/均值/中位/p25/p75；描述统计零判读）。"""
    ordered = sorted(vigs)
    n = len(ordered)
    return {
        "n": n,
        "mean": sum(ordered) / n,
        "median": quantile_linear(ordered, 0.5),
        "p25": quantile_linear(ordered, 0.25),
        "p75": quantile_linear(ordered, 0.75),
    }


def cell_key(playtype: str, band: str, league: str, year: int) -> tuple[str, str, str, int]:
    """格键（玩法×赔率带×联赛×年；prereg 冻结轴序）。"""
    return (playtype, band, league, year)


def meets_consensus_gate(n_books: int) -> bool:
    """sharp 共识准入（top-8 odds>1.0 筛后 ≥5 书，备案 4）。"""
    return n_books >= CONSENSUS_MIN_BOOKS


def meets_display_floor(n: int) -> bool:
    """描述表地板（n≥200 只裁展示；全格照落 CSV，备案 5）。"""
    return n >= SUPPLY_N_FLOOR


def parse_cancel(meta_json: str | None) -> int:
    """桥 meta JSON → isCancel 旗（缺省 0；JC 取消场剔除，备案 4）。"""
    if not meta_json:
        return 0
    import json  # noqa: PLC0415 局部引（单函数消费，模块头保持零 IO 依赖）

    try:
        meta: Any = json.loads(meta_json)
    except ValueError:
        return 0
    if isinstance(meta, dict) and isinstance(meta.get("is_cancel"), int):
        return meta["is_cancel"]
    return 0
