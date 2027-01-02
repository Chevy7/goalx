"""
彩池期次与对阵读模型 API（票 43 / 票 06 平铺瘦身）。

期次列表与对阵详情读模型在此模块；造票估值、官方同步触发与彩池状态导入命令
平铺在 ``api/pool_commands.py`` 并挂载到同一 ``router``。
"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from goalx_backend.api.deps import ReadOnlyDbDep, get_db
from goalx_backend.api.pool_commands import (
    ColdVariantsPayload,
    ColdVariantsView,
    PoolOptimizeWheelPayload,
    PoolOptimizeWheelView,
    PoolSlipEvaluatePayload,
    PoolStateImportPayload,
    PoolStateImportView,
    PoolSyncRunView,
    PoolSyncStatusView,
    TargetPlanPayload,
    TargetPlanView,
    build_target_plan,
    evaluate_pool_slip,
    generate_cold_variants,
    get_pool_sync_status,
    import_pool_state,
    optimize_pool_wheel,
    parse_prize_tiers_dict,
    run_pool_sync,
)
from goalx_backend.api.pool_commands import (
    router as commands_router,
)
from goalx_backend.betting.pool_strategy import market_views
from goalx_backend.data import pool as pool_store
from goalx_backend.data.pool import PoolMatchView, evaluate_pool_regime
from goalx_backend.db import utc_now_iso

router = APIRouter(tags=["pool"])
DbDep = Annotated[sqlite3.Connection, Depends(get_db)]

__all__ = [
    "CALIBER_TEXT",
    "CALIBER_TEXT_GOALS4",
    "CALIBER_TEXT_HTFT6",
    "ColdVariantsPayload",
    "ColdVariantsView",
    "PoolOptimizeWheelPayload",
    "PoolOptimizeWheelView",
    "PoolPeriodDetailView",
    "PoolPeriodView",
    "PoolSlipEvaluatePayload",
    "PoolStateImportPayload",
    "PoolStateImportView",
    "PoolStateView",
    "PoolSyncRunView",
    "PoolSyncStatusView",
    "SalesVolumePriorView",
    "TargetPlanPayload",
    "TargetPlanView",
    "build_target_plan",
    "evaluate_pool_slip",
    "generate_cold_variants",
    "get_pool_period",
    "get_pool_sync_status",
    "import_pool_state",
    "list_pool_periods",
    "market_views",
    "optimize_pool_wheel",
    "router",
    "run_pool_sync",
]


class PoolStateView(BaseModel):
    """一期资金状态（官方销量/派彩可由人工或 AI 代采录入，无则整体 None）。"""

    sales_amount: float | None = None
    rollover_in: float | None = None
    prize_tiers: dict[str, Any] | None = None
    published_at: str | None = None  # 响应模型：存量脏行不设卡（审计 B18 只改导入面）
    source: str | None = None


class SalesVolumePriorView(BaseModel):
    """售前销量区间先验（Pre-G3 历史均值 + 高滚存温和加成）。"""

    low_yuan: float
    median_yuan: float
    high_yuan: float
    rollover_boost_factor: float
    source: str


class PoolPeriodView(BaseModel):
    """期次列表一行。"""

    period_no: str
    sales_deadline: str | None = None
    match_count: int
    first_kickoff: str | None = None
    last_kickoff: str | None = None
    shares_captured_at: str | None = None
    state: PoolStateView | None = None
    status: str  # on_sale | finished | unknown（按最后开赛时间）
    pool_regime: Literal["dormant", "active"] = "dormant"
    effective_return_ratio: float | None = None
    bonus_yuan: float | None = None
    sales_volume_prior: SalesVolumePriorView | None = None


class PoolPeriodDetailView(BaseModel):
    """期次详情：对阵选择档（ttt14 / goals4 / htft6）+ 资金状态 + 口径说明。"""

    period_no: str
    pool_period_id: int  # 稳定期次身份（票 04：池票落库携带,替代前端硬编码 null）
    sales_deadline: str | None = None
    matches: list[PoolMatchView]
    state: PoolStateView | None = None
    shares_captured_at: str | None = None
    caliber: str  # 口径说明（前端原样展示）
    pool_regime: Literal["dormant", "active"] = "dormant"
    effective_return_ratio: float | None = None
    bonus_yuan: float | None = None
    share_snapshot_count: int = 0
    share_drift: dict[str, dict[str, float]] = Field(default_factory=dict)
    state_is_pre_sale_safe: bool = False
    sales_volume_prior: SalesVolumePriorView | None = None


CALIBER_TEXT = (
    "有可识别市场估值时共享比分矩阵概率。旧模型与欧指仅作诊断，未认证派彩不得自动出单。"
    "份额 = 实测人气（源B 停采前存量）或 JC 官方赔率去水隐含代理（"
    "share_source=diagnostic_proxy_share 显式标注并附敏感性区间，严禁冒充实测）；"
    "官方计提返奖率 64% 当期奖池 + 1% 调节基金"
    "（ttt14 一/二等 70%/30%，pick9 单设一等），"
    "售前估值严禁读取开奖后才公布的官方销量/pool_after，提供估计销量/滚存/派奖后启用"
    "泊松-负二项分奖稀释、单注 ¥5,000,000 封顶、ttt14 二等奖权益、复式自稀释及 "
    "20% 偶然所得税精算模型。"
)
CALIBER_TEXT_GOALS4 = (
    "四场进球每场主/客各选一档（0/1/2/3+球）；档位概率 = 模型边际，"
    "同场主客联合 = 比分矩阵格聚合（主客档相关，非边际连乘——路线 D "
    "红线；联合的边缘和==档位边际）；跨场独立假设沿用池票现状并披露。"
    "概率映射场次有赛前 Forecast 时可得，无映射/无预测为空，无三向欧指"
    "兜底；份额无源时估计派彩赔率与 EV 不可算。"
)
CALIBER_TEXT_HTFT6 = (
    "六场半全场每场对半场×全场九态（hh/hd/ha/dh/dd/da/ah/ad/aa，即胜胜至负负）"
    "择一；概率来自已映射竞彩场次的赛前比分矩阵 hafu() 边际（9 项概率总和恒为 1.0，"
    "无映射/无赛前预测为空，无三向欧指兜底）；单设一等奖奖池（bqc 面，官方计提"
    " 64% 当期返奖池 + 1% 调节基金 + 上期滚存），份额无源时估计派彩赔率与 EV 不可算。"
)


def _status_for(first: str | None, last: str | None, now: str) -> str:
    """期次状态：最后一场开赛过后 = finished（诚实口径：按开赛时间判）。"""
    if not last:
        return "unknown"
    return "finished" if last <= now else "on_sale"


def _state_view(row: sqlite3.Row | None) -> PoolStateView | None:
    """pool_states 行 → 视图。"""
    if row is None:
        return None
    tiers = parse_prize_tiers_dict(row["prize_tiers"])
    src = str(tiers.get("source")) if tiers and tiers.get("source") else "agent"
    return PoolStateView(
        sales_amount=row["sales_amount"],
        rollover_in=row["rollover_in"],
        prize_tiers=tiers,
        published_at=row["published_at"],
        source=src,
    )


def _state_view_from_list(
    row: sqlite3.Row, *, summary_only: bool = False
) -> PoolStateView | None:
    """期次列表 JOIN 行 → 资金状态视图（summary_only 跳过 prize_tiers 展开）。"""
    if summary_only:
        has_state = bool(row["has_state_row"])
        raw_src = row["state_source"]
        if not has_state and row["sales_amount"] is None and row["rollover_in"] is None:
            return None
        if (
            row["sales_amount"] is None
            and row["rollover_in"] is None
            and raw_src is None
            and row["bonus_yuan_raw"] is None
        ):
            return None
        src = str(raw_src) if raw_src else "agent"
        return PoolStateView(
            sales_amount=row["sales_amount"],
            rollover_in=row["rollover_in"],
            prize_tiers=None,
            published_at=row["sales_published_at"],
            source=src,
        )
    tiers = parse_prize_tiers_dict(row["prize_tiers"])
    if row["sales_amount"] is None and row["rollover_in"] is None and tiers is None:
        return None
    src = str(tiers.get("source")) if tiers and tiers.get("source") else "agent"
    return PoolStateView(
        sales_amount=row["sales_amount"],
        rollover_in=row["rollover_in"],
        prize_tiers=tiers,
        published_at=row["sales_published_at"],
        source=src,
    )


def _bonus_from_list_row(row: sqlite3.Row, *, summary_only: bool) -> float:
    if not summary_only:
        return pool_store.extract_bonus_yuan(row["prize_tiers"])
    raw = row["bonus_yuan_raw"]
    if isinstance(raw, int | float) and not isinstance(raw, bool) and raw >= 0:
        return float(raw)
    return 0.0


def _prior_view_for_presale(
    market_code: str,
    *,
    sales_deadline: str | None,
    rollover_in: float,
) -> SalesVolumePriorView:
    prior = pool_store.estimate_presale_sales_volume(
        market_code,
        sales_deadline_utc=sales_deadline,
        rollover_in=rollover_in,
    )
    return SalesVolumePriorView(
        low_yuan=prior.low_yuan,
        median_yuan=prior.median_yuan,
        high_yuan=prior.high_yuan,
        rollover_boost_factor=prior.rollover_boost_factor,
        source=prior.source,
    )


def _effective_sales_and_prior(
    market_code: str,
    state: PoolStateView | None,
    *,
    sales_deadline: str | None,
    bonus_yuan: float,
    allow_prior: bool,
) -> tuple[float | None, SalesVolumePriorView | None]:
    has_live_sales = (
        state is not None and state.sales_amount is not None and state.sales_amount > 0
    )
    if has_live_sales and state is not None:
        return state.sales_amount, None
    if not allow_prior:
        return (state.sales_amount if state is not None else None), None
    roll = float(state.rollover_in or 0.0) if state is not None else 0.0
    prior_view = _prior_view_for_presale(
        market_code,
        sales_deadline=sales_deadline,
        rollover_in=roll,
    )
    if roll > 0.0 or bonus_yuan > 0.0:
        return prior_view.median_yuan, prior_view
    return (state.sales_amount if state is not None else None), prior_view


@router.get(
    "/api/v1/pool/periods",
    summary="彩池期次列表(传统足彩)",
    response_model=list[PoolPeriodView],
)
def list_pool_periods(
    db: ReadOnlyDbDep,
    market_code: str = "ttt14",
    limit: Annotated[int | None, Query(ge=1, le=500)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: Annotated[Literal["on_sale", "finished", "unknown"] | None, Query()] = None,
    summary_only: bool = False,
    q: Annotated[str | None, Query(description="期号子串检索")] = None,
) -> list[PoolPeriodView]:
    """已采集期次（支持分页、状态过滤、轻量摘要与期号检索；缺省保持全量兼容）。"""
    now = utc_now_iso()
    periods: list[PoolPeriodView] = []
    for row in pool_store.list_pool_periods(
        db,
        market_code,
        limit=limit,
        offset=offset,
        status=status,
        summary_only=summary_only,
        q=q,
        now_iso=now,
    ):
        state = _state_view_from_list(row, summary_only=summary_only)
        bonus_yuan = _bonus_from_list_row(row, summary_only=summary_only)
        period_status = _status_for(row["first_kickoff"], row["last_kickoff"], now)
        eff_sales, prior_view = _effective_sales_and_prior(
            market_code,
            state,
            sales_deadline=row["sales_deadline"],
            bonus_yuan=bonus_yuan,
            allow_prior=period_status == "on_sale",
        )
        regime, eff_ratio = evaluate_pool_regime(
            eff_sales,
            state.rollover_in if state is not None else None,
            bonus_yuan=bonus_yuan,
        )
        periods.append(
            PoolPeriodView(
                period_no=str(row["period_no"]),
                sales_deadline=row["sales_deadline"],
                match_count=int(row["match_count"] or 0),
                first_kickoff=row["first_kickoff"],
                last_kickoff=row["last_kickoff"],
                shares_captured_at=row["shares_captured_at"],
                state=state,
                status=period_status,
                pool_regime=regime,
                effective_return_ratio=(
                    round(eff_ratio, 4) if eff_ratio is not None else None
                ),
                bonus_yuan=bonus_yuan if bonus_yuan > 0 else None,
                sales_volume_prior=prior_view,
            )
        )
    return periods


@router.get(
    "/api/v1/pool/periods/{period_no}",
    summary="彩池期次详情(对阵/分布/EV)",
    response_model=PoolPeriodDetailView,
    responses={404: {"description": "期次不存在"}},
)
def get_pool_period(
    period_no: str, db: DbDep, market_code: str = "ttt14"
) -> PoolPeriodDetailView:
    """
    期次对阵+概率：ttt14 三向（模型/欧指去水）、goals4 进球档（模型档位边际）。

    份额/EV 见 caliber（无源恒空）。
    """
    pool_period_id = pool_store.pool_period_id(db, market_code, period_no)
    if pool_period_id is None:
        raise HTTPException(status_code=404, detail=f"period {period_no} not found")
    now = utc_now_iso()
    deadline = pool_store.pool_period_deadline(db, pool_period_id)
    views = market_views(db, pool_period_id, now)
    state_row = pool_store.pool_state_for_period(db, pool_period_id)
    state = _state_view(state_row)
    bonus_yuan = (
        pool_store.extract_bonus_yuan(state_row["prize_tiers"])
        if state_row is not None
        else 0.0
    )
    drift_by_seq = pool_store.public_share_drift_by_match(
        db, pool_period_id, cutoff_utc=deadline
    )
    cutoff = pool_store.effective_presale_cutoff(now, deadline)
    state_is_pre_sale_safe = (
        pool_store.is_pool_state_visible_asof(state_row, cutoff)
        if state_row is not None
        else False
    )
    eff_sales, prior_view = _effective_sales_and_prior(
        market_code,
        state,
        sales_deadline=deadline,
        bonus_yuan=bonus_yuan,
        allow_prior=state_is_pre_sale_safe,
    )
    regime, eff_ratio = evaluate_pool_regime(
        eff_sales,
        state.rollover_in if state is not None else None,
        bonus_yuan=bonus_yuan,
    )
    return PoolPeriodDetailView(
        period_no=period_no,
        pool_period_id=pool_period_id,
        sales_deadline=deadline,
        matches=views,
        state=state,
        shares_captured_at=pool_store.shares_captured_at(db, pool_period_id),
        caliber=(
            CALIBER_TEXT_GOALS4
            if market_code == "goals4"
            else CALIBER_TEXT_HTFT6
            if market_code == "htft6"
            else CALIBER_TEXT
        ),
        pool_regime=regime,
        effective_return_ratio=(round(eff_ratio, 4) if eff_ratio is not None else None),
        bonus_yuan=bonus_yuan if bonus_yuan > 0 else None,
        share_snapshot_count=pool_store.public_share_snapshot_count(
            db, pool_period_id, cutoff_utc=deadline
        ),
        share_drift={str(seq): d for seq, d in drift_by_seq.items()},
        state_is_pre_sale_safe=state_is_pre_sale_safe,
        sales_volume_prior=prior_view,
    )


router.include_router(commands_router)
