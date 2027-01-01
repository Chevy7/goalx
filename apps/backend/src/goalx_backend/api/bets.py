"""投注 API：注级建议、票级回录与复盘列表(票 23/36)。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from goalx_backend.api.deps import ReadOnlyDbDep, get_db
from goalx_backend.betting import account, approval, decision, summary, ticket
from goalx_backend.betting import clv as clv_mod
from goalx_backend.betting import settle as settle_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.bet_review import BetReviewView, review_views
from goalx_backend.betting.bets import (
    ActualTerms,
    BetDraft,
    BetEligibilityError,
    ExecutionReceiptDraft,
    IntentConflictError,
    PriceMismatchError,
    ReceiptConflictError,
    check_parlay_legs,
    create_bet_with_legs,
    intent_fingerprint,
    record_execution_receipt,
    record_purchase,
    replay_bet_id,
    resolve_paper_price,
    validate_selections,
)
from goalx_backend.betting.parlay_optimizer import (
    ParlayLegNode,
    check_cross_pool_dominance,
    match_global_two_leg_parlays,
)
from goalx_backend.betting.pricing_gate import ParlayLegCorrelationMeta
from goalx_backend.betting.staking import StakeSuggestion, suggest_stake
from goalx_backend.betting.tax_cliff import (
    PortfolioKellyResponse,
    TaxCliffEvaluation,
    TaxCliffRequest,
    TaxGroupExposureView,
    build_tax_group_exposure_view,
    evaluate_tax_cliff,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import corpus_duckdb, mapping
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import today as today_mod
from goalx_backend.data import venues as venues_mod
from goalx_backend.data.pool import pool_period_exists
from goalx_backend.data.quote_evidence import bind_quote_reads
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.data.selection import LegRef
from goalx_backend.db import atomic
from goalx_backend.errors import GoalxError
from goalx_backend.markets import (
    BASE_TICKET_YUAN,
    LEG_MARKETS,
    LEG_SELECTIONS,
    max_parlay_legs_for_markets,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import AnchorTier
from goalx_backend.models import (
    PRICE_SOURCE_LIVE_BACKFILL,
    BetMode,
    EvenTicketYuan,
    IsoTimestamp,
    LegInput,
)

router = APIRouter(tags=["bets"])
DbDep = Annotated[sqlite3.Connection, Depends(get_db)]

# iterate 票 10：列表窗=渲染事实（slips/draw_results 同族有界口径）；
# 经济账聚合走 /bets/summary 全量，不受本窗截断
LIST_LIMIT = 100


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
    """建议仓位输入（票 wb-06 / v4 Ex-C8）：串关由调用方传联合赔率/联合 EV。"""

    mode: BetMode
    bankroll: float = Field(ge=0)
    ev: float
    odds: float = Field(gt=1)
    cap_fraction: float = Field(default=0.05, gt=0, le=0.05)
    same_group_existing_prize: float = Field(default=0.0, ge=0)
    shrinkage_factor: float = Field(default=1.0, gt=0, le=1.0)


@router.post(
    "/api/v1/stake-advice",
    summary="建议仓位(只读): 纸面 flat / 真金 ¼Kelly + 免税硬帽截断",
    response_model=StakeSuggestion,
)
def stake_advice(payload: StakeAdviceRequest) -> StakeSuggestion:
    """
    只读注额建议（票 wb-06 / v4 Ex-C8，不自动改单）。

    EV≤0 → ¥0；paper 一律 flat；live = ¼ fractional Kelly × 收缩系数 +
    ``evaluate_tax_cliff`` 免税硬帽截断（感知同计税组在途潜在最高奖金）。
    """
    return suggest_stake(
        payload.mode,
        payload.bankroll,
        payload.ev,
        payload.odds,
        payload.cap_fraction,
        same_group_existing_prize=payload.same_group_existing_prize,
        shrinkage_factor=payload.shrinkage_factor,
    )


@router.post(
    "/api/v1/tax-cliff/evaluate",
    summary="税阶悬崖评估(只读): 免税硬帽、20%死区拦截与最低可买赔率红线",
    response_model=TaxCliffEvaluation,
)
def tax_cliff_evaluate(payload: TaxCliffRequest) -> TaxCliffEvaluation:
    """按官方 ¥2 基础票舍入/封顶与 2024-09-01 偶然所得税口径评估单票位置。"""
    return evaluate_tax_cliff(
        payload.leg_odds,
        payload.stake,
        same_group_existing_prize=payload.same_group_existing_prize,
        conservative_prob=payload.conservative_prob,
    )


@router.post(
    "/api/v1/portfolio-kelly/recommend",
    summary="Baker-McHale 并发组合凯利(只读): 同场同向合并 + 独立票联合期望税后效用",
    response_model=PortfolioKellyResponse,
    responses={409: {"description": "报价、资金或敞口需重新核对"}},
)
def portfolio_kelly_recommend(
    request: Request, payload: ticket.PortfolioKellyRequest, db: ReadOnlyDbDep
) -> PortfolioKellyResponse:
    """由服务端复核整票、资金和已有敞口，拒绝无版本草稿。"""
    from goalx_backend.modelling import calibrated  # noqa: PLC0415

    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        if settings.calibration_artifact_path is not None
        else None
    )
    try:
        return (
            ticket.recommend(
                db, payload, datetime.now(UTC), loaded_calibration=loaded_cal
            )
            if loaded_cal is not None
            else ticket.recommend(db, payload, datetime.now(UTC))
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/api/v1/bets/ticket-valuation",
    summary="整票报价和增量税费",
    response_model=ticket.Joint,
    responses={409: {"description": "报价或版本已过期"}},
)
def ticket_valuation(
    request: Request, payload: ticket.TicketQuoteRequest, db: ReadOnlyDbDep
) -> ticket.Joint:
    """同一整票、同一注额一次估值，保留拒绝原因。"""
    from goalx_backend.modelling import calibrated  # noqa: PLC0415

    at = datetime.now(UTC)
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        if settings.calibration_artifact_path is not None
        else None
    )
    fids = [leg.fixture_id for leg in payload.legs]
    book = (
        decision.read_book(db, at, fids, loaded_calibration=loaded_cal)
        if loaded_cal is not None
        else decision.read_book(db, at, fids)
    )
    try:
        entries = ticket.resolve(book, payload)
        return ticket.evaluate(
            entries,
            at,
            payload.stake,
            ticket.Exposure.read(db, payload.mode),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _ev_snapshot_view(row: sqlite3.Row) -> BetEvSnapshotView | None:
    """行 → 注级 EV 快照视图；四列全空（存量注/口径外注）返回 None。"""
    snapshot = BetEvSnapshotView(
        prob_consensus=row["snap_prob_consensus"],
        prob_model=row["snap_prob_model"],
        ev_consensus=row["snap_ev_consensus"],
        ev_model=row["snap_ev_model"],
    )
    fields = (
        snapshot.prob_consensus,
        snapshot.prob_model,
        snapshot.ev_consensus,
        snapshot.ev_model,
    )
    return snapshot if any(value is not None for value in fields) else None


def _expected_payout_for_receipt(
    row: sqlite3.Row,
    bet_row: sqlite3.Row | None = None,
    leg_actual_odds: Mapping[int, float] | None = None,
) -> float | None:
    """按官方 ¥2 基础票银行家舍入与封顶单源核算实票预计派彩（WC-05 / Ex-A5）。"""
    if str(row["outcome"]) == "aborted_below_floor":
        return None
    stake_raw = row["printed_stake"]
    if stake_raw is None and bet_row is not None:
        stake_raw = (
            bet_row["actual_stake"]
            if bet_row["actual_stake"] is not None
            else bet_row["stake"]
        )
    if stake_raw is None:
        return None
    effective_stake = float(stake_raw)
    if effective_stake < BASE_TICKET_YUAN:
        return None
    multiple = round(effective_stake) // BASE_TICKET_YUAN
    odds_list: list[float] = []
    if bet_row is not None:
        raw_legs: list[dict[str, object]] = json.loads(bet_row["legs"])
        if len(raw_legs) > 1:
            if leg_actual_odds:
                odds_list = [
                    float(
                        leg_actual_odds.get(
                            int(str(leg["fixture_id"])),
                            float(
                                str(
                                    leg.get("actual_odds")
                                    if leg.get("actual_odds") is not None
                                    else leg["locked_odds"]
                                )
                            ),
                        )
                    )
                    for leg in raw_legs
                ]
            elif any(leg.get("actual_odds") is not None for leg in raw_legs):
                odds_list = [
                    float(
                        str(
                            leg["actual_odds"]
                            if leg.get("actual_odds") is not None
                            else leg["locked_odds"]
                        )
                    )
                    for leg in raw_legs
                ]
    if not odds_list:
        odds_list = [float(row["terminal_odds"])]
    return evaluate_tax_cliff(odds_list, multiple * BASE_TICKET_YUAN).gross_prize


def _receipt_view(
    row: sqlite3.Row,
    bet_row: sqlite3.Row | None = None,
    leg_actual_odds: Mapping[int, float] | None = None,
) -> BetExecutionReceiptView:
    """回执行 → API 视图。"""
    outcome: Literal["purchased", "aborted_below_floor"] = (
        "aborted_below_floor"
        if str(row["outcome"]) == "aborted_below_floor"
        else "purchased"
    )
    return BetExecutionReceiptView(
        id=int(row["id"]),
        bet_id=int(row["bet_id"]),
        slip_id=int(row["slip_id"]) if row["slip_id"] is not None else None,
        outcome=outcome,
        decision_joint_odds=float(row["decision_joint_odds"]),
        walk_away_floor=(
            float(row["walk_away_floor"])
            if row["walk_away_floor"] is not None
            else None
        ),
        terminal_odds=float(row["terminal_odds"]),
        slippage_odds=float(row["slippage_odds"]),
        slippage_ev_delta=(
            float(row["slippage_ev_delta"])
            if row["slippage_ev_delta"] is not None
            else None
        ),
        printed_stake=(
            float(row["printed_stake"]) if row["printed_stake"] is not None else None
        ),
        printed_at=row["printed_at"],
        bankroll_delta=float(row["bankroll_delta"]),
        expected_payout=_expected_payout_for_receipt(row, bet_row, leg_actual_odds),
        note=row["note"],
        recorded_at=str(row["recorded_at"]),
    )


def _leg_views(
    raw_legs: list[dict[str, object]],
    fixture_briefs: Mapping[int, fx_store.FixtureBrief] | None,
) -> list[BetLegView]:
    out: list[BetLegView] = []
    for leg in raw_legs:
        fid_raw = leg.get("fixture_id")
        brief = (
            fixture_briefs.get(int(fid_raw))
            if fixture_briefs is not None and isinstance(fid_raw, (int, str))
            else None
        )
        out.append(
            BetLegView.model_validate(
                {
                    **leg,
                    "match_code": brief.match_code if brief is not None else None,
                    "home_team": brief.home_team if brief is not None else None,
                    "away_team": brief.away_team if brief is not None else None,
                    "competition": brief.competition if brief is not None else None,
                }
            )
        )
    return out


def _briefs_for_rows(
    db: sqlite3.Connection, rows: list[sqlite3.Row]
) -> dict[int, fx_store.FixtureBrief]:
    fids: set[int] = set()
    for row in rows:
        for leg in json.loads(row["legs"]):
            fid = leg.get("fixture_id")
            if isinstance(fid, int):
                fids.add(fid)
    return fx_store.fixture_briefs_by_ids(db, fids)


def _bet_view(
    row: sqlite3.Row,
    review: BetReviewView | None = None,
    execution_receipt: BetExecutionReceiptView | None = None,
    fixture_briefs: Mapping[int, fx_store.FixtureBrief] | None = None,
) -> BetView:
    """行 → API 视图。"""
    row_dict = dict(row)
    cancelled_at = (
        str(row_dict["cancelled_at"])
        if row_dict.get("cancelled_at") is not None
        else None
    )
    cancel_reason = (
        str(row_dict["cancel_reason"])
        if row_dict.get("cancel_reason") is not None
        else None
    )
    status_str = "cancelled" if cancelled_at is not None else str(row["status"])
    return BetView(
        id=int(row["id"]),
        slip_id=row["slip_id"],
        mode=str(row["mode"]),
        market_kind=str(row["market_kind"]),
        purchased=bool(row["purchased"]),
        decision_stage=str(row["decision_stage"]),
        stake=float(row["stake"]),
        actual_stake=(
            float(row["actual_stake"]) if row["actual_stake"] is not None else None
        ),
        strategy_version=row["strategy_version"],
        placed_at=row["placed_at"],
        locked_at=row["locked_at"],
        created_at=str(row["created_at"]),
        status=status_str,
        payout=row["payout"],
        profit=row["profit"],
        settled_at=row["settled_at"],
        cancelled_at=cancelled_at,
        cancel_reason=cancel_reason,
        legs=_leg_views(json.loads(row["legs"]), fixture_briefs),
        review=review,
        ev_snapshot=_ev_snapshot_view(row),
        price_source=row["price_source"],
        edge_source=row["edge_source"],
        clv=(float(row["clv"]) if row["clv"] is not None else None),
        client_request_id=row["client_request_id"],
        execution_receipt=execution_receipt,
    )


def _replay_or_conflict(
    db: sqlite3.Connection,
    client_request_id: str,
    fingerprint: str | None,
) -> BetView | None:
    """
    同键重放判定（票 06/09，API 视图层）。

    判定单源在域层 replay_bet_id（审计批C 附录⑦ 收敛），本函数只补
    BetView 呈现：同意图 → 既有注视图（201 同体回带）；异意图 →
    IntentConflictError（HTTP 层统一映射 409，不静默吞改）；无既有注/
    存量无指纹行 → None 走正常建注（v37 期旧行无可比对，降级旧回带）。
    并发竞态窗由域层同一异常兜底。
    """
    existing_id = replay_bet_id(db, client_request_id, fingerprint)
    if existing_id is None:
        return None
    existing = bt_store.get_bet(db, existing_id)
    if existing is None:
        return None
    return _bet_view(
        existing,
        review_views(db, [existing]).get(existing_id),
        fixture_briefs=_briefs_for_rows(db, [existing]),
    )


def _load_request_calibration(
    request: Request,
) -> calibrated.LoadedCalibration | None:
    """按请求上下文 Settings 装载已配置的折外校准工件（未配置返回 None）。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    if settings.calibration_artifact_path is None:
        return None
    return calibrated.load_calibration_artifact(
        settings.calibration_artifact_path, expected_model=calibrated.MODEL
    )


