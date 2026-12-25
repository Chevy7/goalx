"""市场参考常量：选项网格与联赛分层（settlement 与 migrations 共用）。"""

from __future__ import annotations

from collections.abc import Iterable

# 竞彩单注基础票面金额与分玩法串关上限 / 单票赔付封顶（W0-3 Bug 4）
BASE_TICKET_YUAN = 2
MARKET_MAX_PARLAY_LEGS: dict[str, int] = {
    "crs": 4,
    "ttg": 6,
    "hafu": 6,
    "had": 8,
    "hhad": 8,
}


def max_parlay_legs_for_markets(markets: Iterable[str]) -> int:
    """组合串关最高腿数 = 票内各玩法上限的最小值（crs≤4, ttg/hafu≤6, had/hhad≤8）。"""
    caps = [MARKET_MAX_PARLAY_LEGS.get(m, 8) for m in markets]
    return min(caps) if caps else 8


def single_ticket_payout_cap(n_live_legs: int) -> int | None:
    """
    竞彩单注（¥2 基础票面）赔付封顶（官方规则，W0-3 Bug 4）：

    - 2–3 场过关：¥200,000
    - 4–5 场过关：¥500,000
    - 6 场及以上过关：¥1,000,000
    - 单关（≤1 场有效）：无过关单注封顶（返回 None）
    """
    if n_live_legs <= 1:
        return None
    if n_live_legs <= 3:  # noqa: PLR2004
        return 200_000
    if n_live_legs <= 5:  # noqa: PLR2004
        return 500_000
    return 1_000_000


# 竞彩比分（crs/goals4）精确比分集合（28 个，取自官方网关实际盘口）——
# 不在集合内的高比分落入「其他」档。
CRS_AWAY_RANGE: tuple[tuple[int, int], ...] = (
    (0, 5),
    (1, 5),
    (2, 5),
    (3, 3),
    (4, 2),
    (5, 2),
)
CRS_EXACT_SCORES: tuple[tuple[int, int], ...] = tuple(
    (home, away) for home, max_away in CRS_AWAY_RANGE for away in range(max_away + 1)
)

# 胜平负三向选项编码（全仓唯一出处；各模块从这里导入）
SELECTIONS: tuple[str, ...] = ("h", "d", "a")

# 进球类玩法选项网格（票 wb-04，与 sporttery 解析/矩阵视图同键）：
# ttg 八档 0..7+（"7" 归并尾部）；crs 28 精确比分 + 胜/平/负"其他"三档。
# 顺序即官方展示顺序（视图与页面渲染共用；矩阵 crs() 的键序与此一致）。
TTG_SELECTIONS: tuple[str, ...] = tuple(str(n) for n in range(8))
CRS_OTHER_SELECTIONS: tuple[str, ...] = ("h_other", "d_other", "a_other")
CRS_SELECTIONS: tuple[str, ...] = (
    tuple(f"{home}:{away}" for home, away in CRS_EXACT_SCORES) + CRS_OTHER_SELECTIONS
)

# 进球类玩法（MarketGroup 进球类；半全场暂不呈现，spec 工作台 v2）
GOALS_MARKETS: tuple[str, ...] = ("ttg", "crs")

# 竞彩五池玩法码（sporttery poolList 池码全集，edge-audit 票 14 单源）：
# 玩法资格链（在售/单关逐玩法判定）与采集请求参数（sporttery.POOL_CODES）
# 共用一处置——两处硬写会漂（采集侧原 POOL_CODES 同集同序）。
JC_POOL_MARKETS: tuple[str, ...] = ("had", "hhad", "crs", "ttg", "hafu")

# 非 had 池玩法码（sporttery 资格校验与市场行分派共用——两处硬写会漂）
NON_HAD_POOL_MARKETS: tuple[str, ...] = ("hhad", "hafu", *GOALS_MARKETS)


# goals4（四场进球）档位码闭集（票 10 单源）：每场主/客各 0/1/2/3+ 档，
# 3+ 聚尾。betting 构票校验与 settlement 档位判定共用——两处各自硬写会漂。
GOALS4_CODES = frozenset(f"{side}{band}" for side in ("h", "a") for band in range(4))

# 任9/14场 官方池码闭集（票 08 单源，与 GOALS4_CODES 同住所）：3=胜
# 1=平 0=负——betting 池票载荷守卫消费，两处硬写会漂。
POOL_HAD_CODES = frozenset({"3", "1", "0"})

# 半全场选项闭集（半场×全场三向九码；hafu 与 htft6 同码空间）
HAFU_SELECTIONS: tuple[str, ...] = tuple(
    f"{half}{full}" for half in "hda" for full in "hda"
)

# 腿级市场闭集与各市场选项闭集（审计批B #7 单源）：与 settlement
# 判定面对齐，api 载荷校验消费——闭集外市场结算记
# unsupported_market → hit=None → 注永远 open 每批重扫不收敛；闭集外
# 选择在 had 下静默记输进台账，故入口直接拒收。
LEG_MARKETS = frozenset(
    {"had", "hhad", "crs", "ttg", "hafu", "htft6", "ttt14", "pick9", "goals4"}
)
LEG_SELECTIONS: dict[str, frozenset[str]] = {
    "had": frozenset(SELECTIONS),
    "hhad": frozenset(SELECTIONS),
    "crs": frozenset(CRS_SELECTIONS),
    "ttg": frozenset(TTG_SELECTIONS),
    "hafu": frozenset(HAFU_SELECTIONS),
    "htft6": frozenset(HAFU_SELECTIONS),
    "ttt14": POOL_HAD_CODES,
    "pick9": POOL_HAD_CODES,
    "goals4": GOALS4_CODES,
}

# 竞彩五玩法 SP 源行档位键（getFixedBonusV1 oddsHistory 各玩法 List 的行键；
# 全仓唯一出处——data/ingest/jc 采集、jc_silver 物化、evaluation/jc_overround
# 末笔 Σ(1/SP) 同源引用；had/hhad 共用三格键）
HAD_KEYS: tuple[str, ...] = ("h", "d", "a")
TTG_KEYS: tuple[str, ...] = tuple(f"s{i}" for i in range(8))
HAFU_KEYS: tuple[str, ...] = ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa")
CRS_KEYS: tuple[str, ...] = (
    "s-1sh",
    "s-1sd",
    "s-1sa",
    "s00s00",
    "s00s01",
    "s00s02",
    "s00s03",
    "s00s04",
    "s00s05",
    "s01s00",
    "s01s01",
    "s01s02",
    "s01s03",
    "s01s04",
    "s01s05",
    "s02s00",
    "s02s01",
    "s02s02",
    "s02s03",
    "s02s04",
    "s02s05",
    "s03s00",
    "s03s01",
    "s03s02",
    "s03s03",
    "s04s00",
    "s04s01",
    "s04s02",
    "s05s00",
    "s05s01",
    "s05s02",
)
KEYS_BY_PLAY: dict[str, tuple[str, ...]] = {
    "had": HAD_KEYS,
    "hhad": HAD_KEYS,
    "ttg": TTG_KEYS,
    "crs": CRS_KEYS,
    "hafu": HAFU_KEYS,
}
