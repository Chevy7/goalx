"""
语料域纯静态常量：CorpusScope 中文联赛 ↔ fdhist 联赛码 + gold era 断点。

零仓库内依赖的叶子模块。定义唯一落点在此；``corpus_gate``（门①映射
单一真相源）与 ``gold``（era 常量唯一落点）再导出保持各自公共面不变。
下层消费面（evaluation 等，importlinter 分层在 data.ingest 之下）经本
模块引——corpus_gate/gold 传递依赖 data.ingest，对下层不可达。
"""

from __future__ import annotations

from typing import Literal

CompetitionLiquidityTier = Literal["tier1", "corpus_secondary", "non_core"]

#: 一线高流动性核心赛事（五大联赛 + 欧冠/欧罗巴；MD-07 基准 σ_p ×1.00）
TIER1_COMPETITIONS: frozenset[str] = frozenset(
    {"英超", "西甲", "德甲", "意甲", "法甲", "欧冠杯", "欧罗巴杯"}
)

#: 赛事流动性分层 σ_p 异方差乘数（严格单调：tier1 < corpus_secondary < non_core）
COMPETITION_SIGMA_MULTIPLIER: dict[CompetitionLiquidityTier, float] = {
    "tier1": 1.00,
    "corpus_secondary": 1.25,
    "non_core": 1.50,
}

# CorpusScope 中文联赛 ↔ fdhist 联赛码（ADR-0010：15 项中 11 项重叠，
# 门①场次对账的重叠联赛全集）
LEAGUE_TO_FD: dict[str, str] = {
    "英超": "E0",
    "西甲": "SP1",
    "德甲": "D1",
    "意甲": "I1",
    "法甲": "F1",
    "英冠": "E1",
    "荷甲": "N1",
    "葡超": "P1",
    "土超": "T1",
    "比甲": "B1",
    "苏超": "SC0",
}
FD_TO_LEAGUE = {code: name for name, code in LEAGUE_TO_FD.items()}

#: FD 11 联赛中 PropLine 免费层实际提供赛事端点（非 404 unknown_sport）的 7 项顶级联赛
PROPLINE_FD_LEAGUES: frozenset[str] = frozenset(
    {"英超", "西甲", "德甲", "意甲", "法甲", "荷甲", "葡超"}
)

# CorpusScope 15 联赛名全集（ADR-0010 定案 1；定义唯一落点在此——
# data.ingest（srct 日页匹配）与 evaluation（U11 信号③联赛构成读数，
# edge-deep 票 13）两侧都要消费，importlinter 分层两侧可达的零依赖叶子；
# srct.CORPUS_SCOPE 自本常量再导出保持既有公共面不变）。
CORPUS_SCOPE_LEAGUES: tuple[str, ...] = (
    "英超",
    "西甲",
    "德甲",
    "意甲",
    "法甲",
    "英冠",
    "荷甲",
    "葡超",
    "土超",
    "比甲",
    "苏超",
    "瑞超",
    "挪超",
    "欧冠杯",
    "欧罗巴杯",
)

# 亚太与黄金早场在售窗核心赛事（独立于静态 15 项欧洲 CorpusScope，绝不污染
# 历史回测分母与 11 项 fdhist 门①对账）。
APAC_EARLY_WINDOW_LEAGUES: tuple[str, ...] = (
    "日职联",
    "日职乙",
    "韩K联",
    "澳超",
    "亚冠精英",
)
LIVE_EXTENDED_SCOPE_LEAGUES: tuple[str, ...] = (
    CORPUS_SCOPE_LEAGUES + APAC_EARLY_WINDOW_LEAGUES
)
APAC_RAW_LABELS: dict[str, str] = {
    "日职": "日职联",
    "日乙": "日职乙",
    "日职乙附": "日职乙",
    "韩职": "韩K联",
    "韩K联冠": "韩K联",
    "韩K联降": "韩K联",
    "澳洲甲": "澳超",
    "澳洲甲附": "澳超",
    "亚冠杯": "亚冠精英",
}

