"""HTTP request/response schemas for fixture routes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from goalx_backend.api.polymarket import (
    PolymarketFixtureSynthesisView,
    PolymarketShadowMarketView,
)
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
)
from goalx_backend.data.selection import (
    Selection,
)
from goalx_backend.data.today import (
    HadQuoteStatus,
    SelectionTriple,
)

MAX_WINDOW_DAYS = 7  # 场次列表日期窗口上限（票 wb-01：前端 3 日，留余量）


VenueFilter = Literal["all", "sporttery", "single", "pool_listed", "polymarket", "dual"]


DeskWindowMode = Literal["6h", "24h", "72h", "day"]


BookGroupTier = Literal["sharp", "mainstream", "other"]


def resolve_as_of(as_of: str | None) -> tuple[datetime, str]:
    """Parse optional aware ISO ``as_of`` query param (422 on naive/invalid)."""
    if as_of is None:
        moment = datetime.now(tz=UTC)
        return moment, moment.isoformat(timespec="seconds")
    try:
        parsed = datetime.fromisoformat(as_of.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(
            status_code=422, detail="as_of 必须包含时区信息（如 Z 或 +08:00）"
        )
    moment = parsed.astimezone(UTC)
    return moment, moment.isoformat(timespec="seconds")


class OddsSnapshotView(BaseModel):
    """一条赔率快照。"""

    id: int
    fixture_id: int
    market_code: str
    selection_code: str
    source: str
    odds: float
    captured_at: str


class ManualJoinPayload(BaseModel):
    """人工映射输入（时间窗 join 残余补齐，票 20）。"""

    event_id: str = Field(min_length=1)
    sport_key: str = Field(min_length=1)


class HadQuoteVerdictView(BaseModel):
    """某 as-of 时点的 had 报价判定（票 35 交接契约；票 08 五时钟）。"""

    fixture_id: int
    as_of: str
    kickoff_utc: str
    status: str
    reasons: list[str]
    sale_state: str | None = None
    single_eligible: bool | None = None
    jc_odds: dict[str, float]
    jc_source_updated_at: str | None = None
    jc_age_seconds: float | None = None
    # 票 08 五时钟（只记录展示，stale_source 判定仍只看 jc_age_seconds）
    jc_observed_at: str | None = None
    jc_observed_age_seconds: float | None = None
    sale_observed_at: str | None = None
    sale_age_seconds: float | None = None
    eu_books: int = 0
    eu_probabilities: dict[str, float] | None = None
    eu_fair_odds: dict[str, float] | None = None
    eu_source_updated_at: str | None = None
    eu_age_seconds: float | None = None
    pair_gap_seconds: float | None = None
    sources: list[str]


class BookQuoteView(BaseModel):
    """
    研究页一行：某欧赔 book 的最新三向报价、初盘快照与书商分组。

    ``book`` 为快照 source 原值（``srct:<space>:<cid>`` 或 legacy
    ``odds_api:<book>``）；``name`` 为书商字典显示名（name_en，仅
    srct 源且字典有名时给，否则前端回退 cid 剥前缀展示）；
    ``open_odds`` 仅在该书商存在早于当前快照的历史初盘时填充，绝不伪造。
    """

    book: str
    odds: SelectionTriple
    open_odds: SelectionTriple | None = None
    tier_group: BookGroupTier = "other"
    captured_at: str | None = None
    name: str | None = None


class ConsensusView(BaseModel):
    """
    去水共识（Shin）与参与 book 数（口径与场次列表页一致）。

    ``low_confidence``（票 39）：books < 阈值（默认 4，odds_math 常量）时共识
    可信度不足——展示层据此打琥珀低置信标注，不改概率本身。
    """

    books: int
    low_confidence: bool
    probability: SelectionTriple


class ModelForecastView(BaseModel):
    """该场最新 ML Forecast 的三向概率与模型 EV（模型概率 × 竞彩价 − 1）。"""

    model_version: str
    issued_at: str
    probability: SelectionTriple
    ev: SelectionTriple | None = None


class MultiMarketTimelinePoint(BaseModel):
    """单场深研室多市场去水隐含概率时序点（Ticket 16 / MD-05 / U3）。"""

    captured_at: str
    pinnacle_prob: float | None = None
    crown_prob: float | None = None
    jc_prob: float | None = None
    sharp_ah_line: float | None = None
    polymarket_prob: float | None = None


class TimelineAnchorEvent(BaseModel):
    """多市场时序图垂直事件锚点（-75m 官方首发 / SaleStop / 伤停）。"""

    at: str
    label: str
    kind: Literal["lineup_75m", "salestop", "injury_alert"]


class KernelWaterfallStep(BaseModel):
    """定价核对数强度瀑布拆解单步。"""

    label: str
    delta_s: float
    delta_tau: float
    kind: Literal["prior", "fundamental", "lineup_weather", "total"]


class ScoreMatrixLabView(BaseModel):
    """单场深研室 7×7 ScoreMatrix、Skellam 净胜球分布与瀑布拆解视图。"""

    lam_home: float
    lam_away: float
    rho: float
    alpha_ht: float
    ht_source: Literal["market", "prior"]
    sigma_p: float
    grid_7x7: list[list[float]]
    skellam_margins: dict[str, float]
    hhad_goal_line: float | None = None
    waterfall: list[KernelWaterfallStep] = Field(default_factory=list)


class LineupPlayerView(BaseModel):
    """首发/替补球员身价与位置项。"""

    name: str
    expected_value_eur: float | None = None
    position: str | None = None
    is_starter: bool = True


class HalfNpxgCardView(BaseModel):
    """半场分拆 npxG、红牌分钟、首发身价与赛程语境卡（诚实标缺失与 pending_75m）。"""

    home_h1_npxg: float | None = None
    home_h2_npxg: float | None = None
    away_h1_npxg: float | None = None
    away_h2_npxg: float | None = None
    home_red_minutes: int | None = None
    away_red_minutes: int | None = None
    lineup_value_drop_pct: float | None = None
    lineup_status: Literal["confirmed", "expected", "pending_75m"] = "pending_75m"
    home_lineup: list[LineupPlayerView] = Field(default_factory=list)
    away_lineup: list[LineupPlayerView] = Field(default_factory=list)
    injuries: list[str] = Field(default_factory=list)
    weather_summary: str | None = None
    home_rest_days: float | None = None
    away_rest_days: float | None = None
    motivation_note: str | None = None


class ResearchHhadQuoteView(BaseModel):
    """单场深研 HHAD 让球胜平负报价与保守 EV_lower 视图（WC-02）。"""

    goal_line: float | None = None
    odds: SelectionTriple
    probability: SelectionTriple | None = None
    ev_lower: SelectionTriple | None = None
    single_eligible: bool | None = None
    sale_state: str | None = None
    pickable: bool = False
    updated_at: str | None = None


class ResearchGoalsSelectionView(BaseModel):
    """单场深研 TTG / CRS 单选项报价与保守 EV_lower 视图（WC-02）。"""

    code: str
    odds: float | None = None
    probability: float | None = None
    p_lower: float | None = None
    ev: float | None = None
    ev_lower: float | None = None


class ResearchGoalsQuoteView(BaseModel):
    """单场深研 TTG / CRS 玩法整块报价与销售资格视图（WC-02）。"""

    selections: list[ResearchGoalsSelectionView] = Field(default_factory=list)
    single_eligible: bool | None = None
    sale_state: str | None = None
    pickable: bool = False
    updated_at: str | None = None


class EndogenousFeaturesView(BaseModel):
    """PIT endogenous venue/travel/rest/referee discipline summary (v4 Ex-C9)."""

    venue_name: str | None = None
    stadium_cluster: str | None = None
    away_travel_km: float | None = None
    home_rest_hours: float | None = None
    away_rest_hours: float | None = None
    rest_diff_hours: float | None = None
    referee_name: str | None = None
    referee_prior_matches: int | None = None
    referee_penalty_rate: float | None = None
    referee_red_card_rate: float | None = None


class FixtureResearchView(BaseModel):
    """单场研究页读模型（票 wb-02 / WC-02）：逐书赔率 + 共识 + 模型 + 全玩法选注。"""

    fixture_id: int
    match_code: str | None = None
    business_date: str
    competition: str
    tier: str
    competition_liquidity_tier: CompetitionLiquidityTier = "tier1"
    home_team: str
    away_team: str
    kickoff_utc: str
    is_single: bool = False
    joined: bool
    jc_odds: SelectionTriple
    jc_updated_at: str | None = None
    books: list[BookQuoteView] = Field(default_factory=list)
    consensus: ConsensusView | None = None
    fair_prob: SelectionTriple | None = None
    anchor_tier: (
        Literal["pinnacle", "crown_fallback", "sbobet_fallback", "soft_only", "none"]
        | None
    ) = None
    model: ModelForecastView | None = None
    had_quote: HadQuoteStatus | None = None
    hhad_quote: ResearchHhadQuoteView | None = None
    valuations: list[Selection] = Field(default_factory=list)
    ttg_quote: ResearchGoalsQuoteView | None = None
    crs_quote: ResearchGoalsQuoteView | None = None
    timeline: list[MultiMarketTimelinePoint] = Field(default_factory=list)
    timeline_anchors: list[TimelineAnchorEvent] = Field(default_factory=list)
    kernel_lab: ScoreMatrixLabView | None = None
    half_npxg_card: HalfNpxgCardView = Field(default_factory=HalfNpxgCardView)
    polymarket_shadow: list[PolymarketShadowMarketView] = Field(default_factory=list)
    polymarket_synthesis: PolymarketFixtureSynthesisView | None = None
    home_goals: int | None = None
    away_goals: int | None = None
    half_home_goals: int | None = None
    half_away_goals: int | None = None
    result_void: bool | None = None
    endogenous_features: EndogenousFeaturesView | None = None


class FixtureNoteView(BaseModel):
    """单场人工研判笔记读模型（严格只读记录，不反向参与概率/资格裁决）。"""

    id: int
    fixture_id: int
    note_kind: Literal["prematch", "postmatch"]
    body: str
    created_at: str


class FixtureNoteCreate(BaseModel):
    """追加单场人工研判笔记输入。"""

    note_kind: Literal["prematch", "postmatch"] = "prematch"
    body: str = Field(min_length=1, max_length=4000)


class JingcaiRoutingCardView(BaseModel):
    """竞彩固定赔率场域路由摘要（只读）。"""

    listed: bool = False
    sale_state: str | None = None
    is_single: bool = False
    business_date: str | None = None
    had_odds: SelectionTriple | None = None
    hhad_goal_line: float | None = None
    hhad_odds: SelectionTriple | None = None
    best_ev_lower: float | None = None
    best_selection: str | None = None
    cross_pool_route: Literal["direct", "dominant_synthetic_route"] | None = None
    cross_pool_advantage_yuan: float | None = None
    parlay_advice: str | None = None
    note: str = ""


class PoolRoutingCardView(BaseModel):
    """传统足彩奖池场域路由摘要（只读，复用 Ticket 07 排平 30 与避鬼判据）。"""

    listed: bool = False
    games: list[str] = Field(default_factory=list)
    period_no: str | None = None
    match_seq: int | None = None
    share_source: str | None = None
    p_over_s: SelectionTriple | None = None
    anti_draw_verdict: (
        Literal["anti_draw_split_30", "anti_draw_shield", "neutral"] | None
    ) = None
    recommended_digit_code: str | None = None
    is_ghost_favorite: bool = False
    advice: str | None = None
    note: str = ""


class PolymarketRoutingCardView(BaseModel):
    """Polymarket 微观结构场域路由摘要（只读，复用 Ticket 08/09）。"""

    listed: bool = False
    market_count: int = 0
    primary_semantics: str | None = None
    comparable_to_90m_had: bool = False
    best_channel: str | None = None
    best_vwap_500: float | None = None
    net_edge_500: float | None = None
    lag_seconds: float | None = None
    lag_status: str = "unavailable"
    maker_status: str = "unavailable"
    merge_arb_edge: float | None = None
    note: str = ""


class ThreeVenueRoutingView(BaseModel):
    """单场三场域博弈策略路由对照视图（严格只读，零下单）。"""

    fixture_id: int
    match_code: str | None = None
    home_team: str
    away_team: str
    competition: str
    kickoff_utc: str
    as_of: str
    recommended_primary_venue: Literal["jingcai", "pool", "polymarket", "none"] = "none"
    summary_reason: str = ""
    jingcai: JingcaiRoutingCardView
    pool: PoolRoutingCardView
    polymarket: PolymarketRoutingCardView
