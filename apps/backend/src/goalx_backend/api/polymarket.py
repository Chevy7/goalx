"""
Polymarket 公开只读影子监控 API（Ticket 17 / Rule R6）。

严格只读：无任何下单、签名、钱包或写请求端点。
非 ``90m_3way`` 或未映射规则合约硬性置 ``comparable_to_90m_had=False`` 与
``net_edge=None``；``90m_3way`` 必须带明确 ``outcome``（``h``/``d``/``a``）
才能匹配对应 90m 概率计算扣费净边际（杜绝拿主胜概率误对平/客合约）。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.evaluation import polymarket_markout as pmm
from goalx_backend.evaluation import polymarket_replay as pmr
from goalx_backend.modelling import polymarket_derivatives as pmd
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import IsoTimestamp

router = APIRouter(tags=["polymarket"])


class PolymarketLevelView(BaseModel):
    """L2 单档买卖挂单。"""

    price: float
    size_usdc: float


class PolymarketVwapQuoteView(BaseModel):
    """指定名义规模吃单 VWAP 滑点试算（含单源扣费净边际）。"""

    notional_usdc: float
    vwap_price: float | None = None
    filled_usdc: float
    unfilled_usdc: float
    fully_filled: bool
    slippage_vs_top: float | None = None
    net_edge: float | None = None


class PolymarketDiagnosticReferenceView(BaseModel):
    """只读长期盘蒙特卡洛诊断参考（G2 选项 A：不入影子胜率/Markout 分母）。"""

    source: str = "m2_monte_carlo"
    target: str | None = None
    team: str | None = None
    competition: str | None = None
    prob_point: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    runs: int = 0
    seed: int = 0
    scoring_eligible: bool = False


class PolymarketShadowMarketView(BaseModel):
    """Polymarket 只读影子市场视图（含硬性合约结算语义锁与衍生盘定价头）。"""

    market_id: str
    fixture_id: int | None = None
    outcome: str | None = None
    title: str
    contract_semantics: str
    comparable_to_90m_had: bool
    rules_hash: str
    postponement_clause: str | None = None
    fee_bps: float = 0.0
    observed_at: str
    bids: list[PolymarketLevelView] = Field(default_factory=list)
    asks: list[PolymarketLevelView] = Field(default_factory=list)
    vwap_ladder: list[PolymarketVwapQuoteView] = Field(default_factory=list)
    fair_prob_90m: float | None = None
    lag_seconds: float | None = None
    net_edge: float | None = None
    derivative_line: float | None = None
    push_rule: str | None = None
    fair_contract_prob: float | None = None
    fair_prob_ci: Annotated[list[float], Field(min_length=2, max_length=2)] | None = (
        None
    )
    scoring_eligible: bool = False
    diagnostic_reference: PolymarketDiagnosticReferenceView | None = None


class PolymarketThreeWayOverroundView(BaseModel):
    """三向买盘合成 Overround 单档视图（MD-05 / Ex-4）。"""

    notional_usdc: float
    overround: float | None = None
    sum_vwap: float | None = None
    partial_depth: bool = False
    missing_outcomes: list[str] = Field(default_factory=list)


class PolymarketOutcomeEquivalenceView(BaseModel):
    """单向及互补方向 ``Yes`` vs ``No`` 等价滑点路径对比。"""

    outcome: str
    yes_vwap_500: float | None = None
    yes_full_500: bool = False
    no_vwap_500: float | None = None
    no_full_500: bool = False
    split_others_vwap_500: float | None = None
    split_others_full_500: bool = False
    best_complement_route: str | None = None
    complement_savings_pp: float | None = None
    net_edge_500: float | None = None


class PolymarketFixtureSynthesisView(BaseModel):
    """单场 Polymarket 同场三向合成微观结构与尖锐变盘时滞视图。"""

    comparable_to_90m_had: bool
    primary_semantics: str
    overround_ladder: list[PolymarketThreeWayOverroundView] = Field(
        default_factory=list
    )
    outcomes: list[PolymarketOutcomeEquivalenceView] = Field(default_factory=list)
    total_top5_depth_usdc: float = 0.0
    best_outcome: str | None = None
    best_side_label: str | None = None
    best_vwap_500: float | None = None
    best_net_edge_500: float | None = None
    lag_seconds: float | None = None
    lag_status: str = "no_sharp_jump"
    observed_at: str | None = None
    market_count: int = 0


def build_fixture_synthesis_view(
    raw_rows: list[dict[str, object]],
    *,
    fair_probs_90m: Mapping[str, float] | None = None,
    lag_seconds: float | None = None,
    lag_status: str = "no_sharp_jump",
) -> PolymarketFixtureSynthesisView | None:
    """将单场 Polymarket 原始市场列表合成为三向 Overround 与等价路径视图。"""
    if not raw_rows:
        return None
    syn = pmr.synthesize_90m_3way_group(raw_rows, fair_probs_90m=fair_probs_90m)
    obs_latest = max((str(r.get("observed_at") or "") for r in raw_rows), default=None)
    eff_lag_status = lag_status if syn.comparable_to_90m_had else "semantic_isolated"
    eff_lag_sec = lag_seconds if syn.comparable_to_90m_had else None
    return PolymarketFixtureSynthesisView(
        comparable_to_90m_had=syn.comparable_to_90m_had,
        primary_semantics=syn.primary_semantics,
        overround_ladder=[
            PolymarketThreeWayOverroundView(
                notional_usdc=b.notional_usdc,
                overround=b.overround,
                sum_vwap=b.sum_vwap,
                partial_depth=b.partial_depth,
                missing_outcomes=list(b.missing_outcomes),
            )
            for b in syn.overround_ladder
        ],
        outcomes=[
            PolymarketOutcomeEquivalenceView(
                outcome=q.outcome,
                yes_vwap_500=q.yes_vwap_500,
                yes_full_500=q.yes_full_500,
                no_vwap_500=q.no_vwap_500,
                no_full_500=q.no_full_500,
                split_others_vwap_500=q.split_others_vwap_500,
                split_others_full_500=q.split_others_full_500,
                best_complement_route=q.best_complement_route,
                complement_savings_pp=q.complement_savings_pp,
                net_edge_500=q.net_edge_500,
            )
            for q in syn.outcomes
        ],
        total_top5_depth_usdc=syn.total_top5_depth_usdc,
        best_outcome=syn.best_outcome,
        best_side_label=syn.best_side_label,
        best_vwap_500=syn.best_vwap_500,
        best_net_edge_500=syn.best_net_edge_500,
        lag_seconds=eff_lag_sec,
        lag_status=eff_lag_status,
        observed_at=obs_latest or None,
        market_count=len(raw_rows),
    )


def _build_3way_shadow_view(
    row: Mapping[str, object],
    *,
    asks: list[pm.OrderbookLevel] | tuple[pm.OrderbookLevel, ...],
    bids: list[pm.OrderbookLevel] | tuple[pm.OrderbookLevel, ...],
    fee_bps: float,
    fee_rate: float,
    fair_probs_90m: Mapping[str, float] | None,
) -> PolymarketShadowMarketView:
    outcome_raw = row.get("outcome")
    outcome = str(outcome_raw) if outcome_raw in {"h", "d", "a"} else None
    fair_prob = (
        float(fair_probs_90m[outcome])
        if outcome is not None
        and fair_probs_90m is not None
        and outcome in fair_probs_90m
        else None
    )
    ladder: list[PolymarketVwapQuoteView] = []
    edge_500: float | None = None
    for notional in pm.DEFAULT_NOTIONAL_LADDER:
        fill = pmr.simulate_vwap_fill(asks, notional)
        quote_edge = (
            round(fair_prob - (fill.vwap_price + fee_rate), 6)
            if fair_prob is not None and fill.vwap_price is not None
            else None
        )
        ladder.append(
            PolymarketVwapQuoteView(
                notional_usdc=fill.notional_usdc,
                vwap_price=fill.vwap_price,
                filled_usdc=fill.filled_usdc,
                unfilled_usdc=fill.unfilled_usdc,
                fully_filled=fill.fully_filled,
                slippage_vs_top=fill.slippage_vs_top,
                net_edge=quote_edge,
            )
        )
        if notional == 500.0:  # noqa: PLR2004
            edge_500 = quote_edge
    fixture_raw = row.get("fixture_id")
    fixture_id = int(fixture_raw) if isinstance(fixture_raw, int) else None
    postpone_raw = row.get("postponement_clause")
    postponement_clause = str(postpone_raw) if postpone_raw is not None else None
    return PolymarketShadowMarketView(
        market_id=str(row["market_id"]),
        fixture_id=fixture_id,
        outcome=outcome,
        title=str(row["title"]),
        contract_semantics="90m_3way",
        comparable_to_90m_had=True,
        rules_hash=str(row["rules_hash"]),
        postponement_clause=postponement_clause,
        fee_bps=fee_bps,
        observed_at=str(row["observed_at"]),
        bids=[
            PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc) for lv in bids
        ],
        asks=[
            PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc) for lv in asks
        ],
        vwap_ladder=ladder,
        fair_prob_90m=round(fair_prob, 4) if fair_prob is not None else None,
        lag_seconds=None,
        net_edge=edge_500,
        scoring_eligible=fair_prob is not None and edge_500 is not None,
    )


def _build_diagnostic_reference_view(
    spec: pmd.DerivativeContractSpec,
    outright_ref: pmd.OutrightSimulationResult | None,
) -> PolymarketDiagnosticReferenceView:
    if outright_ref is not None:
        return PolymarketDiagnosticReferenceView(
            source="m2_monte_carlo",
            target=outright_ref.target,
            team=outright_ref.team,
            competition=spec.competition,
            prob_point=round(outright_ref.prob_point, 6),
            ci_low=round(outright_ref.ci_low, 6),
            ci_high=round(outright_ref.ci_high, 6),
            runs=outright_ref.runs,
            seed=outright_ref.seed,
            scoring_eligible=False,
        )
    return PolymarketDiagnosticReferenceView(
        source="m2_monte_carlo",
        target=spec.outright_target,
        team=spec.team_name,
        competition=spec.competition,
        scoring_eligible=False,
    )


def _build_derivative_ladder(
    spec: pmd.DerivativeContractSpec,
    asks: list[pm.OrderbookLevel] | tuple[pm.OrderbookLevel, ...],
    *,
    fee_rate: float,
    score_matrix: ScoreMatrix | None,
    can_score: bool,
) -> tuple[list[PolymarketVwapQuoteView], float | None]:
    ladder: list[PolymarketVwapQuoteView] = []
    edge_500: float | None = None
    for notional in pm.DEFAULT_NOTIONAL_LADDER:
        fill = pmr.simulate_vwap_fill(asks, notional)
        quote_edge: float | None = None
        if can_score and fill.vwap_price is not None:
            priced = pmd.price_polymarket_derivative(
                spec,
                score_matrix=score_matrix,
                vwap_price=fill.vwap_price,
                fee_rate=fee_rate,
            )
            quote_edge = (
                round(priced.net_edge, 6) if priced.net_edge is not None else None
            )
        ladder.append(
            PolymarketVwapQuoteView(
                notional_usdc=fill.notional_usdc,
                vwap_price=fill.vwap_price,
                filled_usdc=fill.filled_usdc,
                unfilled_usdc=fill.unfilled_usdc,
                fully_filled=fill.fully_filled,
                slippage_vs_top=fill.slippage_vs_top,
                net_edge=quote_edge,
            )
        )
        if notional == 500.0:  # noqa: PLR2004
            edge_500 = quote_edge
    return ladder, edge_500


def _extract_levels(raw: object) -> tuple[pm.OrderbookLevel, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(lv for lv in raw if isinstance(lv, pm.OrderbookLevel))


def _build_derivative_shadow_view(
    row: Mapping[str, object],
    *,
    raw_semantics: str,
    fee_bps: float,
    fee_rate: float,
    score_matrix: ScoreMatrix | None,
    outright_ref: pmd.OutrightSimulationResult | None,
) -> PolymarketShadowMarketView:
    title = str(row["title"])
    rules_text = str(row.get("rules_text") or "")
    asks = _extract_levels(row.get("asks"))
    bids = _extract_levels(row.get("bids"))
    # Fail closed if stored rules_text is missing or ambiguous (Ex-E9).
    spec = pmd.parse_derivative_contract_spec(title, rules_text)
    if spec.semantics == "unmapped_rule":
        eff_semantics = (
            "outright"
            if raw_semantics == "outright" and not rules_text.strip()
            else "unmapped_rule"
        )
    else:
        eff_semantics = spec.semantics

    diag_ref = (
        _build_diagnostic_reference_view(spec, outright_ref)
        if eff_semantics == "outright"
        else None
    )
    can_score = (
        eff_semantics in {"ou_90m", "ah_90m", "to_advance"} and score_matrix is not None
    )
    fair_contract_prob: float | None = None
    fair_prob_ci: list[float] | None = None
    scoring_eligible = False
    if can_score:
        base = pmd.price_polymarket_derivative(
            spec, score_matrix=score_matrix, vwap_price=None, fee_rate=fee_rate
        )
        if base.fair_contract_prob is not None:
            fair_contract_prob = round(base.fair_contract_prob, 6)
        if base.fair_prob_ci is not None:
            fair_prob_ci = [
                round(base.fair_prob_ci[0], 6),
                round(base.fair_prob_ci[1], 6),
            ]
        scoring_eligible = base.scoring_eligible

    ladder, edge_500 = _build_derivative_ladder(
        spec,
        asks,
        fee_rate=fee_rate,
        score_matrix=score_matrix,
        can_score=can_score,
    )
    is_non_scored = eff_semantics in {"outright", "unmapped_rule"}
    is_line_market = eff_semantics in {"ou_90m", "ah_90m"}
    fixture_raw = row.get("fixture_id")
    postpone_raw = row.get("postponement_clause")
    # G2 Option A + Rule R6: non-90m_3way NEVER comparable, fair_prob_90m ALWAYS None.
    return PolymarketShadowMarketView(
        market_id=str(row["market_id"]),
        fixture_id=int(fixture_raw) if isinstance(fixture_raw, int) else None,
        outcome=None,
        title=title,
        contract_semantics=eff_semantics,
        comparable_to_90m_had=False,
        rules_hash=str(row["rules_hash"]),
        postponement_clause=str(postpone_raw) if postpone_raw is not None else None,
        fee_bps=fee_bps,
        observed_at=str(row["observed_at"]),
        bids=[
            PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc) for lv in bids
        ],
        asks=[
            PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc) for lv in asks
        ],
        vwap_ladder=ladder,
        fair_prob_90m=None,
        lag_seconds=None,
        net_edge=None if is_non_scored else edge_500,
        derivative_line=spec.line if is_line_market else None,
        push_rule=spec.push_rule if is_line_market else None,
        fair_contract_prob=None if eff_semantics == "outright" else fair_contract_prob,
        fair_prob_ci=None if eff_semantics == "outright" else fair_prob_ci,
        scoring_eligible=False if eff_semantics == "outright" else scoring_eligible,
        diagnostic_reference=diag_ref,
    )


def build_shadow_market_views(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    fixture_id: int | None = None,
    as_of: str | None = None,
    fair_probs_90m: Mapping[str, float] | None = None,
    score_matrix: ScoreMatrix | None = None,
    outright_references: Mapping[str, pmd.OutrightSimulationResult] | None = None,
) -> list[PolymarketShadowMarketView]:
    """无锁读取 DuckDB 视图并装配带语义隔离与衍生盘精确估值的只读影子视图。"""
    raw_rows = pm.read_polymarket_shadow_rows(
        duck_con, fixture_id=fixture_id, as_of=as_of
    )
    views: list[PolymarketShadowMarketView] = []
    out_refs = outright_references or {}
    for row in raw_rows:
        semantics = str(row["contract_semantics"])
        fee_bps = max(0.0, float(row.get("fee_bps") or 0.0))
        fee_rate = fee_bps / 10_000.0
        if semantics == "90m_3way":
            views.append(
                _build_3way_shadow_view(
                    row,
                    asks=row["asks"],
                    bids=row["bids"],
                    fee_bps=fee_bps,
                    fee_rate=fee_rate,
                    fair_probs_90m=fair_probs_90m,
                )
            )
        else:
            views.append(
                _build_derivative_shadow_view(
                    row,
                    raw_semantics=semantics,
                    fee_bps=fee_bps,
                    fee_rate=fee_rate,
                    score_matrix=score_matrix,
                    outright_ref=out_refs.get(str(row["market_id"])),
                )
            )
    return views


@router.get(
    "/api/v1/polymarket/shadow",
    summary="Polymarket 只读影子监控列表(含语义锁与 VWAP 阶梯)",
    response_model=list[PolymarketShadowMarketView],
    responses={422: {"description": "as_of 缺少时区信息或格式非法"}},
)
def list_polymarket_shadow(
    fixture_id: Annotated[int | None, Query(description="按 fixture_id 过滤")] = None,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO)")
    ] = None,
) -> list[PolymarketShadowMarketView]:
    """无锁读取已录制 Polymarket 影子快照（无记录时诚实返回空列表）。"""
    try:
        moment = (
            pm.normalize_utc_iso(as_of, "as_of")
            if as_of is not None
            else datetime.now(UTC).isoformat(timespec="microseconds")
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with corpus_duckdb.reader() as duck_con:
        return build_shadow_market_views(duck_con, fixture_id=fixture_id, as_of=moment)


class PolymarketAutoPullView(BaseModel):
    """单次防狙击自动撤单事件。"""

    triggered_at: str
    effective_at: str
    reason: str
    velocity_pp_per_15m: float


class PolymarketMarkoutFillView(BaseModel):
    """单笔回放成交与因果 +10s / +60s / ClosingLine Markout。"""

    mode: str
    market_id: str
    side: str
    filled_at: str
    fill_price: float
    size_usdc: float
    fee_cost: float
    mid_10s: float | None = None
    mid_60s: float | None = None
    closing_fair_prob: float | None = None
    markout_10s: float | None = None
    markout_60s: float | None = None
    markout_close: float | None = None
    sniped: bool = False
    trigger_reason: str
    trade_id: str | None = None


class PolymarketModeMarkoutSummaryView(BaseModel):
    """Maker 或 Taker 单模式聚合统计。"""

    mode: str
    fill_count: int = 0
    sniped_fills: int = 0
    turnover_usdc: float = 0.0
    mean_markout_10s: float | None = None
    cumulative_markout_10s_usdc: float = 0.0
    mean_markout_60s: float | None = None
    cumulative_markout_60s_usdc: float = 0.0
    mean_markout_close: float | None = None
    cumulative_markout_close_usdc: float = 0.0


class PolymarketMarkoutLabResponse(BaseModel):
    """Polymarket 只读 Maker vs Taker 因果磁带回放实验室读模型。"""

    status: str
    market_id: str | None = None
    as_of: str
    cancel_latency_seconds: float
    reaction_delay_seconds: float
    recorded_frame_count: int = 0
    recorded_trade_count: int = 0
    maker: PolymarketModeMarkoutSummaryView
    taker: PolymarketModeMarkoutSummaryView
    auto_pulls: list[PolymarketAutoPullView] = Field(default_factory=list)
    auto_pull_counts: dict[str, int] = Field(default_factory=dict)
    fills: list[PolymarketMarkoutFillView] = Field(default_factory=list)
    note: str = ""


def _empty_mode_summary(mode: str) -> PolymarketModeMarkoutSummaryView:
    return PolymarketModeMarkoutSummaryView(mode=mode)


@router.get(
    "/api/v1/polymarket/markout-lab",
    summary="Polymarket 只读 Maker/Taker 双模因果 Markout 回放实验室",
    response_model=PolymarketMarkoutLabResponse,
    responses={422: {"description": "延迟参数非正或 as_of 缺少时区"}},
)
def get_polymarket_markout_lab(
    request: Request,
    market_id: Annotated[
        str | None, Query(description="指定 Polymarket market_id")
    ] = None,
    fixture_id: Annotated[int | None, Query(description="按 fixture_id 过滤")] = None,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO)")
    ] = None,
    cancel_latency_seconds: Annotated[
        float, Query(gt=0, description="Maker 撤单物理延迟(秒，必须 > 0)")
    ] = 2.0,
    reaction_delay_seconds: Annotated[
        float, Query(gt=0, description="Taker 吃单物理反应延迟(秒，必须 > 0)")
    ] = 2.0,
    order_size_usdc: Annotated[
        float, Query(gt=0, description="Maker 单笔被动挂单名义规模(USDC)")
    ] = 100.0,
) -> PolymarketMarkoutLabResponse:
    """
    只读查询已录制 L2 + ``trades`` 磁带并执行因果延迟防作弊回放。

    无录制磁带或缺少尖锐书商因果序列时诚实返回 ``status="insufficient_tape"``
    与空成交列表（严禁造假成交）。
    """
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    try:
        moment = (
            pm.normalize_utc_iso(as_of, "as_of")
            if as_of is not None
            else datetime.now(UTC).isoformat(timespec="microseconds")
        )
        cfg = pmm.MakerTakerReplayConfig(
            cancel_latency_seconds=cancel_latency_seconds,
            reaction_delay_seconds=reaction_delay_seconds,
            order_size_usdc=order_size_usdc,
        )
        cfg.validate()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with corpus_duckdb.reader(settings) as duck_con:
        target_ids: list[str] = []
        if market_id is not None and market_id.strip():
            target_ids = [market_id.strip()]
        else:
            rows = pm.read_polymarket_shadow_rows(
                duck_con, fixture_id=fixture_id, as_of=moment
            )
            target_ids = sorted(
                {str(r["market_id"]) for r in rows if r.get("market_id")}
            )
        hist = (
            pm.read_polymarket_orderbook_history(
                duck_con, market_ids=target_ids, as_of=moment
            )
            if target_ids
            else {}
        )
        trades = (
            pm.read_polymarket_trades(duck_con, market_ids=target_ids, as_of=moment)
            if target_ids
            else []
        )

    frame_count = sum(len(v) for v in hist.values())
    trade_count = len(trades)
    selected_id = target_ids[0] if target_ids else None
    note = (
        "尚无已录制 Polymarket L2 订单簿或逐笔成交磁带（零密钥只读等待录制）"
        if frame_count == 0 and trade_count == 0
        else (
            "已检测到录制磁带，当前尚未绑定同场尖锐书商潜变量因果序列，"
            "暂不伪造 Markout 成交"
        )
    )
    return PolymarketMarkoutLabResponse(
        status="insufficient_tape",
        market_id=selected_id,
        as_of=moment,
        cancel_latency_seconds=cfg.cancel_latency_seconds,
        reaction_delay_seconds=cfg.reaction_delay_seconds,
        recorded_frame_count=frame_count,
        recorded_trade_count=trade_count,
        maker=_empty_mode_summary("maker"),
        taker=_empty_mode_summary("taker"),
        auto_pulls=[],
        auto_pull_counts={
            "lineup_window_auto_pull": 0,
            "sharp_velocity_auto_pull": 0,
        },
        fills=[],
        note=note,
    )