# CorpusScope 名 ↔ 源T 日页**原始赛事标签**（已确认的同赛事字面差；续修
# 批 2）。日页解析按原始标签过滤后归一为 scope 名——fixture_universe.league
# 恒为 scope 名（与 fdhist/竞彩侧规范名一致）；day_catalog 不经此过滤，
# 保留原始标签。女足/次级标签（瑞典女超/瑞典甲）绝不并入。
SCOPE_RAW_LABELS: dict[str, tuple[str, ...]] = {
    "瑞超": ("瑞典超",),  # 审计根因：日页标签「瑞典超」，scope 清单字面「瑞超」
}
RAW_LABEL_TO_SCOPE: dict[str, str] = {
    raw: name for name, raws in SCOPE_RAW_LABELS.items() for raw in raws
}

# 竞彩联赛名（leagueAbbName；运行面 competitions.name 就是它）↔ CorpusScope 赛事名
# 的跨源词形差（运行面赛事门的对齐表，ADR-0012 2026-11-30 修订）。只登记「能对
# 上且不产生歧义」的对：研究目录全量分布实测（72,119 场 121 联赛）scope 内 15 项
# 全部直名，仅欧冠/欧罗巴两个词形差一字；运行面 2026-11-30 只读普查 450 条链里
# 跨词形的同样只有这两对。「欧联」从未作为实际上架名出现（jc_calculator 保留的
# 兼容别名），指向无歧义，一并登记以免被读成另一赛事。未登记的源侧标签由
# 赛事门按「不可比」处理（不否决），不在这里做前缀/模糊并入。
JC_LEAGUE_ALIASES: dict[str, str] = {
    "欧冠": "欧冠杯",
    "欧罗巴": "欧罗巴杯",
    "欧联": "欧罗巴杯",
}

#: 竞彩联赛名 → 源T 目录标签元组（单点真源；由 data.mapping 与
#: data.jc_srct_identity 共同消费，避免跨包反向依赖）。
JC_LEAGUE_TO_CATALOG: dict[str, tuple[str, ...]] = {
    # —— 15 项 CorpusScope 内的两个跨源词形（v1 同款）——
    "瑞超": ("瑞典超",),
    "欧冠": ("欧冠杯",),
    "欧罗巴": ("欧罗巴杯",),
    # —— 高量缺口联赛（队名重叠 ≥8 实证）——
    "日职": ("日职联",),
    "美职": ("美职业", "美职业附"),
    "巴甲": ("巴西甲",),
    "墨超": ("墨西联秋", "墨西联春", "墨西联附"),
    "沙职": ("沙特联",),
    "圣保罗锦": ("巴圣锦标", "巴圣锦标附"),
    "解放者杯": ("解放者杯", "自由杯"),
    "澳超": ("澳超", "澳洲甲", "澳洲甲附"),
    "智利甲": ("智利甲", "智利甲春", "智利甲秋", "智利甲附"),
    "亚冠精英": ("亚冠精英", "亚冠杯"),
    "国冠杯": ("国际冠军杯",),
    "公开赛杯": ("美公开赛",),
    "欧协联": ("欧协联", "欧会杯"),
    "中北美冠": ("美冠杯",),
    "荷乙": ("荷乙", "荷乙附"),
    "苏足总杯": ("苏总杯",),
    "比甲": ("比甲", "比甲附"),
    "女欧洲杯": ("女欧国杯",),
    "联合会杯": ("洲际杯",),
    "荷甲": ("荷甲", "荷甲附"),
    "欧超杯": ("欧超杯", "超霸杯"),
    "葡萄牙杯": ("葡杯",),
    "东亚锦": ("东亚杯",),
    "英甲": ("英甲", "英甲附"),
    "日乙": ("日职乙", "日职乙附"),
    "韩职": ("韩K联", "韩K联冠", "韩K联降"),
    "澳杯": ("澳足总",),
    "澳大利亚杯": ("澳足总",),
    "英社区盾": ("英社盾",),
    "俄罗斯杯": ("俄杯",),
    "英乙": ("英乙", "英乙附"),
    "东南亚锦": ("东南锦",),
    "优胜者杯": ("南美超杯",),
    "国际赛": ("国际友谊", "FIFA系列赛"),
    "法乙": ("法乙", "法乙升", "法乙附"),
    "德乙": ("德乙", "德乙降"),
    # —— 杯赛词形差——
    "英联赛杯": ("英联杯",),
    "日联赛杯": ("日联杯",),
    "日天皇杯": ("日皇杯",),
    "意大利杯": ("意杯",),
    "西国王杯": ("西杯",),
    "葡联赛杯": ("葡联杯",),
    "法联赛杯": ("法联杯",),
    "苏联赛杯": ("苏联杯",),
    "英锦标赛": ("英锦赛",),
    "俱世界杯": ("世俱杯",),
    "金杯赛": ("美金杯",),
    "俱乐部杯": ("南球杯", "自由杯"),
    "俱乐部赛": ("球会友谊",),
    # —— 国家队面 ——
    "世预赛": (
        "亚洲预选",
        "北美预选",
        "南美预选",
        "欧洲预选",
        "非洲预选",
        "大洋预选",
        "沙世亚预",
        "沙世欧预",
        "沙世非预",
    ),
    "欧预赛": ("欧洲预选",),
    "欧锦赛21": ("欧青U21", "欧青U21外"),
    "亚洲杯23": ("亚青U23", "亚洲杯U23"),
    "世界杯20": ("世青杯",),
}