def _persist_new_bet(
    db: sqlite3.Connection,
    payload: BetCreate,
    legs: list[LegInput],
    fingerprint: str | None,
    *,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> int:
    """资格校验 + 价绑定 + 落库（create_bet 的建新注内块；返回 bet id）。"""
    with corpus_duckdb.reader() as duck_con:
        # 票 07：请求域构造 reader（sid 解析注入）域内下传
        reads = bind_quote_reads(
            db,
            duck_con,
            # 身份边界（批 1）：只认请求时刻已确认的身份（as-of）
            mapping.confirmed_sid_resolver(
                db, as_of=datetime.now(UTC).isoformat(timespec="seconds")
            ),
        )
        check_parlay_legs(legs)
        validate_selections(db, legs, reads=reads)
        if payload.mode is BetMode.LIVE:
            # live 回录独立路径：按实际条款结算，不要求等于系统报价
            bound, price_source = legs, PRICE_SOURCE_LIVE_BACKFILL
        else:
            bound, price_source, mismatches = resolve_paper_price(db, legs)
            if mismatches and not payload.allow_manual_price:
                raise PriceMismatchError(mismatches)
            if mismatches:
                # 显式手工价通道：客户端价保留，类标签③
                price_source = "manual_research"
        checked = approval.revalue(
            db,
            bound,
            payload.stake,
            datetime.now(UTC),
            mode=payload.mode,
            loaded_calibration=loaded_calibration,
        )
        with atomic(db):
            approval.check_menu(
                db,
                checked,
                manual_price=bool(payload.allow_manual_price)
                or payload.mode is BetMode.LIVE,
            )
            bet = create_bet_with_legs(
                db,
                BetDraft(
                    mode=payload.mode,
                    stake=payload.stake,
                    legs=checked.legs,
                    strategy_version=payload.strategy_version,
                    client_request_id=payload.client_request_id,
                    intent_fingerprint=fingerprint,
                ),
                reads=reads,
                price_source=price_source,
            )
            today_mod.invalidate_today_watermarks()
            return bet


@router.post(
    "/api/v1/bets",
    summary="建注(注级建议; 校验 had 资格+纸面价绑定; 同键同意图回带/异意图409)",
    status_code=201,
    response_model=BetView,
    responses={
        400: {"description": "非法串关(同场多腿)或 had 资格不满足(停售/已开赛/非单固)"},
        409: {
            "description": (
                "纸面价与服务器当前有效报价不一致(返回新价; "
                "按 server_odds 重提,或 allow_manual_price 走研究假设); "
                "或 client_request_id 已绑定不同提交意图(返回 existing_bet "
                "原注摘要; 换新键按新意图另建)"
            ),
            "content": {"application/json": {"schema": _bet_conflict_schema()}},
        },
    },
)
def create_bet(request: Request, payload: BetCreate, db: DbDep) -> BetView:
    """
    创建一注(paper/live；未购建议 purchased=false)；had 腿按共享证据判定资格。

    live 注单唯一动线=赛前建行(本端点,开赛后新建被资格门拒)+赛后
    POST /bet-slips slip 回录(事后记账,不重校验)——开赛后全新建 live
    行不是受支持语义(审计 #10 裁决, 2026-11-05)。

    纸面价绑定(boundary-hardening 票 04)：paper 建注时服务器重取当前有效
    had 报价与客户端价比对——价变 409 返回新价要求确认(裁决①)；一致则
    system_paper 标签+腿级快照身份落库；报价不可得(或非 had)为
    manual_research(不进正式成绩面)；live 一律 live_backfill 不收紧。

    幂等(票 06/09)：client_request_id 同键重复提交——同意图回带既有注
    (201 同体)不落双行；异意图(改金额/模式/选注)409 带原注摘要，不静默
    吞改。意图指纹=提交载荷业务字段规范形哈希(建注时一次落库)，比对
    对象是不可变原始提交，不读锁票重绑后的行。存量无指纹行(v37 期)
    无可比对 → 维持旧回带(降级)。重放在资格/价绑校验**之前**短路：
    原决策已落库，腿事后停售/价变不改变"该请求已建注"的事实。
    """
    legs = [
        LegInput(
            fixture_id=leg.fixture_id,
            market_code=leg.market_code,
            selection_code=leg.selection_code,
            locked_odds=leg.locked_odds,
            goal_line=leg.goal_line,
            valuation_id=leg.valuation_id,
        )
        for leg in payload.legs
    ]
    fingerprint = (
        intent_fingerprint(payload.mode, payload.stake, legs)
        if payload.client_request_id is not None
        else None
    )
    try:
        # 重放预检在资格/价绑之前（原决策已落库短路）；异意图在此或域层
        # 并发竞态窗内抛 IntentConflictError，统一映射 409
        if payload.client_request_id is not None:
            replayed = _replay_or_conflict(db, payload.client_request_id, fingerprint)
            if replayed is not None:
                return replayed
        bet_id = _persist_new_bet(
            db,
            payload,
            legs,
            fingerprint,
            loaded_calibration=_load_request_calibration(request),
        )
    except IntentConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except approval.RepriceRequired as exc:
        raise HTTPException(
            status_code=409, detail={"message": str(exc), "current_quotes": []}
        ) from exc
    except PriceMismatchError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "current_quotes": [q.model_dump() for q in exc.current_quotes],
            },
        ) from exc
    except BetEligibilityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except GoalxError:
        raise
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = bt_store.get_bet(db, bet_id)
    if row is None:
        raise HTTPException(status_code=500, detail="bet vanished after insert")
    return _bet_view(
        row,
        review_views(db, [row]).get(bet_id),
        fixture_briefs=_briefs_for_rows(db, [row]),
    )


