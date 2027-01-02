"""HTTP request/response schemas and OpenAPI error schemas for bet routes."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from goalx_backend.betting import ticket
from goalx_backend.betting.bet_review import BetReviewView
from goalx_backend.betting.bets import (
    ActualTerms,
)
from goalx_backend.betting.tax_cliff import OpenLiveTaxLegView
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.data.selection import LegRef
from goalx_backend.markets import (
    LEG_MARKETS,
    LEG_SELECTIONS,
    max_parlay_legs_for_markets,
)
from goalx_backend.modelling.pricing_kernel import AnchorTier
from goalx_backend.models import (
    BetMode,
    EvenTicketYuan,
    IsoTimestamp,
)


class LegPayload(BaseModel):
    """一腿输入（市场/选项按 markets 闭集拒收，审计批B #7）。"""

    fixture_id: int
    market_code: str
    selection_code: str
    locked_odds: float = Field(gt=0)
    valuation_id: str | None = Field(default=None, min_length=1, max_length=128)
    goal_line: float | None = None

    @field_validator("market_code")
    @classmethod
    def _check_market(cls, value: str) -> str:
        if value not in LEG_MARKETS:
            raise ValueError(f"unsupported_market:{value}")
        return value

    @field_validator("selection_code")
    @classmethod
    def _check_selection(cls, value: str, info: ValidationInfo) -> str:
        allowed = LEG_SELECTIONS.get(str(info.data.get("market_code")))
        if allowed is not None and value not in allowed:
            raise ValueError(f"unsupported_selection:{value}")
        return value


class BetCreate(BaseModel):
    """建注(建议或直接回录)输入。"""

    mode: BetMode
    stake: EvenTicketYuan
    legs: list[LegPayload] = Field(min_length=1)
    strategy_version: str | None = None
    # 手工研究假设通道(票 04 三分类③):客户端价不被系统报价约束,
    # 落 manual_research 标签,不进正式纸面成绩面(None/False=系统价通道)
    allow_manual_price: bool | None = None
    # 客户端幂等键(票 06):同键重复提交不落双行(回带既有注);
    # 腿级单关=腿稳定键,串关=腿键有序拼接;不传=旧行为
    client_request_id: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("legs")
    @classmethod
    def _check_parlay_cap(cls, value: list[LegPayload]) -> list[LegPayload]:
        if len(value) > 1:
            cap = max_parlay_legs_for_markets(leg.market_code for leg in value)
            if len(value) > cap:
                raise ValueError(f"串关腿数 {len(value)} 超出玩法上限 {cap}")
        return value


class SlipCreate(BaseModel):
    """票级回录输入：勾选实际购买的建议注子集；live 可附实际条款。"""

    bet_ids: list[int] = Field(min_length=1)
    placed_at: IsoTimestamp | None = None
    # 域模型直用（审计批C 附录⑦ 收敛）：ActualTerms 金额约束单一来源，
    # API 层不再维护同形副本
    actuals: dict[str, ActualTerms] = Field(default_factory=dict)
    # 价变确认(票 04 裁决①):锁定时服务器报价已变,409 返回新价后,
    # 客户端确认按服务器价落库则置 true 重提(None/False=未确认)
    allow_price_update: bool | None = None


class PoolPickPayload(BaseModel):
    """复式票一格的一选。"""

    match_seq: int
    selection_code: str
    fixture_id: int | None = None


class PoolSlipCreate(BaseModel):
    """
    创建池票（任9/14 场/goals4 复式）；market_code 为票级 Market 口径（票 01/10）。

    market_code=pick9：组合 = 全部 9 场子集 × 各子集内逐场 picks 之积
    （需 ≥9 场）；ttt14：整体所选场连乘（14 腿不动）；goals4：4 场固定、
    每场主/客档各一选（复式=|主档|×|客档| 积，票 10）。缺省 pick9——
    任9 页是默认池票 UI；期次承载赛程，Market 归票不归期次。
    """

    mode: BetMode
    pool_period_id: int | None = None
    market_code: Literal["pick9", "ttt14", "goals4"] = "pick9"
    note: str | None = None
    stake_per_combination: EvenTicketYuan = 2.0
    # picks 上限（correctness F1）：存在性探测 IN 列表有界——>32766 去重 id
    # 超 SQLite 主机参数上限裸 500；64 覆盖 goals4 复式 4×8 极值
    picks: list[PoolPickPayload] = Field(min_length=1, max_length=64)
    bankers: list[int] = Field(default_factory=list)


