"""
彩池操作命令与精算造票 API（从 ``api/pool.py`` 平铺拆出，票 06 / R-12c）。

承载传统足彩搏冷变体、目标反推、单复式精算估值、排平 30 / 任九 2,002 缩水票包优化、
官方期次同步触发与彩池销量/滚存/派彩状态录入端点。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from httpx import HTTPError
from pydantic import BaseModel, Field

from goalx_backend import tasks
from goalx_backend.api.deps import ReadOnlyDbDep, WritablePeersDbDep, get_db
from goalx_backend.betting import pool_strategy
from goalx_backend.betting import settle as settle_mod
from goalx_backend.betting.pool_strategy import (
    COLD_CALIBER_TEXT,
    TARGET_CALIBER_TEXT,
    ActuarialWheelPlanView,
    ColdTicketView,
    MatchTacticalAnnotation,
    Pick9SubsetSkeletonView,
    PoolActuarialParams,
    PoolActuarialValuation,
    annotate_pool_matches,
    cold_variants,
    default_base_picks,
    default_pick9_base_picks,
    evaluate_pool_slip_actuarial,
    optimize_pool_actuarial_wheel,
    rank_pick9_subsets_2002,
    target_plan,
)
from goalx_backend.data import pool as pool_store
from goalx_backend.data.ingest import zucai_official
from goalx_backend.db import utc_now_iso
from goalx_backend.models import IsoTimestamp

router = APIRouter()
DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def parse_prize_tiers_dict(raw: object) -> dict[str, Any] | None:
    """Parse stored JSON or dict ``prize_tiers`` column safely."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


class PoolSyncRunView(BaseModel):
    """一次彩池同步的元信息。"""

    source: str
    observed_at: str
    period_nos: list[str]
    pages: int
    matches: int
    share_rows: int
    missing_shares: int


class PoolSyncStatusView(BaseModel):
    """彩池同步状态（触发后/查询）。"""

    last_run: PoolSyncRunView | None = None
    period_count: int


class PoolStateImportPayload(BaseModel):
    """
    官方销量/滚存与开奖派彩奖金录入入口（票 43 + WC-10 派彩闭环）。

    支持结构化录入 ttt14/pick9/goals4/htft6 一/二等奖单注官方派彩金额及无效场次标记，
    幂等合并并记录来源与录入时刻；触发该期纸面池票自动核对结算。
    """

    period_no: str = Field(min_length=1)
    market_code: Literal["ttt14", "pick9", "goals4", "htft6"] = "ttt14"
    sales_amount: float | None = Field(default=None, ge=0)
    rollover_in: float | None = Field(default=None, ge=0)
    first_prize: float | None = Field(default=None, ge=0)
    second_prize: float | None = Field(default=None, ge=0)
    void_match_seqs: list[int] | None = None
    source: str = Field(default="agent", min_length=1, max_length=64)
    prize_tiers: dict[str, Any] | None = None
    published_at: IsoTimestamp | None = None


class PoolStateImportView(BaseModel):
    """代采/人工派彩导入结果。"""

    period_no: str
    market_code: str = "ttt14"
    imported: bool
    settled_slips: int = 0


class _PoolActuarialInputMixin(BaseModel):
    """可选售前精算入参（显式值优先于 PIT 可见 pool_states 行）。"""

    estimated_sales_amount: float | None = Field(default=None, gt=0)
    rollover_in: float | None = Field(default=None, ge=0)
    bonus_1: float | None = Field(default=None, ge=0)
    bonus_2: float | None = Field(default=None, ge=0)
    bonus_1_cap: float | None = Field(default=None, gt=0)
    bonus_2_cap: float | None = Field(default=None, gt=0)
    overdispersion_alpha: float = Field(default=0.0, ge=0)
    multiple: int = Field(default=1, ge=1)
    existing_group_gross: float = Field(default=0.0, ge=0)