@router.get(
    "/api/v1/bets",
    summary="复盘列表(注级; 最新 100; 聚合口径走 /bets/summary)",
    response_model=list[BetView],
)
def list_bets(
    db: DbDep, mode: BetMode | None = None, only_open: bool = False
) -> list[BetView]:
    """
    投注记录列表：结算状态、盈亏、建议 vs 实际条款、复盘资格。

    iterate 票 10：缺省面有界最新 100（渲染事实——聚合页不得从本列表
    取经济账，静默截断=复盘口径腐坏）；only_open 面（待办/结算判定集合）
    天然小、不有界。
    """
    rows = bt_store.list_bets(
        db, mode=mode, only_open=only_open, limit=None if only_open else LIST_LIMIT
    )
    reviews = review_views(db, rows)
    receipts = bt_store.execution_receipts_by_bet_ids(
        db, (int(row["id"]) for row in rows)
    )
    briefs = _briefs_for_rows(db, rows)
    return [
        _bet_view(
            row,
            reviews.get(int(row["id"])),
            _receipt_view(receipts[int(row["id"])], bet_row=row)
            if int(row["id"]) in receipts
            else None,
            fixture_briefs=briefs,
        )
        for row in rows
    ]


@router.get(
    "/api/v1/bets/tax-group-exposure",
    summary="真金在途注按计税组聚合的保守潜在毛派彩敞口",
    response_model=TaxGroupExposureView,
)
def get_tax_group_exposure(db: ReadOnlyDbDep) -> TaxGroupExposureView:
    """返回所有 mode=live 且 status=open 固定赔率注单的计税组敞口。"""
    open_bets = bt_store.open_live_fixed_bets_for_tax(db)
    return build_tax_group_exposure_view(open_bets)