class PoolSlipPreviewRequest(BaseModel):
    """复式组合预览输入（票 01/10 + WC-03 胆拖，只读）。"""

    market_code: Literal["pick9", "ttt14", "goals4"] = "pick9"
    stake_per_combination: EvenTicketYuan = 2.0
    picks: list[PoolPickPayload] = Field(min_length=1, max_length=64)
    bankers: list[int] = Field(default_factory=list)


class PoolSlipPreview(BaseModel):
    """复式组合预览（票 01）：注数/总金额/组合流摘要——展示与落库同源。"""

    market_code: str
    combination_count: int
    stake_per_combination: float
    total_stake: float
    combinations_sha256: str


class BetLegView(BaseModel):
    """一腿视图。"""

    fixture_id: int
    market_code: str
    selection_code: str
    locked_odds: float
    actual_odds: float | None = None
    goal_line: float | None = None
    snapshot_id: int | None = None  # 服务器报价快照身份(票 04;未绑定为 null)
    match_code: str | None = None
    home_team: str | None = None
    away_team: str | None = None
    competition: str | None = None
    business_date: str | None = None
    kickoff_utc: str | None = None


class BetEvSnapshotView(BaseModel):
    """
    注级 EV 快照（票 41）：建注时刻双口径概率与 EV；存量注无快照为 null。

    票 04 注记：锁定价重验（allow_price_update）刷新 locked_odds 但 EV
    快照不倒填——EV 口径恒为建注时刻，对照实绩时留意价已重绑。
    """

    prob_consensus: float | None = None
    prob_model: float | None = None
    ev_consensus: float | None = None
    ev_model: float | None = None


class BetExecutionReceiptView(BaseModel):
    """线下体彩店执行回执（append-only，含滑点与弃单纪律样本）。"""

    id: int
    bet_id: int
    slip_id: int | None = None
    outcome: Literal["purchased", "aborted_below_floor"]
    decision_joint_odds: float
    walk_away_floor: float | None = None
    terminal_odds: float
    slippage_odds: float
    slippage_ev_delta: float | None = None
    printed_stake: float | None = None
    printed_at: str | None = None
    bankroll_delta: float
    expected_payout: float | None = None
    note: str | None = None
    recorded_at: str


class ExecutionReceiptCreate(BaseModel):
    """回录实票滑点或标记跌破最低赔率红线弃单。"""

    outcome: Literal["purchased", "aborted_below_floor"]
    terminal_odds: float = Field(gt=1.0)
    walk_away_floor: float | None = Field(default=None, gt=1.0)
    printed_stake: EvenTicketYuan | None = None
    printed_at: IsoTimestamp | None = None
    leg_actual_odds: dict[str, float] = Field(default_factory=dict)
    note: str | None = Field(default=None, max_length=500)