def _resolve_actuarial_params(
    db: sqlite3.Connection,
    pool_period_id: int,
    payload: _PoolActuarialInputMixin,
    *,
    now: str,
) -> PoolActuarialParams | None:
    deadline = pool_store.pool_period_deadline(db, pool_period_id)
    cutoff = pool_store.effective_presale_cutoff(now, deadline)
    pit_state = pool_store.pool_state_for_period(db, pool_period_id, cutoff_utc=cutoff)
    sales = payload.estimated_sales_amount
    rollover = payload.rollover_in
    bonus_1 = payload.bonus_1
    bonus_2 = payload.bonus_2
    bonus_1_cap = payload.bonus_1_cap
    bonus_2_cap = payload.bonus_2_cap
    if pit_state is not None:
        if sales is None and pit_state["sales_amount"] is not None:
            sales = float(pit_state["sales_amount"])
        if rollover is None and pit_state["rollover_in"] is not None:
            rollover = float(pit_state["rollover_in"])
        split = pool_store.extract_bonus_split(pit_state["prize_tiers"])
        if bonus_1 is None:
            bonus_1 = float(split["bonus_1"] or 0.0)
        if bonus_2 is None:
            bonus_2 = float(split["bonus_2"] or 0.0)
        if bonus_1_cap is None:
            bonus_1_cap = split["bonus_1_cap"]
        if bonus_2_cap is None:
            bonus_2_cap = split["bonus_2_cap"]
    if (sales is None or sales <= 0.0) and pit_state is not None:
        m_code = pool_store.market_code_for_period(db, pool_period_id) or "ttt14"
        sales = pool_store.estimate_presale_sales_volume(
            m_code,
            sales_deadline_utc=deadline,
            rollover_in=float(rollover or 0.0),
        ).median_yuan
    if sales is None or sales <= 0.0:
        return None
    return PoolActuarialParams(
        sales_amount=sales,
        rollover_in=float(rollover or 0.0),
        bonus_1=float(bonus_1 or 0.0),
        bonus_2=float(bonus_2 or 0.0),
        bonus_1_cap=bonus_1_cap,
        bonus_2_cap=bonus_2_cap,
        overdispersion_alpha=payload.overdispersion_alpha,
    )


class ColdVariantsPayload(_PoolActuarialInputMixin):
    """生成器入参：基础票缺省 = 各场最高概率向。"""

    period_no: str = Field(min_length=1)
    market_code: str = "ttt14"
    base_picks: dict[str, str] | None = None
    coldness: int = Field(default=2, ge=1, le=3)


class ColdVariantsView(BaseModel):
    """基础票 + 冷度 1..N 的贪心变体；口径说明前端原样展示。"""

    period_no: str
    base: ColdTicketView
    variants: list[ColdTicketView]
    caliber: str


@router.post(
    "/api/v1/pool/cold-variants",
    summary="搏冷变体生成(贪心,票 pool-v2/02)",
    response_model=ColdVariantsView,
    responses={
        404: {"description": "期次不存在"},
        422: {"description": "基础票场次/选项非法"},
    },
)
def generate_cold_variants(payload: ColdVariantsPayload, db: DbDep) -> ColdVariantsView:
    """基础票 + 冷度 1..N 贪心冷门变体（估值口径与期次详情一致）。"""
    if payload.market_code not in {"ttt14", "pick9"}:
        raise HTTPException(422, detail="生成器未接该玩法（一场一选语义）")
    pool_period_id = pool_store.pool_period_id(
        db, payload.market_code, payload.period_no
    ) or (
        pool_store.pool_period_id(db, zucai_official.MARKET_SFC, payload.period_no)
        if payload.market_code == "pick9"
        else None
    )
    if pool_period_id is None:
        raise HTTPException(
            status_code=404, detail=f"period {payload.period_no} not found"
        )
    now = utc_now_iso()
    views = pool_strategy.market_views(db, pool_period_id, now)
    pool_params = _resolve_actuarial_params(db, pool_period_id, payload, now=now)
    by_seq = {v.match_seq: v for v in views}
    if payload.base_picks is not None:
        for seq_str, code in payload.base_picks.items():
            if not seq_str.isdigit() or int(seq_str) not in by_seq:
                raise HTTPException(422, detail=f"unknown match_seq {seq_str}")
            if code not in {"h", "d", "a"}:
                raise HTTPException(422, detail=f"unknown selection {code}")
        base_picks = {int(seq): code for seq, code in payload.base_picks.items()}
    else:
        base_picks = (
            default_pick9_base_picks(views)
            if payload.market_code == "pick9"
            else default_base_picks(views)
        )
        if not base_picks:
            raise HTTPException(422, detail="期次无可用概率")
    game_code: Literal["ttt14", "pick9"] = (
        "pick9" if payload.market_code == "pick9" else "ttt14"
    )
    base, variants = cold_variants(
        views,
        base_picks,
        payload.coldness,
        game=game_code,
        pool_params=pool_params,
        multiple=payload.multiple,
        existing_group_gross=payload.existing_group_gross,
    )
    return ColdVariantsView(
        period_no=payload.period_no,
        base=base,
        variants=variants,
        caliber=COLD_CALIBER_TEXT,
    )