def league_targets(league_jc: str) -> tuple[str, ...]:
    """JC 联赛名 → 目录标签元组（不在改名词表=直名精确匹配单元素）。"""
    return JC_LEAGUE_TO_CATALOG.get(league_jc, (league_jc,))


# fd 联赛码 → Transfermarkt 联赛码（票 18 TM 采集范围，CorpusScope 重叠
# 11 项；常量唯一落点在此——data 主链消费（coach_changes/pedigree）不得
# 传递依赖 data.ingest，importlinter 分层契约）
TM_LEAGUES: dict[str, str] = {
    "E0": "GB1",
    "E1": "GB2",
    "SP1": "ES1",
    "D1": "L1",
    "I1": "IT1",
    "F1": "FR1",
    "N1": "NL1",
    "P1": "PO1",
    "T1": "TR1",
    "B1": "BE1",
    "SC0": "SC1",
}

# gold 时代分层断点（backtest-decade spec 实现决策：集中一处，下游只读
# era 字段）。断点 = 1x2 轨迹起点季（实测 2023-24 起步 115 场/2024-25
# 全季 4,491 场）；含该季起 = trajectory 时代。
ERA_TRAJECTORY_SEASON = "2023-24"
ERA_PSC_PROXY = "psc_proxy"
ERA_TRAJECTORY = "trajectory"


def scope_label_of(
    league: str, scope: tuple[str, ...] = CORPUS_SCOPE_LEAGUES
) -> str | None:
    """
    日页/当期班原始赛事标签 → 范围内的赛事名；不在范围=None。

    先按赛事名精确匹配，再查已登记的同义原标签（如「瑞典超」→「瑞超」）。住本叶子
    模块：ingest.srct.scope_label 与 evaluation 侧的覆盖审计共用同一判据，下层不必
    上翻到 data.ingest（分层契约）。
    """
    name = league.strip()
    if name in scope:
        return name
    canonical = RAW_LABEL_TO_SCOPE.get(name)
    return canonical if canonical is not None and canonical in scope else None


def apac_early_label_of(league: str) -> str | None:
    """
    亚太早场在售窗原始赛事标签 → 规范赛事名；不在扩围清单=None。

    仅覆盖男足主力早场及已登记的源T/竞彩字面变体，绝不通过前缀模糊并入女足或杯赛。
    """
    name = league.strip()
    if name in APAC_EARLY_WINDOW_LEAGUES:
        return name
    return APAC_RAW_LABELS.get(name)


def classify_competition_liquidity_tier(
    competition: str, db_tier: str | None = None
) -> CompetitionLiquidityTier:
    """
    Classify competition liquidity tier for heteroskedastic ``σ_p`` (MD-07 / Ex-5).

    Normalized through ``JC_LEAGUE_ALIASES``, ``scope_label_of``, and
    ``apac_early_label_of`` so aliases like ``欧冠`` / ``欧联`` / ``瑞典超`` /
    ``日职`` / ``澳洲甲`` map cleanly.
    """
    cleaned = competition.strip()
    canonical = JC_LEAGUE_ALIASES.get(cleaned, cleaned)
    scoped = scope_label_of(canonical)
    if canonical in TIER1_COMPETITIONS or scoped in TIER1_COMPETITIONS:
        return "tier1"
    if db_tier == "tier1":
        return "tier1"
    if scoped is not None or apac_early_label_of(canonical) is not None:
        return "corpus_secondary"
    return "non_core"