class BetView(BaseModel):
    """一注的复盘视图。"""

    id: int
    slip_id: int | None
    mode: str
    market_kind: str
    purchased: bool
    decision_stage: str = "draft"
    stake: float
    actual_stake: float | None = None
    strategy_version: str | None = None
    placed_at: str | None
    locked_at: str | None = None
    created_at: str
    status: str
    payout: float | None
    profit: float | None
    settled_at: str | None
    cancelled_at: str | None = None
    cancel_reason: str | None = None
    legs: list[BetLegView]
    review: BetReviewView | None = None
    ev_snapshot: BetEvSnapshotView | None = None
    conservative_prob: float | None = None
    walk_away_floor: float | None = None
    tax_group: str | None = None
    # 价格来源三分类(票 04 裁决② 面板可见维度): system_paper/
    # live_backfill/manual_research;历史注 null
    price_source: str | None = None
    # 边缘来源标签(edge-program 票 01): calibration_probe/stale_line/
    # rollover/price_band/info_lag;auto-v2 前史注 null
    edge_source: str | None = None
    # 每注 CLV(概率域, Π源T Pinnacle 收盘概率 − Π入场隐含);未结算/
    # 非 had 腿/无锚 null
    clv: float | None = None
    # 客户端幂等键(票 06,永久保留——对账需要);未带键的历史注 null
    client_request_id: str | None = None
    # 线下执行回执(Ticket 11 / Rule U4);无回执为 null
    execution_receipt: BetExecutionReceiptView | None = None


class SlipView(BaseModel):
    """一张票的聚合视图。"""

    id: int
    mode: str
    placed_at: str | None
    note: str | None
    created_at: str
    bet_count: int
    stake_total: float
    profit_total: float
    # 池票复式组合回读（票 01）：活口径计数/金额（隔离史行已排除）+
    # 隔离行计数（对账注记，人裁决：原行保留不改写）；固定票恒 0。
    combination_count: int
    pool_stake_total: float
    quarantined_combinations: int
    pool_period_id: int | None = None
    pool_period_no: str | None = None
    pool_market_code: str | None = None
    pool_settlement_status: (
        Literal["pending_results", "awaiting_payout_tier", "settled"] | None
    ) = None
    pool_gross_payout: float | None = None
    pool_tax_withheld: float | None = None
    pool_net_payout: float | None = None
    pool_net_profit: float | None = None
    pool_tier_hits: dict[str, int] | None = None
    pool_settlement_notes: list[str] | None = None


class LegQuotePayload(BaseModel):
    """价变 409 载荷一腿：服务器当前有效报价（含快照身份）。"""

    fixture_id: int
    selection_code: str
    server_odds: float
    snapshot_id: int
    observed_at: str


def _price_mismatch_schema() -> dict[str, object]:
    """
    价变 409 载荷 schema（契约建模，票 04 裁决①）。

    由 LegQuotePayload 自建（无嵌套模型、无 $defs）——FastAPI 0.13x 的
    openapi() 不接受 responses content 内的 model 类，嵌套 $defs 又无法
    在响应路径下解析。外层 detail=HTTPException 包装（correctness F2：
    wire 实形与契约对齐）。
    """
    return {
        "type": "object",
        "properties": {
            "detail": {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "current_quotes": {
                        "type": "array",
                        "items": LegQuotePayload.model_json_schema(),
                    },
                },
                "required": ["message", "current_quotes"],
            }
        },
        "required": ["detail"],
    }


def _bet_conflict_schema() -> dict[str, object]:
    """
    建注 409 载荷 schema（票 04 价变 + 票 09 意图冲突两形态，oneOf 互斥）。

    价变 → current_quotes 必有（票 04 裁决①语义不放宽）；同 client_request_id
    异意图 → existing_bet（原注摘要，恢复原结果用）。两形态均 message 必有。
    外层 detail=HTTPException 包装（correctness F2：wire 实形与契约对齐）。
    """
    quote_schema = LegQuotePayload.model_json_schema()
    return {
        "type": "object",
        "properties": {
            "detail": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "message": {"type": "string"},
                            "current_quotes": {"type": "array", "items": quote_schema},
                        },
                        "required": ["message", "current_quotes"],
                    },
                    {
                        "type": "object",
                        "properties": {
                            "message": {"type": "string"},
                            "existing_bet": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "integer"},
                                    "mode": {
                                        "type": "string",
                                        "enum": ["paper", "live"],
                                    },
                                    "stake": {
                                        "type": "number",
                                        "exclusiveMinimum": 0,
                                    },
                                },
                                "required": ["id", "mode", "stake"],
                            },
                        },
                        "required": ["message", "existing_bet"],
                    },
                ]
            }
        },
        "required": ["detail"],
    }