class TargetPlanPayload(_PoolActuarialInputMixin):
    """反推入参：风险档 steady=14场全稳/balanced=任9+至多1冷/bold=任9+至多3冷。"""

    period_no: str = Field(min_length=1)
    market_code: str = "ttt14"
    target_amount: float = Field(gt=0)
    risk: Literal["steady", "balanced", "bold"] = "balanced"


class TargetPlanView(BaseModel):
    """反推结果：推荐票面 + 建议注数 + 是否达到目标（不承诺达成）。"""

    period_no: str
    risk: str
    ticket: ColdTicketView
    est_payout_per_unit: float | None = None
    suggested_units: int = 0
    target_reached: bool
    note: str
    caliber: str


@router.post(
    "/api/v1/pool/target-plan",
    summary="目标金额反推票面(任9 贪心+冷替换,票 pool-v2/03)",
    response_model=TargetPlanView,
    responses={
        404: {"description": "期次不存在"},
        422: {"description": "期次无可选概率"},
    },
)
def build_target_plan(payload: TargetPlanPayload, db: DbDep) -> TargetPlanView:
    """目标奖金 → 推荐票面 + 建议注数（估计口径，诚实标注不承诺）。"""
    if payload.market_code not in {"ttt14", "pick9"}:
        raise HTTPException(422, detail="生成器未接该玩法（一场一选语义）")
    if payload.market_code == "pick9" and payload.risk == "steady":
        raise HTTPException(422, detail="任9 不支持稳档（14 全选与任9 奖金口径错配）")
    pool_period_id = pool_store.pool_period_id(
        db, payload.market_code, payload.period_no
    ) or (
        pool_store.pool_period_id(db, zucai_official.MARKET_SFC, payload.period_no)
        if payload.market_code == "pick9"
        else None
    )
    if pool_period_id is None:
        raise HTTPException(
            status_code=404, detail=f"period {payload.period_no} not found"
        )
    now = utc_now_iso()
    views = pool_strategy.market_views(db, pool_period_id, now)
    pool_params = _resolve_actuarial_params(db, pool_period_id, payload, now=now)
    try:
        ticket, per_unit, units, reached, note = target_plan(
            views,
            target_amount=payload.target_amount,
            risk=payload.risk,
            pool_params=pool_params,
            existing_group_gross=payload.existing_group_gross,
        )
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    return TargetPlanView(
        period_no=payload.period_no,
        risk=payload.risk,
        ticket=ticket,
        est_payout_per_unit=round(per_unit, 2) if per_unit is not None else None,
        suggested_units=units,
        target_reached=reached,
        note=note,
        caliber=TARGET_CALIBER_TEXT,
    )


_POOL_DIGIT_TO_HAD = {"3": "h", "1": "d", "0": "a", "h": "h", "d": "d", "a": "a"}


class PoolSlipEvaluatePayload(_PoolActuarialInputMixin):
    """单式/复式传统足彩整票精算估值入参。"""

    period_no: str = Field(min_length=1)
    market_code: Literal["ttt14", "pick9"] = "ttt14"
    picks: dict[str, list[str]]
    bankers: list[int] | None = None


