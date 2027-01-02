"""投注 API：注级建议、票级回录与复盘列表(票 23/36)。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from goalx_backend.api.bet_parlay import (
    build_paper_account_view,
    build_pool_slip_preview,
    compute_companion_legs,
    compute_parlay_optimize,
    persist_pool_slip,
)
from goalx_backend.api.bet_presenters import (
    _bet_view,
    _briefs_for_rows,
    _load_request_calibration,
    _mode_summary_view,
    _persist_new_bet,
    _receipt_view,
    _replay_or_conflict,
    _slip_view,
)
from goalx_backend.api.bet_schemas import (
    BetCancelPayload,
    BetCreate,
    BetExecutionReceiptView,
    BetsHistoryPageView,
    BetsSummaryView,
    BetView,
    CompanionLegsRequest,
    CompanionLegsResponse,
    ExecutionReceiptCreate,
    PaperAccountView,
    ParlayOptimizeRequest,
    ParlayOptimizeResponse,
    PoolSlipCreate,
    PoolSlipPreview,
    PoolSlipPreviewRequest,
    SlipCreate,
    SlipView,
    StakeAdviceRequest,
    _bet_conflict_schema,
    _price_mismatch_schema,
)
from goalx_backend.api.deps import ReadOnlyDbDep, get_db
from goalx_backend.betting import approval, decision, summary, ticket
from goalx_backend.betting import clv as clv_mod
from goalx_backend.betting import settle as settle_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.bet_review import review_views
from goalx_backend.betting.bets import (
    ActualTerms,
    BetEligibilityError,
    ExecutionReceiptDraft,
    IntentConflictError,
    PriceMismatchError,
    ReceiptConflictError,
    intent_fingerprint,
    record_execution_receipt,
    record_purchase,
)
from goalx_backend.betting.staking import StakeSuggestion, suggest_stake
from goalx_backend.betting.tax_cliff import (
    PortfolioKellyResponse,
    TaxCliffEvaluation,
    TaxCliffRequest,
    TaxGroupExposureView,
    TaxLegRef,
    build_tax_group_exposure_view,
    compute_conditional_tax_group_prize,
    evaluate_tax_cliff,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import corpus_duckdb, mapping
from goalx_backend.data.quote_evidence import bind_quote_reads
from goalx_backend.db import connect, table_exists
from goalx_backend.errors import GoalxError
from goalx_backend.models import (
    BetMode,
    LegInput,
)

router = APIRouter(tags=["bets"])


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


LIST_LIMIT = 100


def _normalize_tax_group(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("jingcai:"):
        cleaned = cleaned.removeprefix("jingcai:").strip()
    return cleaned or None


@router.post(
    "/api/v1/stake-advice",
    summary="建议仓位(只读): 纸面 flat / 真金 ¼Kelly + 免税硬帽截断",
    response_model=StakeSuggestion,
)
def stake_advice(request: Request, payload: StakeAdviceRequest) -> StakeSuggestion:
    """
    只读注额建议（票 wb-06 / v4 Ex-C8 / v4.0.1 Ex-H3，不自动改单）。

    EV≤0 → ¥0；paper 一律 flat；live = ¼ fractional Kelly × Baker-McHale 收缩 +
    ``evaluate_tax_cliff`` 免税硬帽截断（实时汇总同计税组在途真金潜在最高奖金）。
    """
    eff_existing = (
        0.0
        if payload.same_group_existing_prize is None
        else payload.same_group_existing_prize
    )
    eff_cap = 0.05 if payload.cap_fraction is None else payload.cap_fraction
    eff_shrink = 1.0 if payload.shrinkage_factor is None else payload.shrinkage_factor
    norm_tg = _normalize_tax_group(payload.tax_group)
    if payload.mode is BetMode.LIVE and norm_tg is not None:
        settings: Settings = (
            getattr(request.app.state, "settings", None) or get_settings()
        )
        if settings.db_path.is_file():
            ro_conn = connect(settings.db_path, readonly=True)
            try:
                if table_exists(ro_conn, "bets"):
                    open_bets = bt_store.open_live_fixed_bets_for_tax(ro_conn)
                    draft_legs = (
                        [
                            TaxLegRef(
                                fixture_id=lg.fixture_id,
                                market_code=lg.market_code,
                                selection_code=lg.selection_code,
                                goal_line=lg.goal_line,
                            )
                            for lg in payload.legs
                        ]
                        if payload.legs
                        else None
                    )
                    server_existing = compute_conditional_tax_group_prize(
                        open_bets,
                        target_tax_group=norm_tg,
                        draft_legs=draft_legs,
                    )
                    eff_existing = max(eff_existing, server_existing)
            finally:
                ro_conn.close()
    return suggest_stake(
        payload.mode,
        payload.bankroll,
        payload.ev,
        payload.odds,
        eff_cap,
        same_group_existing_prize=eff_existing,
        shrinkage_factor=eff_shrink,
        p_hat=payload.p_hat,
        sigma_p=payload.sigma_p,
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
    return build_pool_slip_preview(payload, db)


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
    return persist_pool_slip(payload, db)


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
    return build_paper_account_view(db)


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
    return compute_companion_legs(request, payload, db)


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
    return compute_parlay_optimize(request, payload, db)