class StakeAdviceRequest(BaseModel):
    """建议仓位输入（票 wb-06 / v4.0.1 Ex-H3）：串关传联合赔率/联合 EV。"""

    mode: BetMode
    bankroll: float = Field(ge=0)
    ev: float | None = None
    odds: float = Field(gt=1)
    cap_fraction: float | None = Field(default=None, gt=0, le=0.05)
    same_group_existing_prize: float | None = Field(default=None, ge=0)
    shrinkage_factor: float | None = Field(default=None, gt=0, le=1.0)
    tax_group: str | None = Field(default=None, max_length=64)
    p_hat: float | None = Field(default=None, gt=0.0, lt=1.0)
    sigma_p: float | None = Field(default=None, ge=0.0, le=0.5)
    legs: list[OpenLiveTaxLegView] | None = Field(default=None, max_length=8)

    @model_validator(mode="after")
    def _validate_probability_or_ev(self) -> StakeAdviceRequest:
        if self.ev is None and self.p_hat is None:
            raise ValueError("必须提供 ev 或 p_hat")
        if self.sigma_p is not None and self.p_hat is None:
            raise ValueError("提供 sigma_p 时须同时提供 p_hat")
        for val in (self.bankroll, self.odds):
            if not math.isfinite(val):
                raise ValueError("数值字段须为有限数")
        for opt_val in (
            self.ev,
            self.cap_fraction,
            self.same_group_existing_prize,
            self.shrinkage_factor,
            self.p_hat,
            self.sigma_p,
        ):
            if opt_val is not None and not math.isfinite(opt_val):
                raise ValueError("数值字段须为有限数")
        return self


class BetCancelPayload(BaseModel):
    """作废未锁定建议注输入（append-only，WC-05 / Ex-A5）。"""

    reason: str | None = Field(default=None, max_length=300)


class BetsDayBucketView(BaseModel):
    """一个北京业务日的已结算聚合（按日求和可复原任意时间范围口径）。"""

    date: str
    settled_n: int
    won_n: int
    decided_n: int
    pnl: float
    sum_ev_consensus: float
    n_ev_consensus: int
    sum_ev_model: float
    n_ev_model: int


class BetsModeSummaryView(BaseModel):
    """一个模式（paper/live）的全量聚合行（iterate 票 10 + WC-06）。"""

    mode: str
    bets_n: int
    open_n: int
    settled_n: int
    won_n: int
    decided_n: int
    total_pnl: float
    stake_settled: float
    roi_stake_weighted: float | None = None
    max_drawdown: float = 0.0
    avg_clv: float | None = None
    clv_beat_rate: float | None = None
    clv_n: int = 0
    sum_ev_consensus: float
    n_ev_consensus: int
    sum_ev_model: float
    n_ev_model: int
    days: list[BetsDayBucketView]


class BetsSummaryView(BaseModel):
    """全量/多维切片聚合面（票 10 + WC-06）：两模式分列不混算，附可选过滤维。"""

    paper: BetsModeSummaryView
    live: BetsModeSummaryView
    competitions: list[str] = Field(default_factory=list)
    markets: list[str] = Field(default_factory=list)
    strategy_versions: list[str] = Field(default_factory=list)
    has_unversioned_strategy: bool = False


class BetsHistoryPageView(BaseModel):
    """服务端分页的已结算复盘明细响应（WC-06 / Ex-A6）。"""

    total: int
    offset: int
    limit: int
    items: list[BetView]


class CurvePointView(BaseModel):
    """累计曲线一点（结算日 → 账户现值）。"""

    date: str
    value: float