@router.get(
    "/api/v1/bets/execution-receipts",
    summary="线下体彩店执行回执列表(含跌破红线弃单纪律样本)",
    response_model=list[BetExecutionReceiptView],
)
def list_execution_receipts(db: ReadOnlyDbDep) -> list[BetExecutionReceiptView]:
    """只读返回最新 100 条 append-only 执行回执；表未建时返回空列表。"""
    rows = bt_store.list_execution_receipts(db, limit=100)
    bet_cache: dict[int, sqlite3.Row | None] = {}
    out: list[BetExecutionReceiptView] = []
    for row in rows:
        bid = int(row["bet_id"])
        if bid not in bet_cache:
            bet_cache[bid] = bt_store.get_bet(db, bid)
        out.append(_receipt_view(row, bet_row=bet_cache[bid]))
    return out


class BetCancelPayload(BaseModel):
    """作废未锁定建议注输入（append-only，WC-05 / Ex-A5）。"""

    reason: str | None = Field(default=None, max_length=300)


@router.post(
    "/api/v1/bets/{bet_id}/cancel",
    summary="作废未锁定建议注(append-only; 已锁定/已结算/已作废返回 409)",
    response_model=BetView,
    responses={
        404: {"description": "bet 不存在"},
        409: {"description": "已锁定、已购、已结算或已作废，禁止作废"},
    },
)
def cancel_bet(bet_id: int, payload: BetCancelPayload, db: DbDep) -> BetView:
    """将 open 且未锁定的草稿建议置为 cancelled（不物理删除，零资金变动）。"""
    try:
        row = bt_store.cancel_bet_draft(db, bet_id, reason=payload.reason)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except bt_store.BetCancelConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _bet_view(
        row,
        review_views(db, [row]).get(bet_id),
        fixture_briefs=_briefs_for_rows(db, [row]),
    )


