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
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from goalx_backend.data import corpus_duckdb
from goalx_backend.data.ingest import polymarket as pm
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


class PolymarketShadowMarketView(BaseModel):
    """Polymarket 只读影子市场视图（含硬性合约结算语义锁）。"""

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
    syn = pm.synthesize_90m_3way_group(raw_rows, fair_probs_90m=fair_probs_90m)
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


def build_shadow_market_views(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    fixture_id: int | None = None,
    as_of: str | None = None,
    fair_probs_90m: Mapping[str, float] | None = None,
) -> list[PolymarketShadowMarketView]:
    """无锁读取 DuckDB 视图并装配带语义隔离与扣费 VWAP 阶梯的只读影子视图。"""
    raw_rows = pm.read_polymarket_shadow_rows(
        duck_con, fixture_id=fixture_id, as_of=as_of
    )
    views: list[PolymarketShadowMarketView] = []
    for row in raw_rows:
        semantics = str(row["contract_semantics"])
        comparable = semantics == "90m_3way"
        outcome_raw = row.get("outcome")
        outcome = str(outcome_raw) if outcome_raw in {"h", "d", "a"} else None
        fair_prob = (
            float(fair_probs_90m[outcome])
            if comparable
            and outcome is not None
            and fair_probs_90m is not None
            and outcome in fair_probs_90m
            else None
        )
        fee_bps = max(0.0, float(row.get("fee_bps") or 0.0))
        fee_rate = fee_bps / 10_000.0
        asks = row["asks"]
        bids = row["bids"]
        ladder: list[PolymarketVwapQuoteView] = []
        edge_500: float | None = None
        for notional in pm.DEFAULT_NOTIONAL_LADDER:
            fill = pm.simulate_vwap_fill(asks, notional)
            # 单源扣费净边际：非 90m_3way 或 outcome 未绑定时恒为 None
            quote_edge = (
                round(fair_prob - (fill.vwap_price + fee_rate), 6)
                if comparable and fair_prob is not None and fill.vwap_price is not None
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
        views.append(
            PolymarketShadowMarketView(
                market_id=str(row["market_id"]),
                fixture_id=row["fixture_id"],
                outcome=outcome if comparable else None,
                title=str(row["title"]),
                contract_semantics=semantics,
                comparable_to_90m_had=comparable,
                rules_hash=str(row["rules_hash"]),
                postponement_clause=row["postponement_clause"],
                fee_bps=fee_bps,
                observed_at=str(row["observed_at"]),
                bids=[
                    PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc)
                    for lv in bids
                ],
                asks=[
                    PolymarketLevelView(price=lv.price, size_usdc=lv.size_usdc)
                    for lv in asks
                ],
                vwap_ladder=ladder,
                fair_prob_90m=round(fair_prob, 4) if fair_prob is not None else None,
                lag_seconds=None,
                net_edge=edge_500,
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