class StrategyFaceView(BaseModel):
    """一个策略面（auto 引擎/人工，史行含已退役 v1）的账户行（票 04）。"""

    strategy: str
    bets_n: int
    settled_n: int
    open_n: int
    stake_settled: float
    profit_settled: float
    realized_roi: float | None = None  # 等注口径（Σ利润/Σ注金）
    # 按场口径（场 ROI 先并再跨场等权平均；跨场串关不入此口径）
    realized_roi_per_match: float | None = None
    mean_decision_ev: float | None = None
    ev_realization_gap: float | None = None
    curve: list[CurvePointView] = []
    max_drawdown: float = 0.0


class PerMarketView(BaseModel):
    """分玩法盈亏一行（已结算）。"""

    market: str
    bets_n: int
    profit: float


class EdgeSourceFaceView(BaseModel):
    """
    分来源账户行（edge-program 票 01）：分来源 P&L + CLV 滚动。

    clv 均值/标准误按场簇并一（票 13：同场多锚并成一场，跨场统计）。
    """

    source: str
    bets_n: int
    settled_n: int
    stake_settled: float
    profit_settled: float
    clv_n: int
    clv_mean: float | None = None
    clv_mean_last50: float | None = None
    clv_se_last50: float | None = None


class DailyEquityPointView(BaseModel):
    """纸面账户逐业务日净值点（税额归属计税组所属业务日，WC-07）。"""

    date: str
    pre_tax_pnl: float
    tax_deducted: float
    after_tax_pnl: float
    pre_tax_equity: float
    after_tax_equity: float


class PaperAccountView(BaseModel):
    """纸面账户 P&L 面（票 04）：两策略分列，不混一个数字。"""

    initial_bankroll: float
    strategies: list[StrategyFaceView]
    total_bets_n: int
    total_profit_settled: float
    bankroll_now: float
    sample_sufficient: bool
    # 独立暴露分母（票 13）：已结算、合格（非 void）、按场独立的暴露数——
    # sample_sufficient 的判读依据（≠total_bets_n）
    independent_exposures_n: int = 0
    floating_stake_fixed: float
    floating_stake_pool: float
    per_market: list[PerMarketView]
    tax_total: float
    profit_after_tax: float
    # 分来源账户行（edge-program 票 01）：auto-v2 探针注按 edge 来源分列，
    # 正 CLV 持续=六步门第③步证据
    per_edge_source: list[EdgeSourceFaceView] = []
    slippage_delta_total: float = 0.0
    receipts_n: int = 0
    clv_delta_total: float = 0.0
    clv_bets_n: int = 0
    daily_equity: list[DailyEquityPointView] = []


class CompanionLegsRequest(BaseModel):
    """配腿推荐请求。"""

    primary: LegRef
    stake: EvenTicketYuan = 200.0
    mode: BetMode = BetMode.PAPER
    top_k: int = Field(default=3, ge=1, le=5)


class CompanionLegCandidateView(BaseModel):
    """单条低损配腿候选视图。"""

    valuation: Priced
    joint: ticket.Joint

    fixture_id: int
    match_code: str
    business_date: str
    home_team: str
    away_team: str
    kickoff_utc: str
    market_code: str
    selection_code: str
    goal_line: float | None = None
    odds: float
    p_conservative: float
    is_single: bool
    leg_friction: float
    joint_odds: float
    joint_p_conservative: float
    joint_after_tax_ev_lower: float
    tax_zone: str
    same_group_existing_prize: float
    joint_tax_group: str
    shifts_tax_group: bool
    anchor_tier: str


class CompanionLegsResponse(BaseModel):
    """Top-K 2串1 整票税后最优配腿响应。"""

    primary: Priced
    primary_tax_group: str
    candidates: list[CompanionLegCandidateView] = Field(default_factory=list)
    empty_reason: str | None = None