@router.post(
    "/api/v1/bets/{bet_id}/execution-receipt",
    summary="记录线下体彩店实票滑点或跌破红线弃单(append-only)",
    status_code=201,
    response_model=BetExecutionReceiptView,
    responses={
        400: {"description": "载荷或玩法非法"},
        404: {"description": "bet 不存在"},
        409: {"description": "已存在回执、已购/已结注冲突或重复扣款"},
    },
)
def create_execution_receipt(
    bet_id: int, payload: ExecutionReceiptCreate, db: DbDep
) -> BetExecutionReceiptView:
    """
    录入实体店出票回执或弃单决定。

    - ``purchased``（真金注）：原子建票、记滑点并扣减 Bankroll；
    - ``purchased``（纸面注）：仅记影子滑点，零 Bankroll 改动；
    - ``aborted_below_floor``：置 draft 注为 void，零 Bankroll 改动并永久留痕。
    """
    try:
        leg_odds: dict[int, float] = {
            int(fid): float(odds) for fid, odds in payload.leg_actual_odds.items()
        }
        row = record_execution_receipt(
            db,
            bet_id,
            ExecutionReceiptDraft(
                outcome=payload.outcome,
                terminal_odds=payload.terminal_odds,
                walk_away_floor=payload.walk_away_floor,
                printed_stake=(
                    float(payload.printed_stake)
                    if payload.printed_stake is not None
                    else None
                ),
                printed_at=payload.printed_at,
                leg_actual_odds=leg_odds or None,
                note=payload.note,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReceiptConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoalxError:
        raise
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    bet_row = bt_store.get_bet(db, bet_id)
    return _receipt_view(row, bet_row=bet_row, leg_actual_odds=leg_odds or None)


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


def _mode_summary_view(
    face: summary.ModeSummary,
    *,
    clv_stats: tuple[float | None, float | None, int] = (None, None, 0),
) -> BetsModeSummaryView:
    avg_clv, clv_beat_rate, clv_n = clv_stats
    return BetsModeSummaryView(
        mode=face.mode,
        bets_n=face.bets_n,
        open_n=face.open_n,
        settled_n=face.settled_n,
        won_n=face.won_n,
        decided_n=face.decided_n,
        total_pnl=face.total_pnl,
        stake_settled=face.stake_settled,
        roi_stake_weighted=face.roi_stake_weighted,
        max_drawdown=face.max_drawdown,
        avg_clv=avg_clv,
        clv_beat_rate=clv_beat_rate,
        clv_n=clv_n,
        sum_ev_consensus=face.sum_ev_consensus,
        n_ev_consensus=face.n_ev_consensus,
        sum_ev_model=face.sum_ev_model,
        n_ev_model=face.n_ev_model,
        days=[
            BetsDayBucketView(
                date=bucket.date,
                settled_n=bucket.settled_n,
                won_n=bucket.won_n,
                decided_n=bucket.decided_n,
                pnl=bucket.pnl,
                sum_ev_consensus=bucket.sum_ev_consensus,
                n_ev_consensus=bucket.n_ev_consensus,
                sum_ev_model=bucket.sum_ev_model,
                n_ev_model=bucket.n_ev_model,
            )
            for bucket in face.days
        ],
    )


@router.get(
    "/api/v1/bets/summary",
    summary="注级全量/多维切片聚合(两模式分列; ROI/最大回撤/DecisionKey去重CLV)",
    response_model=BetsSummaryView,
)
def get_bets_summary(  # noqa: PLR0913
    db: ReadOnlyDbDep,
    mode: BetMode | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    competition: str | None = None,
    market_code: str | None = None,
    strategy_version: str | None = None,
    slip_form: Literal["all", "single", "parlay"] | None = None,
    status: Literal["all", "won", "lost", "void"] | None = None,
) -> BetsSummaryView:
    """复盘经济账与多维切片的服务端单源（iterate 票 10 + WC-06 / Ex-A6）。"""
    filters = summary.SummaryFilters(
        mode=mode.value if mode is not None else None,
        start_date=start_date,
        end_date=end_date,
        competition=competition,
        market_code=market_code,
        strategy_version=strategy_version,
        slip_form=slip_form,
        status=status,
    )
    (paper_face, live_face), choices, clv_candidates = summary.bets_summary_filtered(
        db, filters
    )
    paper_clv = clv_mod.clv_stats_for_settled_bets(
        db, clv_candidates.get(BetMode.PAPER.value, ())
    )
    live_clv = clv_mod.clv_stats_for_settled_bets(
        db, clv_candidates.get(BetMode.LIVE.value, ())
    )
    return BetsSummaryView(
        paper=_mode_summary_view(paper_face, clv_stats=paper_clv),
        live=_mode_summary_view(live_face, clv_stats=live_clv),
        competitions=choices.competitions,
        markets=choices.markets,
        strategy_versions=choices.strategy_versions,
        has_unversioned_strategy=choices.has_unversioned_strategy,
    )


@router.get(
    "/api/v1/bets/history",
    summary="已结算复盘分页明细(与 /bets/summary 同源多维切片; 支持 CSV 导出全量拉取)",
    response_model=BetsHistoryPageView,
)
def list_bets_history(  # noqa: PLR0913
    db: ReadOnlyDbDep,
    mode: BetMode | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    competition: str | None = None,
    market_code: str | None = None,
    strategy_version: str | None = None,
    slip_form: Literal["all", "single", "parlay"] | None = None,
    status: Literal["all", "won", "lost", "void"] | None = None,
    limit: Annotated[int, Query(ge=1, le=10000)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BetsHistoryPageView:
    """按服务端多维切片返回已结算且已锁定/已购注单分页列表（含规范联赛名与回执）。"""
    filters = summary.SummaryFilters(
        mode=mode.value if mode is not None else None,
        start_date=start_date,
        end_date=end_date,
        competition=competition,
        market_code=market_code,
        strategy_version=strategy_version,
        slip_form=slip_form,
        status=status,
    )
    total, rows = summary.query_settled_history_page(
        db, filters, limit=limit, offset=offset
    )
    reviews = review_views(db, rows)
    receipts = bt_store.execution_receipts_by_bet_ids(
        db, (int(row["id"]) for row in rows)
    )
    briefs = _briefs_for_rows(db, rows)
    items = [
        _bet_view(
            row,
            reviews.get(int(row["id"])),
            _receipt_view(receipts[int(row["id"])], bet_row=row)
            if int(row["id"]) in receipts
            else None,
            fixture_briefs=briefs,
        )
        for row in rows
    ]
    return BetsHistoryPageView(total=total, offset=offset, limit=limit, items=items)


@router.post(
    "/api/v1/bet-slips",
    summary="票级回录(paper 提交时重新校验停售/过期+价重验; live 可附实际条款)",
    status_code=201,
    response_model=SlipView,
    responses={
        400: {
            "description": (
                "mode 混用、paper 携带实际条款(actuals 仅限 live 回录)、或 paper "
                "锁定 had 资格不满足(停售/已开赛/非单固)"
            )
        },
        404: {"description": "bet 不存在"},
        409: {
            "description": (
                "system_paper 注锁定时服务器报价已变(返回新价; "
                "确认按服务器价落库则 allow_price_update=true 重提)"
            ),
            "content": {"application/json": {"schema": _price_mismatch_schema()}},
        },
    },
)
def create_slip(request: Request, payload: SlipCreate, db: DbDep) -> SlipView:
    """
    把勾选的建议注合成一张票并标记已购。

    paper 锁定是正式赛前决策，服务器按共享证据再校验停售/过期；system_paper
    注另做价重验（票 04）：报价已变 409 返回新价，确认后按服务器价落库；
    live 回录是事后记账（赛后仍可入账），由前瞻资格规则排除，不再校验。
    """
    try:
        # actuals 键推导在 try 内（审计批B #6）：非整数键 int() 的
        # ValueError 复用下方 400 映射，此前在 try 外裸 500
        actuals: dict[int, ActualTerms] = {
            int(bet_id): terms for bet_id, terms in payload.actuals.items()
        }
        # had 资格校验在购买事务内（审计批C 附录④，域层 record_purchase
        # 承担）：此前在事务外预检，校验与落库之间留 TOCTOU 窗；bet 存在
        # 性同样由域层 _load_purchasable_bets 判（404 映射不变）
        loaded_cal = _load_request_calibration(request)
        with corpus_duckdb.reader() as duck_con:
            slip_id = record_purchase(
                db,
                payload.bet_ids,
                payload.placed_at,
                actuals=actuals,
                allow_price_update=bool(payload.allow_price_update),
                reads=bind_quote_reads(
                    db,
                    duck_con,
                    mapping.confirmed_sid_resolver(
                        db,
                        # 身份边界（批 1）：按实际投注时刻判身份资格
                        as_of=str(payload.placed_at)
                        if payload.placed_at
                        else datetime.now(UTC).isoformat(timespec="seconds"),
                    ),
                ),
                loaded_calibration=loaded_cal,
            )
    except approval.RepriceRequired as exc:
        raise HTTPException(
            status_code=409, detail={"message": str(exc), "current_quotes": []}
        ) from exc
    except PriceMismatchError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "current_quotes": [q.model_dump() for q in exc.current_quotes],
            },
        ) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BetEligibilityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except GoalxError:
        raise
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = bt_store.get_slip(db, slip_id)
    if row is None:
        raise HTTPException(status_code=500, detail="slip vanished after insert")
    return _slip_view(row)


def _slip_view(
    row: sqlite3.Row, pool_info: settle_mod.PoolSlipLifecycle | None = None
) -> SlipView:
    """票行 → API 视图。"""
    return SlipView(
        id=int(row["id"]),
        mode=str(row["mode"]),
        placed_at=row["placed_at"],
        note=row["note"],
        created_at=str(row["created_at"]),
        bet_count=int(row["bet_count"]),
        # SUM 聚合字段统一 round 到分（票 01 三方一致；浮点尾差不外漏——
        # 此前只 round 了 pool 字段，stake/profit 裸 float 会渗出 8.000000000000002）
        stake_total=round(float(row["stake_total"]), 2),
        profit_total=round(float(row["profit_total"]), 2),
        combination_count=int(row["combination_count"]),
        pool_stake_total=round(float(row["pool_stake_total"]), 2),
        quarantined_combinations=int(row["quarantined_combinations"]),
        pool_period_id=pool_info.pool_period_id if pool_info else None,
        pool_period_no=pool_info.pool_period_no if pool_info else None,
        pool_market_code=pool_info.pool_market_code if pool_info else None,
        pool_settlement_status=pool_info.pool_settlement_status if pool_info else None,
        pool_gross_payout=pool_info.pool_gross_payout if pool_info else None,
        pool_tax_withheld=pool_info.pool_tax_withheld if pool_info else None,
        pool_net_payout=pool_info.pool_net_payout if pool_info else None,
        pool_net_profit=pool_info.pool_net_profit if pool_info else None,
        pool_tier_hits=pool_info.pool_tier_hits if pool_info else None,
        pool_settlement_notes=pool_info.pool_settlement_notes if pool_info else None,
    )


@router.get(
    "/api/v1/bet-slips",
    summary="票列表",
    response_model=list[SlipView],
)
def list_slips(db: ReadOnlyDbDep) -> list[SlipView]:
    """全部投注票及聚合（票 04 D11：最新 100——每行 6 个相关子查询）。"""
    rows = bt_store.list_slips(db, limit=100)
    pool_lifecycle = settle_mod.inspect_pool_slips_lifecycle(db, rows)
    return [_slip_view(row, pool_lifecycle.get(int(row["id"]))) for row in rows]


@router.post(
    "/api/v1/pool-slips/preview",
    summary="复式组合预览(任9 9选子积/14场连乘/goals4双侧积): 注数/总金额/摘要",
    response_model=PoolSlipPreview,
    responses={
        400: {
            "description": "选择码不在闭集内(任9/ttt14=3/1/0, goals4=h0..h3/a0..a3)",
        },
        422: {
            "description": "复式组合数超上限(10万);载荷校验失败",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/HTTPValidationError"}
                }
            },
        },
    },
)
def preview_pool_slip(payload: PoolSlipPreviewRequest, db: DbDep) -> PoolSlipPreview:
    """
    只读组合预览（票 01）：与创建同源——三方一致。

    同一套矩阵/计数/展开：前端展示、落库组合、SlipView 回读共用；
    超上限同创建口径 422 拒绝；任9 已选 <9 场 → 组合数 0（未成票的
    诚实读数，非错误；创建端点对 <9 场直接 400）。选择码闭集与创建
    同校验（票 08）：非法码 400——"未选完整"可预览，非法载荷不可。
    """
    by_match = bt_store.pool_pick_matrix(
        (pick.match_seq, pick.selection_code) for pick in payload.picks
    )
    try:
        bt_store.validate_pool_selection_codes(by_match, payload.market_code)
        bt_store.validate_pool_bankers(by_match, payload.market_code, payload.bankers)
        bt_store.require_fixtures_exist(db, [pick.fixture_id for pick in payload.picks])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # "未成票"=诚实 0（审计批C #9）：判定单源在 store（ttt14 与创建侧
    # 同判 len != 14），不再走通用连乘算出"可建的 N 注"再吃创建 400
    if bt_store.pool_slip_incomplete(by_match, payload.market_code):
        return PoolSlipPreview(
            market_code=payload.market_code,
            combination_count=0,
            stake_per_combination=payload.stake_per_combination,
            total_stake=0.0,
            combinations_sha256=bt_store.EMPTY_SELECTIONS_SHA256,
        )
    try:
        count = bt_store.count_pool_combinations(
            by_match, payload.market_code, bankers=payload.bankers
        )
    except bt_store.CombinationLimitExceeded as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PoolSlipPreview(
        market_code=payload.market_code,
        combination_count=count,
        stake_per_combination=payload.stake_per_combination,
        total_stake=round(count * payload.stake_per_combination, 2),
        combinations_sha256=bt_store.pool_selections_sha256(
            by_match, payload.market_code, bankers=payload.bankers
        ),
    )


