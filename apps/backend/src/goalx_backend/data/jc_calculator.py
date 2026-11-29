"""
竞彩计算器载荷的纯解析（getMatchCalculatorV1.qry 的 payload → ParsedMatch）。

住 data 层叶子：解析是「把官方载荷读成报价/状态」的领域规则，不含网络与
入库。采集用例（data.ingest.sporttery）与同锚菜单回放（data.jc_menu）、整票
准入（betting.saleable）共用同一份——后者在分层契约里位于 data.ingest 之下，
不能反向依赖采集编排（ADR-0008；quant-data-repair 票 03 落地时从 sporttery 抽出）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from goalx_backend.markets import GOALS_MARKETS, JC_POOL_MARKETS, NON_HAD_POOL_MARKETS
from goalx_backend.models import Tier

CST = timezone(timedelta(hours=8))  # 竞彩官方时区：北京时间
# 五池玩法码单源（markets.JC_POOL_MARKETS，edge-audit 票 14）：请求参数
# 与玩法资格链共用一处定义——此前此处自持元组，两处硬写会漂。
POOL_CODES = JC_POOL_MARKETS
# v3（票 38）：had 单固补 poolList 池级解析（v2 会把 poolList single=1 的
# 场次误记为非单固）；重解析历史证据时以本版本为准。
# v5（edge-audit 票 14）：hhad/hafu 市场行落库（玩法资格链前向数据面）。
PARSE_VERSION = "sporttery_calculator_v5"  # v4=票09 sellStatus 语义修正

# sellStatus 原始值 → 内部状态（票 09 语义修正，2026-10-29 考据实证）：
# 计算器端点只列在售场次（49 份 raw×845 行 matchStatus 全='Selling'）；
# 原值 1=在售（18-20 点拍当晚场+次日预售场）、2=未开售（10 点拍开售前）、
# 0 从未出现（停售场直接从列表消失）。旧映射 {"0":on_sale,"1":stopped}
# 语义反转——历史错行修正走 repair_sale_status_semantics。未列出值仍
# 保守 unknown（票 35 纪律不放松）。
SELL_STATUS_MAP: dict[str, str] = {"1": "on_sale", "2": "not_on_sale"}


# 竞彩联赛缩写 → (Odds API sport key, tier)（票 17：Tier 1=五大+欧冠+欧联）
# "欧罗巴"=JC 实际上架名（主库 competitions 实证；"欧联"键保留兼容别名——
# 2026-09-22 前单一"欧联"键从未命中，票 17 声明的欧联 Tier1 覆盖一直失效）
LEAGUE_MAP: dict[str, tuple[str, Tier]] = {
    "英超": ("soccer_epl", Tier.TIER1),
    "西甲": ("soccer_spain_la_liga", Tier.TIER1),
    "意甲": ("soccer_italy_serie_a", Tier.TIER1),
    "德甲": ("soccer_germany_bundesliga", Tier.TIER1),
    "法甲": ("soccer_france_ligue_one", Tier.TIER1),
    "欧冠": ("soccer_uefa_champs_league", Tier.TIER1),
    "欧联": ("soccer_uefa_europa_league", Tier.TIER1),
    "欧罗巴": ("soccer_uefa_europa_league", Tier.TIER1),
    "荷甲": ("soccer_netherlands_eredivisie", Tier.TIER2),
    "欧协联": ("soccer_uefa_europa_conference_league", Tier.TIER2),
    "法乙": ("soccer_france_ligue_two", Tier.TIER2),
    "西乙": ("soccer_spain_segunda_division", Tier.TIER2),
    "意乙": ("soccer_italy_serie_b", Tier.TIER2),
    "德乙": ("soccer_germany_bundesliga2", Tier.TIER2),
    "德国杯": ("soccer_germany_dfb_pokal", Tier.TIER2),
    # 2026-09-22 用户裁决"也一起采集，如果有的话"：JC 常见联赛扩覆盖
    # （票 53）。实探可用性——PropLine 有：日职/美职/巴甲/挪超/瑞超/葡超/
    # 解放者杯（免费 1000/日）；仅 The Odds API 有：韩职/英冠/英联赛杯
    # （oddsapi 冻结范围 +韩职/英冠，月预算 480 可承受 8 sport×2拍）；
    # 英锦标赛/日乙/荷乙/芬超/亚运/亚冠 两源皆无，不映射（诚实缺口）。
    "日职": ("soccer_japan_j_league", Tier.TIER2),
    "美职": ("soccer_usa_mls", Tier.TIER2),
    "巴甲": ("soccer_brazil_campeonato", Tier.TIER2),
    "挪超": ("soccer_norway_eliteserien", Tier.TIER2),
    "瑞超": ("soccer_sweden_allsvenskan", Tier.TIER2),
    "葡超": ("soccer_portugal_primeira_liga", Tier.TIER2),
    "解放者杯": ("soccer_conmebol_copa_libertadores", Tier.TIER2),
    "韩职": ("soccer_korea_kleague1", Tier.TIER2),
    "英冠": ("soccer_efl_champ", Tier.TIER2),
    "英联赛杯": ("soccer_england_efl_cup", Tier.TIER2),
}


@dataclass
class MarketQuote:
    """一个市场在某时点的全部报价。"""

    market_code: str
    captured_at: str
    goal_line: str | None = None
    single: bool | None = None
    prices: dict[str, float] = field(default_factory=dict)


@dataclass
class ParsedMatch:
    """一场竞彩比赛的采集结果。"""

    source_match_id: str
    business_date: str
    code: str
    league: str
    league_all_name: str
    home_team: str
    away_team: str
    kickoff_utc: str
    is_single: bool
    markets: list[MarketQuote]
    sell_status_raw: str | None = None
    pool_single: dict[str, bool | None] = field(default_factory=dict)

    @property
    def sale_state(self) -> str:
        """销售状态（端点只列在售场次；1=在售、2=未开售，未列出值保守 unknown）。"""
        if self.sell_status_raw is None:
            return "on_sale"
        return SELL_STATUS_MAP.get(self.sell_status_raw, "unknown")

    def had_single_eligible(self) -> bool | None:
        """
        Had 单固资格（票 38）。

        poolList 池级 single 优先（实测唯一可靠来源，与市场块冲突时以其
        为准——票 38 裁决）→ 市场块 single（防御保留，实测恒缺）→
        比赛级否决（bettingSingle=0 → False）→ None。
        """
        if "had" in self.pool_single:
            return self.pool_single["had"]
        for quote in self.markets:
            if quote.market_code == "had" and quote.single is not None:
                return quote.single
        return None if self.is_single else False

    def pool_single_eligible(self, market_code: str) -> bool | None:
        """
        非 had 池（ttg/crs/hhad/hafu）单固资格（hhad/hafu 票 14 接入）。

        市场块 single 优先（实测恒缺，防御性保留）→ poolList 各池 single
        （实测唯一可靠来源）→ 比赛级否决（bettingSingle=0 → False）→ None。
        hhad/hafu 市场行自此落库（前向生效）：此前无行时代的单关资格按
        未知处理（消费方 fail-closed），历史不回扫补判。
        """
        if market_code not in NON_HAD_POOL_MARKETS:
            raise ValueError(f"非池级单固玩法: {market_code}")
        for quote in self.markets:
            if quote.market_code == market_code and quote.single is not None:
                return quote.single
        if market_code in self.pool_single:
            return self.pool_single[market_code]
        return None if self.is_single else False


_CRS_OTHER_KEYS = {"s1sh": "h_other", "s1sd": "d_other", "s1sa": "a_other"}
_CRS_KEY_LENGTH = 6


def _cst_to_utc(date_str: str, time_str: str) -> str:
    """把官方北京时间字段转成 UTC ISO 串。"""
    naive = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M:%S")
    return naive.replace(tzinfo=CST).astimezone(UTC).isoformat()


def _parse_crs_key(key: str) -> str | None:
    """Crs 键 → 规范选项编码（s02s01→2:1；s1sh→h_other）。"""
    if key in _CRS_OTHER_KEYS:
        return _CRS_OTHER_KEYS[key]
    if len(key) == _CRS_KEY_LENGTH and key.startswith("s") and "s" in key[1:]:
        home, away = key[1:].split("s")
        if home.isdigit() and away.isdigit():
            return f"{int(home)}:{int(away)}"
    return None


def _fill_had_prices(quote: MarketQuote, market_code: str, raw: dict[str, Any]) -> None:
    """胜平负/让球胜平负的 h/d/a 报价。"""
    if market_code in ("had", "hhad"):
        for selection in ("h", "d", "a"):
            _add_price(quote.prices, selection, raw.get(selection))


def _fill_grid_prices(
    quote: MarketQuote, market_code: str, raw: dict[str, Any]
) -> None:
    """ttg（s0..s7）与 hafu（两字母）的网格报价。"""
    if market_code == "ttg":
        for n in range(8):
            _add_price(quote.prices, str(n), raw.get(f"s{n}"))
    elif market_code == "hafu":
        for half in ("h", "d", "a"):
            for full in ("h", "d", "a"):
                _add_price(quote.prices, f"{half}{full}", raw.get(f"{half}{full}"))


def _parse_market(market_code: str, raw: dict[str, Any]) -> MarketQuote | None:
    """解析单个玩法块；无有效报价返回 None。"""
    captured = _cst_to_utc(str(raw["updateDate"]), str(raw["updateTime"]))
    quote = MarketQuote(market_code=market_code, captured_at=captured)
    if market_code == "crs":
        for key, value in raw.items():
            if key.endswith("f") or key in ("goalLine", "goalLineValue", "id"):
                continue
            selection = _parse_crs_key(str(key))
            if selection is None:
                continue
            _add_price(quote.prices, selection, value)
    else:
        _fill_had_prices(quote, market_code, raw)
        _fill_grid_prices(quote, market_code, raw)
    if market_code == "hhad":
        quote.goal_line = raw.get("goalLine") or None
    single_raw = str(raw.get("single"))
    if single_raw == "1":
        quote.single = True
    elif single_raw == "0":
        quote.single = False
    # 缺失/未知值 → None：单固资格未知，不伪造（票 35）
    return quote if quote.prices else None


def _add_price(prices: dict[str, float], selection: str, value: object) -> None:
    """把官方字符串赔率转 float 落入 prices（无效值忽略）。"""
    if value is None:
        return
    try:
        odds = float(str(value))
    except ValueError:
        return
    if odds > 1.0:
        prices[selection] = odds


def _parse_pool_single(sub_match: dict[str, Any]) -> dict[str, bool | None]:
    """
    各池（poolList）单固资格 → ``{pool_code: True/False/None}``（票 wb-04）。

    实测 payload 的市场块（had/ttg/crs/...）恒缺 ``single`` 字段，
    poolList 的 ``single``（int 1/0）是单固资格唯一可靠来源；未列出的
    池不进字典（调用方继续走市场块/比赛级否决规则）。ttg/crs 与 had
    （票 38）共用本解析。
    """
    out: dict[str, bool | None] = {}
    pools: list[dict[str, Any]] = sub_match.get("poolList") or []
    for pool in pools:
        code = str(pool.get("poolCode", "")).lower()
        if code not in (*GOALS_MARKETS, "had", "hhad", "hafu"):
            continue
        raw: object = pool.get("single")
        if raw in (1, "1"):
            out[code] = True
        elif raw in (0, "0"):
            out[code] = False
        else:
            out[code] = None
    return out


def parse_matches(payload: dict[str, Any]) -> list[ParsedMatch]:
    """解析计算器 payload → ParsedMatch 列表（纯函数）。"""
    parsed: list[ParsedMatch] = []
    value: dict[str, Any] = payload.get("value", {})
    for day in value.get("matchInfoList", []):
        for m in day.get("subMatchList", []):
            markets: list[MarketQuote] = []
            for code in POOL_CODES:
                raw = m.get(code)
                if not raw:
                    continue
                quote = _parse_market(code, raw)
                if quote is not None:
                    markets.append(quote)
            parsed.append(
                ParsedMatch(
                    source_match_id=str(m["matchId"]),
                    business_date=day.get("businessDate", ""),
                    code=m.get("matchNumStr", ""),
                    league=m.get("leagueAbbName", ""),
                    league_all_name=m.get("leagueAllName", ""),
                    home_team=m.get("homeTeamAllName", ""),
                    away_team=m.get("awayTeamAllName", ""),
                    kickoff_utc=_cst_to_utc(m["matchDate"], m["matchTime"]),
                    is_single=bool(m.get("bettingSingle")),
                    markets=markets,
                    sell_status_raw=(
                        str(m["sellStatus"])
                        if m.get("sellStatus") is not None
                        else None
                    ),
                    pool_single=_parse_pool_single(m),
                )
            )
    return parsed