@router.post(
    "/api/v1/pool/evaluate-slip",
    summary="传统足彩单式/复式整票精算估值(Ex-V4-9)",
    response_model=PoolActuarialValuation,
    responses={
        404: {"description": "期次不存在"},
        422: {"description": "缺少估计销量或选号非法"},
    },
)
def evaluate_pool_slip(
    payload: PoolSlipEvaluatePayload, db: ReadOnlyDbDep
) -> PoolActuarialValuation:
    """对单式/复式 ``ttt14`` 或 ``pick9`` 票面执行售前 PIT 精算估值。"""
    pool_period_id = pool_store.pool_period_id(
        db, payload.market_code, payload.period_no
    ) or (
        pool_store.pool_period_id(db, zucai_official.MARKET_SFC, payload.period_no)
        if payload.market_code == "pick9"
        else None
    )
    if pool_period_id is None:
        raise HTTPException(
            status_code=404, detail=f"period {payload.period_no} not found"
        )
    now = utc_now_iso()
    pool_params = _resolve_actuarial_params(db, pool_period_id, payload, now=now)
    if pool_params is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "缺少售前可见或显式传入的 estimated_sales_amount"
                "（开奖后销量已严格屏蔽）"
            ),
        )
    norm_picks: dict[int, list[str]] = {}
    for seq_str, raw_codes in payload.picks.items():
        if not seq_str.isdigit():
            raise HTTPException(status_code=422, detail=f"invalid match_seq: {seq_str}")
        mapped: list[str] = []
        for code in raw_codes:
            had = _POOL_DIGIT_TO_HAD.get(code)
            if had is None:
                raise HTTPException(
                    status_code=422, detail=f"invalid selection code: {code}"
                )
            mapped.append(had)
        norm_picks[int(seq_str)] = mapped
    views = pool_strategy.market_views(db, pool_period_id, now)
    try:
        return evaluate_pool_slip_actuarial(
            norm_picks,
            views,
            game=payload.market_code,
            params=pool_params,
            multiple=payload.multiple,
            bankers=payload.bankers,
            existing_group_gross=payload.existing_group_gross,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class PoolOptimizeWheelPayload(_PoolActuarialInputMixin):
    """税后负二项对数效用缩水票包优化入参（Ticket 07 / Ex-E7）。"""

    period_no: str = Field(min_length=1)
    market_code: Literal["ttt14", "pick9"] = "pick9"
    budget_yuan: float = Field(ge=2.0)
    min_hamming_distance: int = Field(default=2, ge=1, le=9)
    hotpot_min_pre_tax_multiple: float = Field(default=15.0, ge=0.0)
    bankroll_reference: float = Field(default=10_000.0, gt=0.0)
    include_offensive_upset: bool = False
    seed: int = 20261231


class PoolOptimizeWheelView(BaseModel):
    """彩池排平 30 战术标注、任九 2,002 反拥挤骨架与缩水旋转票包响应。"""

    period_no: str
    market_code: Literal["ttt14", "pick9"]
    annotations: list[MatchTacticalAnnotation]
    pick9_skeleton: Pick9SubsetSkeletonView | None = None
    wheel: ActuarialWheelPlanView


@router.post(
    "/api/v1/pool/optimize-wheel",
    summary="传统足彩排平 30 标注、任九 2,002 反拥挤选场与税后缩水票包优化(Ex-E7)",
    response_model=PoolOptimizeWheelView,
    responses={
        404: {"description": "期次不存在"},
        422: {"description": "缺少估计销量、预算非偶数元或期次数据不足"},
    },
)
def optimize_pool_wheel(
    payload: PoolOptimizeWheelPayload, db: ReadOnlyDbDep
) -> PoolOptimizeWheelView:
    """
    返回单场量化排平与选场骨架及税后缩水票包。

    包括 ``30`` 排平 / 虚热鬼场标注、``pick9`` ``2,002`` 反拥挤选场骨架
    及在同 ``(game, period_no)`` ``计税组`` 合并计税下最大化对数效用的缩水票包。
    """
    pool_period_id = pool_store.pool_period_id(
        db, payload.market_code, payload.period_no
    ) or (
        pool_store.pool_period_id(db, zucai_official.MARKET_SFC, payload.period_no)
        if payload.market_code == "pick9"
        else None
    )
    if pool_period_id is None:
        raise HTTPException(
            status_code=404, detail=f"period {payload.period_no} not found"
        )
    now = utc_now_iso()
    pool_params = _resolve_actuarial_params(db, pool_period_id, payload, now=now)
    if pool_params is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "缺少售前可见或显式传入的 estimated_sales_amount"
                "（开奖后销量已严格屏蔽）"
            ),
        )
    views = pool_strategy.market_views(db, pool_period_id, now)
    annotations = annotate_pool_matches(views)
    pick9_skeleton: Pick9SubsetSkeletonView | None = None
    candidate_seqs: list[int] | None = None
    if payload.market_code == "pick9" and len(views) == 14:  # noqa: PLR2004
        try:
            pick9_skeleton = rank_pick9_subsets_2002(views)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if (
            payload.include_offensive_upset
            and pick9_skeleton.offensive_skeleton is not None
        ):
            candidate_seqs = pick9_skeleton.offensive_skeleton.match_seqs
        else:
            candidate_seqs = pick9_skeleton.steady_match_seqs
    try:
        wheel = optimize_pool_actuarial_wheel(
            views,
            game=payload.market_code,
            params=pool_params,
            budget_yuan=payload.budget_yuan,
            candidate_seqs=candidate_seqs,
            min_hamming_distance=payload.min_hamming_distance,
            hotpot_min_pre_tax_multiple=payload.hotpot_min_pre_tax_multiple,
            bankroll_reference=payload.bankroll_reference,
            existing_group_gross=payload.existing_group_gross,
            seed=payload.seed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PoolOptimizeWheelView(
        period_no=payload.period_no,
        market_code=payload.market_code,
        annotations=annotations,
        pick9_skeleton=pick9_skeleton,
        wheel=wheel,
    )


@router.post(
    "/api/v1/pool-sync/run",
    summary="触发一次彩池同步(体彩官方在售对阵+上期彩果)",
    response_model=PoolSyncStatusView,
    responses={502: {"description": "同步源不可达或返回异常"}},
)
def run_pool_sync(db: DbDep) -> PoolSyncStatusView:
    """
    触发与定拍同款的彩池同步（票 68 官方源；幂等）。

    同步外网请求 + 库写入是秒级同步 I/O——普通 def 走线程池，不占
    事件循环（boundary-hardening 票 07①）。
    """
    try:
        tasks.pool_snapshot()
    except (HTTPError, ValueError, RuntimeError) as exc:
        raise HTTPException(
            status_code=502, detail=f"pool sync source error: {exc}"
        ) from exc
    return _sync_status(db)


@router.get(
    "/api/v1/pool-sync/status",
    summary="彩池同步状态",
    response_model=PoolSyncStatusView,
)
def get_pool_sync_status(db: ReadOnlyDbDep) -> PoolSyncStatusView:
    """上次同步元信息与已采集期次数；从未同步时 last_run 为空。"""
    return _sync_status(db)


def _sync_status(db: sqlite3.Connection) -> PoolSyncStatusView:
    row = pool_store.latest_pool_sync_run(db)
    last = (
        PoolSyncRunView(
            source=str(row["source"]),
            observed_at=str(row["observed_at"]),
            period_nos=json.loads(str(row["period_nos"])),
            pages=int(row["pages"]),
            matches=int(row["matches"]),
            share_rows=int(row["share_rows"]),
            missing_shares=int(row["missing_shares"]),
        )
        if row is not None
        else None
    )
    return PoolSyncStatusView(
        last_run=last, period_count=pool_store.pool_period_count(db)
    )


_POOL_FACE_BY_MARKET = {
    "ttt14": "sfc",
    "pick9": "rj",
    "goals4": "jqc",
    "htft6": "bqc",
}


def _merge_structured_prize_tiers(
    payload: PoolStateImportPayload,
    existing_tiers: dict[str, Any] | None,
    recorded_at: str,
    max_match_seq: int,
) -> dict[str, Any] | None:
    """在写事务外校验并合并结构化奖级派彩与无效场次标记。"""
    if (
        payload.market_code == "ttt14"
        and payload.first_prize is not None
        and payload.second_prize is None
    ):
        raise HTTPException(
            status_code=422, detail="14场胜负彩需同时提供一等奖与二等奖单注派彩金额"
        )
    if payload.void_match_seqs is not None:
        bad = [s for s in payload.void_match_seqs if s < 1 or s > max_match_seq]
        if bad:
            raise HTTPException(
                status_code=422,
                detail=f"无效场次序号超出期次范围 1..{max_match_seq}: {bad}",
            )
    merged: dict[str, Any] = dict(existing_tiers) if existing_tiers else {}
    if payload.prize_tiers is not None:
        merged.update(payload.prize_tiers)
    face_key = _POOL_FACE_BY_MARKET[payload.market_code]
    has_structured = (
        payload.first_prize is not None
        or payload.second_prize is not None
        or payload.void_match_seqs is not None
    )
    if has_structured:
        prev_face = merged.get(face_key)
        face_dict: dict[str, Any] = (
            dict(prev_face) if isinstance(prev_face, dict) else {}
        )
        if payload.first_prize is not None:
            tiers_list: list[dict[str, Any]] = [
                {"level": "一等奖", "stake_amount": payload.first_prize}
            ]
            if payload.market_code == "ttt14" and payload.second_prize is not None:
                tiers_list.append(
                    {"level": "二等奖", "stake_amount": payload.second_prize}
                )
            face_dict["tiers"] = tiers_list
        if payload.void_match_seqs is not None:
            face_dict["void_match_seqs"] = sorted(set(payload.void_match_seqs))
        face_dict["source"] = payload.source
        face_dict["recorded_at"] = recorded_at
        merged[face_key] = face_dict
        merged["source"] = payload.source
    elif payload.source != "agent" or merged:
        merged["source"] = payload.source
    return merged or None


@router.post(
    "/api/v1/pool/states",
    operation_id="import_pool_state_alias_api_v1_pool_states_post",
    summary="官方彩池销量/滚存与奖级派彩奖金录入(200兼容别名)",
    status_code=200,
    response_model=PoolStateImportView,
    responses={
        404: {"description": "期次不存在(先运行同步建期次)"},
        422: {"description": "奖级金额或无效场次序号不合法"},
    },
)
def import_pool_state_alias(
    payload: PoolStateImportPayload, db: WritablePeersDbDep
) -> PoolStateImportView:
    """彩池资金状态与奖级派彩录入兼容别名（HTTP 200，与 /api/v1/pool-states 同源）。"""
    return import_pool_state(payload, db)


@router.post(
    "/api/v1/pool-states",
    summary="官方彩池销量/滚存与奖级派彩奖金录入(触发纸面池票自动结算)",
    status_code=201,
    response_model=PoolStateImportView,
    responses={
        404: {"description": "期次不存在(先运行同步建期次)"},
        422: {"description": "奖级金额或无效场次序号不合法"},
    },
)
def import_pool_state(
    payload: PoolStateImportPayload, db: WritablePeersDbDep
) -> PoolStateImportView:
    """
    彩池资金状态与官方奖级派彩录入入口（票 43 + WC-10 派彩闭环）。

    支持按期次与玩法录入当期一/二等奖单注官方派彩金额及无效场次标记，
    幂等保存并自动结算该期赛果齐备的纸面池票。
    """
    period_market = (
        zucai_official.MARKET_SFC
        if payload.market_code in ("ttt14", "pick9")
        else payload.market_code
    )
    pool_period_id = pool_store.pool_period_id(
        db, period_market, payload.period_no
    ) or pool_store.pool_period_id(db, payload.market_code, payload.period_no)
    if pool_period_id is None:
        raise HTTPException(
            status_code=404,
            detail=f"period {payload.period_no} not found; run pool-sync first",
        )
    max_seq = (
        4
        if payload.market_code == "goals4"
        else 6
        if payload.market_code == "htft6"
        else 14
    )
    existing_state = pool_store.pool_state_for_period(db, pool_period_id)
    existing_tiers = (
        parse_prize_tiers_dict(existing_state["prize_tiers"])
        if existing_state is not None
        else None
    )
    recorded_at = str(payload.published_at) if payload.published_at else utc_now_iso()
    merged_tiers = _merge_structured_prize_tiers(
        payload, existing_tiers, recorded_at, max_seq
    )
    effective_sales = (
        payload.sales_amount
        if payload.sales_amount is not None
        else (existing_state["sales_amount"] if existing_state is not None else None)
    )
    effective_rollover = (
        payload.rollover_in
        if payload.rollover_in is not None
        else (existing_state["rollover_in"] if existing_state is not None else None)
    )
    effective_published = (
        str(payload.published_at)
        if payload.published_at is not None
        else (existing_state["published_at"] if existing_state is not None else None)
    )
    pool_store.upsert_pool_state(
        db,
        pool_period_id,
        sales_amount=effective_sales,
        rollover_in=effective_rollover,
        prize_tiers=merged_tiers,
        published_at=effective_published,
        source=payload.source,
    )
    db.commit()
    settled_slips = settle_mod.settle_pool_slips_for_period(db, pool_period_id)
    return PoolStateImportView(
        period_no=payload.period_no,
        market_code=payload.market_code,
        imported=True,
        settled_slips=settled_slips,
    )