@router.post(
    "/api/v1/pool-slips",
    summary="创建待结算的 paper 池票草稿",
    responses={
        400: {
            "description": (
                "暂不支持 live 奖池票; 任9 已选不足 9 场; ttt14 需 14 场; "
                "选择码不在闭集; 场次不属于所指定期次"
            )
        },
        422: {
            "description": "复式组合数超上限(10万);载荷校验失败",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/HTTPValidationError"}
                }
            },
        },
    },
    status_code=201,
    response_model=SlipView,
)
def create_pool_slip(payload: PoolSlipCreate, db: DbDep) -> SlipView:
    """
    按 picks 建 paper 复式草稿; 奖金引擎未实现, 保持待结算。

    组合按票级 Market 展开（票 01）：pick9 = 全部 9 场子集 × 各子集内
    picks 之积（<9 场 400）；ttt14 = 整体连乘（票 08：需 14 场完备）。
    载荷守卫（票 08）：选择码闭集（预览/创建同校验）+ 已指定期次的场次
    归属；超上限 422 整票拒绝（人裁决：拒绝不截断）。

    组合物化（上限内也 up to 10 万行 json 序列化）是同步重活——def 走
    线程池不占事件循环（correctness F6，同票 07①）。
    """
    if payload.mode is BetMode.LIVE:
        raise HTTPException(
            status_code=400, detail="奖池奖金未实现, 暂不支持 live 池票"
        )
    if (
        payload.pool_period_id is not None
        and pool_period_exists(db, payload.pool_period_id) is False
    ):
        # 前后端贯穿并校验（票 04 范围③）：非法期次身份 4xx 而非 FK 裸 500
        raise HTTPException(
            status_code=404, detail=f"pool period {payload.pool_period_id} 不存在"
        )
    by_match = bt_store.pool_pick_matrix(
        (pick.match_seq, pick.selection_code) for pick in payload.picks
    )
    try:
        bt_store.require_pool_slip_creatable(by_match, payload.market_code)
        banker_set = bt_store.validate_pool_bankers(
            by_match, payload.market_code, payload.bankers
        )
        bt_store.require_fixtures_exist(db, [pick.fixture_id for pick in payload.picks])
        if payload.pool_period_id is not None:
            bt_store.validate_pool_period_ownership(
                db, by_match, payload.pool_period_id
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        with atomic(db):
            slip = bt_store.create_slip(
                db,
                payload.mode,
                pool_period_id=payload.pool_period_id,
                pool_market_code=payload.market_code,
                note=payload.note,
                source="manual",
            )
            for pick in payload.picks:
                bt_store.add_pool_pick(
                    db,
                    slip,
                    pick.match_seq,
                    pick.selection_code,
                    fixture_id=pick.fixture_id,
                    is_banker=pick.match_seq in banker_set,
                )
            bt_store.materialize_combinations(
                db,
                slip,
                stake_per_combination=payload.stake_per_combination,
                market_code=payload.market_code,
            )
    except bt_store.CombinationLimitExceeded as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.pool_period_id is not None:
        settle_mod.settle_pool_slips_for_period(db, payload.pool_period_id)
    row = bt_store.get_slip(db, slip)
    if row is None:
        raise HTTPException(status_code=500, detail="slip vanished after insert")
    pool_lifecycle = settle_mod.inspect_pool_slips_lifecycle(db, [row])
    return _slip_view(row, pool_lifecycle.get(int(row["id"])))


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


@router.get(
    "/api/v1/paper-account",
    summary="纸面账户 P&L 面（只读聚合）",
    response_model=PaperAccountView,
)
def paper_account(db: ReadOnlyDbDep) -> PaperAccountView:
    """
    auto-paper 票 04：账户=初始 ¥1000+Σ已结算 P&L；待结算浮仓单列；

    EV 实现差（实现 ROI vs 决策 EV 均值）为测量读数（2026-11-11 修订⑦：
    定论门撤，定论权=历史回放）；ROI 双栏=等注口径与按场口径（票 13
    资金规则一致性）；独立暴露（已结算、非 void、按场独立）<200 时
    sample_sufficient=false（小样本描述性标注横幅，非门）；auto 引擎
    （v2 现役，史行含已退役 v1）与人工纸面分列；
    税后=同人+同期+同游戏归集计税口径
    （2024 年第 12 号公告，竞彩期=票内最晚比赛编号日期）。
    """
    face = account.paper_account_face(db)
    return PaperAccountView(
        initial_bankroll=face.initial_bankroll,
        strategies=[
            StrategyFaceView(
                strategy=f.strategy,
                bets_n=f.bets_n,
                settled_n=f.settled_n,
                open_n=f.open_n,
                stake_settled=f.stake_settled,
                profit_settled=f.profit_settled,
                realized_roi=f.realized_roi,
                realized_roi_per_match=f.realized_roi_per_match,
                mean_decision_ev=f.mean_decision_ev,
                ev_realization_gap=f.ev_realization_gap,
                curve=[CurvePointView(date=d, value=v) for d, v in f.curve],
                max_drawdown=f.max_drawdown,
            )
            for f in face.strategies
        ],
        total_bets_n=face.total_bets_n,
        total_profit_settled=face.total_profit_settled,
        bankroll_now=face.bankroll_now,
        sample_sufficient=face.sample_sufficient,
        independent_exposures_n=face.independent_exposures_n,
        floating_stake_fixed=face.floating_stake_fixed,
        floating_stake_pool=face.floating_stake_pool,
        per_market=[
            PerMarketView(
                market=str(row["market"]),
                bets_n=int(row["bets_n"]),
                profit=float(row["profit"]),
            )
            for row in face.per_market
        ],
        tax_total=face.tax_total,
        profit_after_tax=face.profit_after_tax,
        per_edge_source=[
            EdgeSourceFaceView(
                source=f.source,
                bets_n=f.bets_n,
                settled_n=f.settled_n,
                stake_settled=f.stake_settled,
                profit_settled=f.profit_settled,
                clv_n=f.clv_n,
                clv_mean=f.clv_mean,
                clv_mean_last50=f.clv_mean_last50,
                clv_se_last50=f.clv_se_last50,
            )
            for f in face.per_edge_source
        ],
        slippage_delta_total=face.slippage_delta_total,
        receipts_n=face.receipts_n,
        clv_delta_total=face.clv_delta_total,
        clv_bets_n=face.clv_bets_n,
        daily_equity=[
            DailyEquityPointView(
                date=pt.date,
                pre_tax_pnl=pt.pre_tax_pnl,
                tax_deducted=pt.tax_deducted,
                after_tax_pnl=pt.after_tax_pnl,
                pre_tax_equity=pt.pre_tax_equity,
                after_tax_equity=pt.after_tax_equity,
            )
            for pt in face.daily_equity
        ],
    )


# ---------------------------------------------------------------------------
# MD-08 / Ex-6: 非单固 2串1 整票税后最优低损配腿推荐器 API
# ---------------------------------------------------------------------------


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


@router.post(
    "/api/v1/bets/companion-legs",
    summary="非单固 2串1 整票税后最优低损配腿推荐(MD-08)",
    response_model=CompanionLegsResponse,
    responses={409: {"description": "主腿需重新估值"}},
)
def recommend_companion_legs(
    request: Request,
    payload: CompanionLegsRequest,
    db: ReadOnlyDbDep,
) -> CompanionLegsResponse:
    """全页同拍重取，客户端只持价格与版本指针。"""
    from goalx_backend.modelling import calibrated  # noqa: PLC0415

    at = datetime.now(UTC)
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        if settings.calibration_artifact_path is not None
        else None
    )
    book = (
        decision.read_book(db, at, loaded_calibration=loaded_cal)
        if loaded_cal is not None
        else decision.read_book(db, at)
    )
    main = decision.resolve(book, payload.primary)
    if not main or not isinstance(main.value, Priced):
        raise HTTPException(status_code=409, detail="revaluation_required")
    group = main.face.listing.business_date
    exposure = ticket.Exposure.read(db, payload.mode)
    views: list[CompanionLegCandidateView] = []
    for other in book.values():
        v = other.value
        if (
            not isinstance(v, Priced)
            or v.fixture_id == main.value.fixture_id
            or v.reasons
            or not v.parlay_eligible
        ):
            continue
        result = ticket.evaluate([main, other], at, payload.stake, exposure)
        if result.reasons:
            continue
        listing = other.face.listing
        views.append(
            CompanionLegCandidateView(
                valuation=v,
                joint=result,
                fixture_id=v.fixture_id,
                match_code=listing.code,
                business_date=listing.business_date,
                home_team=listing.home,
                away_team=listing.away,
                kickoff_utc=listing.kickoff.isoformat(),
                market_code=v.market_code,
                selection_code=v.selection_code,
                goal_line=v.goal_line,
                odds=v.quoted_odds,
                p_conservative=v.p_lower,
                is_single=v.single_eligible,
                leg_friction=v.ev_lower,
                joint_odds=result.cliff.joint_odds,
                joint_p_conservative=result.p_lower,
                joint_after_tax_ev_lower=result.after_tax_lower,
                tax_zone=result.cliff.zone,
                same_group_existing_prize=result.cliff.same_group_existing_prize,
                joint_tax_group=result.tax_group,
                shifts_tax_group=result.tax_group > group,
                anchor_tier=v.evidence_grade,
            )
        )
    views.sort(
        key=lambda row: (
            -row.joint_after_tax_ev_lower,
            -row.leg_friction,
            row.fixture_id,
        )
    )
    from goalx_backend.betting.pricing_gate import (  # noqa: PLC0415
        NO_POSITIVE_COMPANION_REASON,
    )

    return CompanionLegsResponse(
        primary=main.value,
        primary_tax_group=group,
        candidates=views[: payload.top_k],
        empty_reason=None if views else NO_POSITIVE_COMPANION_REASON,
    )