class ParlayLegNodePayload(BaseModel):
    """全局 2串1 图匹配候选腿输入。"""

    leg_ref: str = Field(min_length=1, max_length=128)
    fixture_id: int
    business_date: str = Field(min_length=1, max_length=32)
    home_team: str = Field(min_length=1, max_length=120)
    away_team: str = Field(min_length=1, max_length=120)
    kickoff_utc: IsoTimestamp
    menu_batch_id: str = Field(min_length=1, max_length=128)
    market_code: str
    selection_code: str
    odds: float = Field(gt=1.0)
    p_hat: float = Field(gt=0.0, lt=1.0)
    sigma_p: float = Field(ge=0.0, le=0.5)
    goal_line: float | None = None
    correlation_group: str | None = Field(default=None, max_length=128)
    sharp_velocity_pp_per_15m: float = Field(default=0.0)
    is_open: bool = True
    parlay_eligible: bool = True
    adverse_selection_trap: bool = False
    anchor_tier: AnchorTier = "pinnacle"
    competition: str | None = Field(default=None, max_length=120)
    calibration_cell_key: str | None = Field(default=None, max_length=256)
    stadium_cluster: str | None = Field(default=None, max_length=120)


class CrossPoolCheckInput(BaseModel):
    """同场 HAD vs HHAD(±1) 跨池确定性占优比价输入。"""

    fixture_id: int
    goal_line: Literal[-1, 1]
    direct_side: Literal["h", "a"] = "h"
    had_odds: dict[str, float]
    hhad_odds: dict[str, float]
    budget_yuan: int = Field(ge=4, multiple_of=2, le=1_000_000)
    same_group_existing_prize: float = Field(default=0.0, ge=0.0, le=1e9)
    business_date: str | None = Field(default=None, max_length=32)


class ParlayOptimizeRequest(BaseModel):
    """跨池占优与全局 2串1 图匹配只读请求。"""

    mode: BetMode = BetMode.PAPER
    stake_yuan: EvenTicketYuan = 100.0
    bankroll_yuan: float = Field(default=10_000.0, gt=0.0, le=1e9)
    rho_stress: float = Field(default=0.0, ge=0.0, le=1.0)
    legs: list[ParlayLegNodePayload] = Field(default_factory=list, max_length=64)
    cross_pool_inputs: list[CrossPoolCheckInput] = Field(
        default_factory=list, max_length=32
    )
    existing_prize_by_tax_group: dict[str, float] = Field(default_factory=dict)


class SyntheticSplitLegView(BaseModel):
    """跨池荷兰赌合成路线单票分拆视图。"""

    market_code: Literal["had", "hhad"]
    selection_code: Literal["h", "d", "a"]
    goal_line: float | None = None
    odds: float
    stake_yuan: int
    net_payout_after_tax: float


class CrossPoolDominanceView(BaseModel):
    """同场跨池占优比价视图。"""

    fixture_id: int
    goal_line: Literal[-1, 1]
    event_key: str
    budget_yuan: int
    direct_market: Literal["had", "hhad"]
    direct_selection: Literal["h", "a"]
    direct_odds: float
    recommended_route: Literal["direct", "dominant_synthetic_route"]
    has_dominant_synthetic: bool
    direct_net_payout: float
    synthetic_worst_branch_net_payout: float
    synthetic_best_branch_net_payout: float
    synthetic_splits: list[SyntheticSplitLegView]
    advantage_yuan: float


class MatchedParlayView(BaseModel):
    """全局 2串1 匹配结果视图。"""

    leg_a_ref: str
    leg_b_ref: str
    joint_tax_group: str
    shifts_tax_group: bool
    sequential_hedgeable: bool
    leg2_lock_profit_max_no_price: float | None = None
    signal_ttl_seconds: int
    walk_away_joint_odds_floor: float
    expected_after_tax_log_utility_gain: float
    joint_odds: float
    p_joint_lower: float
    after_tax_ev_lower: float
    tax_zone: Literal["tax_free", "dead_zone", "above_cliff"]
    same_group_existing_prize: float
    stake_yuan: float


class ParlayOptimizeResponse(BaseModel):
    """只读全局 2串1 图匹配与跨池占优比价响应。"""

    matched_parlays: list[MatchedParlayView] = Field(default_factory=list)
    cross_pool_checks: list[CrossPoolDominanceView] = Field(default_factory=list)
    tax_exposure_used: dict[str, float] = Field(default_factory=dict)
