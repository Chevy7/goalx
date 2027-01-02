"""事实与结算 API：开奖导入、影响预览、结算批跑、bankroll 与成本摘要(票 23/36)。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal, cast

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError, model_validator

from goalx_backend import tasks
from goalx_backend.api.deps import ReadOnlyDbDep, WritablePeersDbDep, get_db
from goalx_backend.betting import account as account_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.settle import preview_draw_result_change, run_settlement
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data import today
from goalx_backend.data.ingest import uniform
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import atomic
from goalx_backend.models import DrawResultInput, IsoTimestamp, MoneyCny

router = APIRouter(tags=["results"])
DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


class DrawResultPayload(BaseModel):
    """一条开奖结果输入。"""

    fixture_id: int
    home_goals: int = Field(ge=0)
    away_goals: int = Field(ge=0)
    half_home_goals: int | None = Field(default=None, ge=0)
    half_away_goals: int | None = Field(default=None, ge=0)
    void: bool = False
    void_reason: str | None = None
    published_at: IsoTimestamp | None = None
    correction_reason: str | None = None


class DrawResultImport(BaseModel):
    """批量导入请求。"""

    results: list[DrawResultPayload] = Field(min_length=1)
    source: str = "manual"

    @model_validator(mode="after")
    def _reject_duplicate_fixtures(self) -> DrawResultImport:
        # 票 09：重复 fixture 令预览/导入分叉，入口即拒
        ids = [r.fixture_id for r in self.results]
        if len(set(ids)) != len(ids):
            raise ValueError("同一批次内 fixture_id 重复——分多条请求提交")
        return self


class DrawResultView(BaseModel):
    """一条开奖结果。"""

    fixture_id: int
    home_goals: int
    away_goals: int
    half_home_goals: int | None
    half_away_goals: int | None
    void: bool
    void_reason: str | None
    source: str
    published_at: str | None


class ImportResultView(BaseModel):
    """导入统计。"""

    imported: int


class DrawResultChangeView(BaseModel):
    """预览里一条结果变化。"""

    fixture_id: int
    is_correction: bool
    previous: dict[str, Any] | None = None
    replacement: dict[str, Any]


class AffectedBetPreviewView(BaseModel):
    """预览里一注受影响注的当前 vs 投影结算。"""

    bet_id: int
    mode: str
    purchased: bool
    status_current: str
    payout_current: float | None
    status_projected: str
    payout_projected: float | None
    delta_payout: float | None


class DrawResultPreviewResponse(BaseModel):
    """开奖导入影响预览(只读；导入才执行重算与冲正)。"""

    results: list[DrawResultChangeView]
    affected_bets: list[AffectedBetPreviewView]


class CostItemView(BaseModel):
    """一类已记账成本。"""

    category: str
    units: float
    amount_cny: float
    entries: int


class CostEntryView(BaseModel):
    """一条 CostLedger 独立成本明细（不混入投注盈亏与真金 Bankroll，WC-07）。"""

    id: int
    occurred_at: str
    category: str
    units: float
    amount_cny: float
    note: str | None = None


class CostEntryCreatePayload(BaseModel):
    """新增一条独立期间成本（人民币与 API credits 分列，WC-07 / Ex-A6）。"""

    category: Literal["data_subscription", "llm_api", "odds_api_credit", "other"]
    amount_cny: float = Field(default=0.0, ge=0.0)
    units: float = Field(default=0.0, ge=0.0)
    note: str | None = Field(default=None, max_length=300)
    occurred_at: IsoTimestamp | None = None

    @model_validator(mode="after")
    def _require_non_zero_cost(self) -> CostEntryCreatePayload:
        if self.amount_cny <= 0 and self.units <= 0:
            raise ValueError("amount_cny 与 units 至少一项须大于 0")
        return self


class CostSummaryView(BaseModel):
    """期间成本摘要(金额与 credits 分列；仅统计已记账成本)。"""

    since: str | None = None
    total_cny: float
    credits_used: float
    items: list[CostItemView]
    entries: list[CostEntryView] = Field(default_factory=list)


class SettlementRunResponse(BaseModel):
    """结算批跑统计。"""

    settled: int
    still_open: int
    won: int
    lost: int
    void: int


class BankrollEventView(BaseModel):
    """一条 bankroll 流水。"""

    id: int
    occurred_at: str
    kind: str
    amount_cny: float
    balance_after: float
    bet_id: int | None
    note: str | None


class TradingCurvePointView(BaseModel):
    """纯交易累计盈亏曲线节点（剔除出入金与期间成本，按计税组业务日扣税，WC-07）。"""

    date: str
    value: float
    after_tax_value: float | None = None


class FourStepAttributionView(BaseModel):
    """真金实盘四步税后归因瀑布（理论EV + 滑点 + CLV - 税负 + 残差 == 税后净利）。"""

    theoretical_ev: float = 0.0
    slippage_delta: float = 0.0
    clv_delta: float = 0.0
    tax_total: float = 0.0
    residual: float = 0.0
    realized_net_pnl: float = 0.0
    settled_n: int = 0
    receipts_n: int = 0
    clv_bets_n: int = 0


class BankrollResponse(BaseModel):
    """资金页数据（总余额与纯交易净盈亏/回撤/四步归因物理分栏，WC-07）。"""

    balance: float | None
    events: list[BankrollEventView]
    trading_net_pnl: float = 0.0
    trading_max_drawdown: float = 0.0
    trading_current_drawdown: float = 0.0
    trading_curve: list[TradingCurvePointView] = Field(default_factory=list)
    attribution: FourStepAttributionView = Field(
        default_factory=FourStepAttributionView
    )


class DepositPayload(BaseModel):
    """一笔入金输入。"""

    amount_cny: MoneyCny = Field(description="入金金额(人民币, 必须 > 0)")
    occurred_at: IsoTimestamp | None = Field(
        default=None, description="发生时点(UTC ISO); 缺省取服务器当前时间"
    )
    note: str | None = None


class WithdrawalPayload(BaseModel):
    """一笔真金出金输入（超额 422 拒绝，WC-07 / Ex-A6）。"""

    amount_cny: MoneyCny = Field(
        description="出金金额(人民币, 必须 > 0 且 <= 当前余额)"
    )
    occurred_at: IsoTimestamp | None = Field(
        default=None, description="发生时点(UTC ISO); 缺省取服务器当前时间"
    )
    note: str | None = None


class PendingDrawFixtureView(BaseModel):
    """待出赛果/在途关联场次视图（近 3 日已开赛无赛果 ∪ 所有挂未结注场次，WC-05）。"""

    fixture_id: int
    match_code: str | None = None
    business_date: str | None = None
    competition: str
    home_team: str
    away_team: str
    kickoff_utc: str
    has_open_bet: bool
    kicked_off: bool


class DepositCreatedView(BaseModel):
    """入金结果：新流水事件与入金后余额。"""

    event: BankrollEventView
    balance: float


class DrawSyncPendingItem(BaseModel):
    """待人工清单条目（票 42：无效场次/对不上/与库内不一致等 fail-closed 场次）。"""

    business_date: str
    code: str
    reason: str


class DrawSyncRunView(BaseModel):
    """一次赛果同步的元信息（来源/时点/场次数/待人工清单）。"""

    source: str
    observed_at: str
    business_dates: list[str]
    pages: int
    fetched: int
    imported: int
    unchanged: int
    unmatched: int
    pending_manual: list[DrawSyncPendingItem]


class DrawSyncStatusView(BaseModel):
    """同步状态（票 42）：上次同步 + 当前待出赛果数；从未同步时 last_run 为空。"""

    last_run: DrawSyncRunView | None
    pending_results: int = Field(description="已开赛、尚无开奖的竞彩场次数")


def _json_list(raw: str) -> list[Any]:
    """JSON 文本 → list（解析失败/非 list 按空值处理，fail-open 只影响展示）。"""
    try:
        value: object = json.loads(raw)
    except ValueError:
        return []
    if isinstance(value, list):
        return cast(list[Any], value)
    return []


def _pending_items(raw: str) -> list[DrawSyncPendingItem]:
    """JSON 文本 → 待人工清单（畸形条目跳过，不影响其余展示）。"""
    items: list[DrawSyncPendingItem] = []
    for entry in _json_list(raw):
        try:
            items.append(DrawSyncPendingItem.model_validate(entry))
        except ValidationError:
            continue
    return items


def _run_view(row: sqlite3.Row) -> DrawSyncRunView:
    """draw_sync_runs 行 → 视图。"""
    return DrawSyncRunView(
        source=str(row["source"]),
        observed_at=str(row["observed_at"]),
        business_dates=[str(item) for item in _json_list(str(row["business_dates"]))],
        pages=int(row["pages"]),
        fetched=int(row["fetched"]),
        imported=int(row["imported"]),
        unchanged=int(row["unchanged"]),
        unmatched=int(row["unmatched"]),
        pending_manual=_pending_items(str(row["pending_manual"])),
    )


@router.post(
    "/api/v1/draw-results",
    summary="导入官方开奖(唯一事实源)",
    status_code=201,
    responses={
        400: {"description": "更正缺少原因或账务需人工核查"},
        404: {"description": "比赛不存在"},
    },
)
def create_draw_results(
    payload: DrawResultImport, db: WritablePeersDbDep
) -> ImportResultView:
    """批量导入开奖结果; 更正需原因, 保留历史并原子重算与冲正。"""
    for item in payload.results:
        if fx_store.get_fixture(db, item.fixture_id) is None:
            raise HTTPException(
                status_code=404, detail=f"fixture {item.fixture_id} not found"
            )
    try:
        imported = import_draw_results(
            db, [_to_input(item, payload.source) for item in payload.results]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    today.invalidate_today_watermarks()
    return ImportResultView(imported=imported)


def _to_input(item: DrawResultPayload, source: str) -> DrawResultInput:
    """API 载荷 → 仓储输入。"""
    return DrawResultInput(
        fixture_id=item.fixture_id,
        home_goals=item.home_goals,
        away_goals=item.away_goals,
        half_home_goals=item.half_home_goals,
        half_away_goals=item.half_away_goals,
        void=item.void,
        void_reason=item.void_reason,
        source=source,
        published_at=item.published_at,
        correction_reason=item.correction_reason,
    )


@router.post(
    "/api/v1/draw-results/preview",
    summary="开奖导入影响预览(只读)",
    response_model=DrawResultPreviewResponse,
    responses={404: {"description": "比赛不存在"}},
)
def preview_draw_results(
    payload: DrawResultImport, db: DbDep
) -> DrawResultPreviewResponse:
    """预览结果变化与受影响注的当前 vs 投影结算; 不落库、不冲正。"""
    for item in payload.results:
        if fx_store.get_fixture(db, item.fixture_id) is None:
            raise HTTPException(
                status_code=404, detail=f"fixture {item.fixture_id} not found"
            )
    preview = preview_draw_result_change(
        db, [_to_input(item, payload.source) for item in payload.results]
    )
    return DrawResultPreviewResponse(
        results=[
            DrawResultChangeView(
                fixture_id=change.fixture_id,
                is_correction=change.is_correction,
                previous=change.previous,
                replacement=change.replacement,
            )
            for change in preview.results
        ],
        affected_bets=[
            AffectedBetPreviewView(
                bet_id=bet.bet_id,
                mode=bet.mode,
                purchased=bet.purchased,
                status_current=bet.status_current,
                payout_current=bet.payout_current,
                status_projected=bet.status_projected,
                payout_projected=bet.payout_projected,
                delta_payout=bet.delta_payout,
            )
            for bet in preview.affected_bets
        ],
    )


@router.get(
    "/api/v1/draw-results/pending",
    summary="待出赛果与在途未结场次(近 3 日已开赛无赛果 ∪ 全部挂未结注场次)",
    response_model=list[PendingDrawFixtureView],
)
def list_pending_draw_fixtures(db: ReadOnlyDbDep) -> list[PendingDrawFixtureView]:
    """返回近 3 日已开赛待出赛果场次与全部挂未结注场次（解决跨夜场隐身，WC-05）。"""
    now_dt = datetime.now(tz=UTC)
    now_iso = now_dt.isoformat(timespec="seconds")
    today_bdate = date.fromisoformat(fx_store.beijing_business_date(now_dt))
    window_dates = tuple(
        (today_bdate + timedelta(days=delta)).isoformat() for delta in (-2, -1, 0, 1)
    )
    open_ids = bt_store.open_bet_fixture_ids(db)
    rows = fx_store.pending_draw_fixtures_window(
        db,
        business_dates=window_dates,
        open_fixture_ids=open_ids,
        now_utc_iso=now_iso,
    )
    out: list[PendingDrawFixtureView] = []
    for row in rows:
        fid = int(row["fixture_id"])
        ko_str = str(row["kickoff_utc"])
        ko_dt = fx_store.kickoff_to_utc(ko_str)
        out.append(
            PendingDrawFixtureView(
                fixture_id=fid,
                match_code=(
                    str(row["match_code"]) if row["match_code"] is not None else None
                ),
                business_date=(
                    str(row["business_date"])
                    if row["business_date"] is not None
                    else None
                ),
                competition=str(row["competition"]),
                home_team=str(row["home_team"]),
                away_team=str(row["away_team"]),
                kickoff_utc=ko_str,
                has_open_bet=fid in open_ids,
                kicked_off=(ko_dt <= now_dt) if ko_dt is not None else False,
            )
        )
    return out


@router.get(
    "/api/v1/draw-results",
    summary="查询开奖结果",
    response_model=list[DrawResultView],
)
def list_draw_results(
    db: ReadOnlyDbDep, fixture_id: int | None = None
) -> list[DrawResultView]:
    """已导入的开奖结果(可按场次过滤; 票 04 D11 无过滤时最新 100)。"""
    if fixture_id is not None:
        row = rs_store.get_draw_result(db, fixture_id)
        rows = [row] if row is not None else []
    else:
        rows = rs_store.list_draw_results(db, limit=100)
    return [
        DrawResultView(
            fixture_id=int(row["fixture_id"]),
            home_goals=int(row["home_goals"]),
            away_goals=int(row["away_goals"]),
            half_home_goals=row["half_home_goals"],
            half_away_goals=row["half_away_goals"],
            void=bool(row["void"]),
            void_reason=row["void_reason"],
            source=str(row["source"]),
            published_at=row["published_at"],
        )
        for row in rows
    ]


@router.post(
    "/api/v1/draw-sync/run",
    summary="触发一次赛果自动同步(映射刷新+源T物化+官方兜底审计)",
    response_model=DrawSyncStatusView,
    responses={502: {"description": "同步源不可达或返回异常"}},
)
def run_draw_sync(db: DbDep) -> DrawSyncStatusView:
    """
    同步待出赛果(已开赛、无开奖的竞彩场次, 近 7 天窗口)。

    与定拍同链(票 76)：映射链刷新 → 源T 物化 → 官方 uniform 兜底+审计。
    官方终态(比分或无效判定)落库, 拒因行进待人工清单; 与库内不一致
    不自动冲正(人工兜底通道, ADR 0001)。
    """
    try:
        tasks.draw_results_sync()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail=f"draw sync source error: {exc}"
        ) from exc
    row = uniform.latest_sync_run(db)
    return DrawSyncStatusView(
        last_run=_run_view(row) if row is not None else None,
        pending_results=uniform.pending_result_count(db),
    )


@router.get(
    "/api/v1/draw-sync/status",
    summary="赛果同步状态",
    response_model=DrawSyncStatusView,
)
def get_draw_sync_status(db: ReadOnlyDbDep) -> DrawSyncStatusView:
    """上次同步元信息与当前待出赛果数; 从未同步时 last_run 为空。"""
    row = uniform.latest_sync_run(db)
    return DrawSyncStatusView(
        last_run=_run_view(row) if row is not None else None,
        pending_results=uniform.pending_result_count(db),
    )


@router.post(
    "/api/v1/settlements/run",
    summary="结算批跑",
    responses={400: {"description": "旧账异常, 需人工核查"}},
)
def run_settlements(db: DbDep) -> SettlementRunResponse:
    """对已开赛且有赛果的未结注执行官方规则结算。"""
    try:
        stats = run_settlement(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SettlementRunResponse(**stats)


@router.get("/api/v1/bankroll", summary="资金池状态")
def get_bankroll(db: ReadOnlyDbDep) -> BankrollResponse:
    """Bankroll 余额、最近变动与纯交易净值/四步税后归因（仅 live 模式，ADR 0002）。"""
    events = [
        BankrollEventView(
            id=int(row["id"]),
            occurred_at=str(row["occurred_at"]),
            kind=str(row["kind"]),
            amount_cny=float(row["amount_cny"]),
            balance_after=float(row["balance_after"]),
            bet_id=row["bet_id"],
            note=row["note"],
        )
        for row in bt_store.list_bankroll_events(db)
    ]
    live_face = account_mod.live_trading_and_attribution_face(db)
    attr = live_face.attribution
    after_by_date = dict(live_face.trading_after_tax_curve)
    return BankrollResponse(
        balance=bt_store.bankroll_balance(db),
        events=events,
        trading_net_pnl=live_face.trading_net_pnl,
        trading_max_drawdown=live_face.trading_max_drawdown,
        trading_current_drawdown=live_face.trading_current_drawdown,
        trading_curve=[
            TradingCurvePointView(
                date=d,
                value=v,
                after_tax_value=after_by_date.get(d, v),
            )
            for d, v in live_face.trading_curve
        ],
        attribution=FourStepAttributionView(
            theoretical_ev=attr.theoretical_ev,
            slippage_delta=attr.slippage_delta,
            clv_delta=attr.clv_delta,
            tax_total=attr.tax_total,
            residual=attr.residual,
            realized_net_pnl=attr.realized_net_pnl,
            settled_n=attr.settled_n,
            receipts_n=attr.receipts_n,
            clv_bets_n=attr.clv_bets_n,
        ),
    )


@router.post(
    "/api/v1/bankroll/deposits",
    summary="记录入金(live 资金)",
    status_code=201,
    response_model=DepositCreatedView,
    responses={400: {"description": "入金金额非法(≤0)"}},
)
def create_deposit(payload: DepositPayload, db: DbDep) -> DepositCreatedView:
    """记录一笔入金(kind=deposit)；返回入金事件与最新余额。无鉴权(单用户产品既定)。"""
    try:
        row = bt_store.record_deposit(
            db,
            payload.amount_cny,
            note=payload.note,
            occurred_at=payload.occurred_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = BankrollEventView(
        id=int(row["id"]),
        occurred_at=str(row["occurred_at"]),
        kind=str(row["kind"]),
        amount_cny=float(row["amount_cny"]),
        balance_after=float(row["balance_after"]),
        bet_id=row["bet_id"],
        note=row["note"],
    )
    return DepositCreatedView(event=event, balance=float(row["balance_after"]))


@router.post(
    "/api/v1/bankroll/withdrawals",
    summary="记录出金(live 资金; 超出当前可用余额返回 422)",
    status_code=201,
    response_model=DepositCreatedView,
    responses={
        400: {"description": "出金金额非法(≤0)"},
        422: {"description": "出金金额超出当前可用真金余额"},
    },
)
def create_withdrawal(payload: WithdrawalPayload, db: DbDep) -> DepositCreatedView:
    """记录一笔真金出金(kind=withdraw)；绝不触碰任何投注盈亏与回撤指标。"""
    try:
        row = bt_store.record_withdrawal(
            db,
            payload.amount_cny,
            note=payload.note,
            occurred_at=payload.occurred_at,
        )
    except bt_store.InsufficientBankrollError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = BankrollEventView(
        id=int(row["id"]),
        occurred_at=str(row["occurred_at"]),
        kind=str(row["kind"]),
        amount_cny=float(row["amount_cny"]),
        balance_after=float(row["balance_after"]),
        bet_id=row["bet_id"],
        note=row["note"],
    )
    return DepositCreatedView(event=event, balance=float(row["balance_after"]))


@router.post(
    "/api/v1/costs",
    summary="记录一条独立期间成本(CostLedger; 不混入投注盈亏与真金 Bankroll)",
    status_code=201,
    response_model=CostEntryView,
)
def create_cost_entry(payload: CostEntryCreatePayload, db: DbDep) -> CostEntryView:
    """向 CostLedger 追加数据订阅、LLM 调用、API credit 或其他独立运营成本。"""
    with atomic(db):
        entry_id = rs_store.record_cost(
            db,
            payload.category,
            units=payload.units,
            amount_cny=round(payload.amount_cny, 2),
            note=payload.note.strip()
            if payload.note and payload.note.strip()
            else None,
            occurred_at=payload.occurred_at,
        )
    row = rs_store.get_cost_entry(db, entry_id)
    if row is None:  # pragma: no cover - defensive
        raise HTTPException(status_code=500, detail="cost entry vanished after insert")
    return CostEntryView(
        id=int(row["id"]),
        occurred_at=str(row["occurred_at"]),
        category=str(row["category"]),
        units=float(row["units"] or 0.0),
        amount_cny=float(row["amount_cny"] or 0.0),
        note=row["note"],
    )


@router.get(
    "/api/v1/costs/summary",
    summary="期间成本摘要(金额/credits 分列 + 最近明细)",
    response_model=CostSummaryView,
)
def get_cost_summary(
    db: DbDep,
    since: Annotated[
        str | None, Query(description="期间起点(UTC ISO); 默认全部已记账")
    ] = None,
) -> CostSummaryView:
    """已记账成本聚合; 未记录的成本不在内, 不视为总成本已覆盖。"""
    rows = rs_store.cost_summary(db, since)
    items = [
        CostItemView(
            category=str(row["category"]),
            units=float(row["units"] or 0),
            amount_cny=float(row["amount_cny"] or 0),
            entries=int(row["entries"]),
        )
        for row in rows
    ]
    entry_rows = rs_store.list_cost_entries(db, since_utc=since, limit=50)
    entries = [
        CostEntryView(
            id=int(r["id"]),
            occurred_at=str(r["occurred_at"]),
            category=str(r["category"]),
            units=float(r["units"] or 0.0),
            amount_cny=float(r["amount_cny"] or 0.0),
            note=r["note"],
        )
        for r in entry_rows
    ]
    credits_total = sum(
        item.units for item in items if item.category == "odds_api_credit"
    )
    return CostSummaryView(
        since=since,
        total_cny=round(sum(item.amount_cny for item in items), 2),
        credits_used=credits_total,
        items=items,
        entries=entries,
    )