# ---------------------------------------------------------------------------
# PEVE-05 / Ex-E5: 跨池占优比价与全局 2串1 最大权图匹配（只读）
# ---------------------------------------------------------------------------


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


_GOAL_LINE_MATCH_TOL = 1e-6


def _resolve_server_leg_cell_key(
    leg: ParlayLegNodePayload,
    book_entries: dict[tuple[int, str, str], decision.Entry],
) -> str | None:
    if leg.calibration_cell_key and leg.calibration_cell_key.strip():
        return leg.calibration_cell_key.strip()
    entry = book_entries.get((leg.fixture_id, leg.market_code, leg.selection_code))
    if entry is None:
        return None
    if (
        leg.market_code == "hhad"
        and leg.goal_line is not None
        and isinstance(entry.value, Priced)
        and entry.value.goal_line is not None
        and abs(float(entry.value.goal_line) - float(leg.goal_line))
        >= _GOAL_LINE_MATCH_TOL
    ):
        return None
    return entry.calibration_cell_key


@router.post(
    "/api/v1/bets/parlay-optimize",
    summary="竞彩跨池占优比价与全局 2串1 最大权图匹配(只读)",
    response_model=ParlayOptimizeResponse,
)
def parlay_optimize(
    request: Request,
    payload: ParlayOptimizeRequest,
    db: ReadOnlyDbDep,
) -> ParlayOptimizeResponse:
    """纯计算接口：不修改数据库；live 模式自动合并服务端在途计税组敞口。"""
    exposure_map: dict[str, float] = {
        k: max(0.0, float(v)) for k, v in payload.existing_prize_by_tax_group.items()
    }
    if payload.mode is BetMode.LIVE:
        server_exposure = build_tax_group_exposure_view(
            ticket.Exposure.read(db, BetMode.LIVE).open_bets
        ).open_tax_group_exposure
        for tg, amount in server_exposure.items():
            exposure_map[tg] = max(exposure_map.get(tg, 0.0), float(amount))

    cross_pool_views: list[CrossPoolDominanceView] = []
    for item in payload.cross_pool_inputs:
        existing = item.same_group_existing_prize
        if item.business_date is not None:
            existing = max(existing, exposure_map.get(item.business_date, 0.0))
        try:
            res = check_cross_pool_dominance(
                fixture_id=item.fixture_id,
                goal_line=item.goal_line,
                direct_side=item.direct_side,
                had_odds=item.had_odds,
                hhad_odds=item.hhad_odds,
                budget_yuan=item.budget_yuan,
                same_group_existing_prize=existing,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        cross_pool_views.append(
            CrossPoolDominanceView(
                fixture_id=res.fixture_id,
                goal_line=res.goal_line,
                event_key=res.event_key,
                budget_yuan=res.budget_yuan,
                direct_market=res.direct_market,
                direct_selection=res.direct_selection,
                direct_odds=res.direct_odds,
                recommended_route=res.recommended_route,
                has_dominant_synthetic=res.has_dominant_synthetic,
                direct_net_payout=res.direct_net_payout,
                synthetic_worst_branch_net_payout=(
                    res.synthetic_worst_branch_net_payout
                ),
                synthetic_best_branch_net_payout=res.synthetic_best_branch_net_payout,
                synthetic_splits=[
                    SyntheticSplitLegView(
                        market_code=leg.market_code,
                        selection_code=leg.selection_code,
                        goal_line=leg.goal_line,
                        odds=leg.odds,
                        stake_yuan=leg.stake_yuan,
                        net_payout_after_tax=leg.net_payout_after_tax,
                    )
                    for leg in res.synthetic_splits
                ],
                advantage_yuan=res.advantage_yuan,
            )
        )

    missing_comp_fids = [
        leg.fixture_id
        for leg in payload.legs
        if not (leg.competition and leg.competition.strip())
    ]
    briefs_by_fid = (
        fx_store.fixture_briefs_by_ids(db, missing_comp_fids)
        if missing_comp_fids
        else {}
    )
    missing_cell_fids = sorted(
        {
            leg.fixture_id
            for leg in payload.legs
            if not (leg.calibration_cell_key and leg.calibration_cell_key.strip())
        }
    )
    book_entries: dict[tuple[int, str, str], decision.Entry] = {}
    if missing_cell_fids:
        loaded_cal = _load_request_calibration(request)
        now_utc = datetime.now(UTC)
        raw_book = (
            decision.read_book(
                db, now_utc, missing_cell_fids, loaded_calibration=loaded_cal
            )
            if loaded_cal is not None
            else decision.read_book(db, now_utc, missing_cell_fids)
        )
        book_entries = {(k[0], str(k[1]), k[2]): v for k, v in raw_book.items()}
    leg_nodes: list[ParlayLegNode] = []
    for leg in payload.legs:
        comp_name = (
            leg.competition.strip()
            if leg.competition and leg.competition.strip()
            else (
                str(brief.competition or "")
                if (brief := briefs_by_fid.get(leg.fixture_id)) is not None
                else ""
            )
        )
        corr_meta = ParlayLegCorrelationMeta(
            fixture_id=leg.fixture_id,
            competition=comp_name,
            business_date=leg.business_date,
            calibration_cell_key=_resolve_server_leg_cell_key(leg, book_entries),
            stadium_cluster=(
                leg.stadium_cluster
                if leg.stadium_cluster is not None
                else venues_mod.resolve_fixture_stadium_cluster(db, leg.fixture_id)
            ),
        )
        leg_nodes.append(
            ParlayLegNode(
                leg_ref=leg.leg_ref,
                fixture_id=leg.fixture_id,
                business_date=leg.business_date,
                home_team=leg.home_team,
                away_team=leg.away_team,
                kickoff_utc=datetime.fromisoformat(leg.kickoff_utc),
                menu_batch_id=leg.menu_batch_id,
                market_code=leg.market_code,
                selection_code=leg.selection_code,
                odds=leg.odds,
                p_hat=leg.p_hat,
                sigma_p=leg.sigma_p,
                goal_line=leg.goal_line,
                correlation_group=leg.correlation_group,
                sharp_velocity_pp_per_15m=leg.sharp_velocity_pp_per_15m,
                is_open=leg.is_open,
                parlay_eligible=leg.parlay_eligible,
                adverse_selection_trap=leg.adverse_selection_trap,
                anchor_tier=leg.anchor_tier,
                correlation_meta=corr_meta,
            )
        )

    try:
        matched = match_global_two_leg_parlays(
            leg_nodes,
            stake_yuan=float(payload.stake_yuan),
            bankroll_yuan=payload.bankroll_yuan,
            existing_prize_by_tax_group=exposure_map,
            rho_stress=payload.rho_stress,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ParlayOptimizeResponse(
        matched_parlays=[
            MatchedParlayView(
                leg_a_ref=m.leg_a_ref,
                leg_b_ref=m.leg_b_ref,
                joint_tax_group=m.joint_tax_group,
                shifts_tax_group=m.shifts_tax_group,
                sequential_hedgeable=m.sequential_hedgeable,
                leg2_lock_profit_max_no_price=m.leg2_lock_profit_max_no_price,
                signal_ttl_seconds=m.signal_ttl_seconds,
                walk_away_joint_odds_floor=m.walk_away_joint_odds_floor,
                expected_after_tax_log_utility_gain=(
                    m.expected_after_tax_log_utility_gain
                ),
                joint_odds=m.joint_odds,
                p_joint_lower=m.p_joint_lower,
                after_tax_ev_lower=m.after_tax_ev_lower,
                tax_zone=m.tax_zone,
                same_group_existing_prize=m.same_group_existing_prize,
                stake_yuan=m.stake_yuan,
            )
            for m in matched
        ],
        cross_pool_checks=cross_pool_views,
        tax_exposure_used=exposure_map,
    )
