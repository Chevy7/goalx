"""玩法轴 API：进球类（ttg/crs）报价 + 矩阵推导概率/EV（票 wb-04）。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from datetime import date as date_
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from goalx_backend.api.deps import get_db
from goalx_backend.api.fixtures import MAX_WINDOW_DAYS
from goalx_backend.betting import decision
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.fixtures import business_date_or_today
from goalx_backend.data.selection import Selection
from goalx_backend.data.today import business_dates_from
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.forecast import (
    forecast_matrix_from_payload,
    latest_forecasts_bulk,
)
from goalx_backend.modelling.goals import (
    goals_selection_rows,
)
from goalx_backend.models import IsoTimestamp

router = APIRouter(prefix="/api/v1/markets", tags=["markets"])

DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


class GoalsSelectionView(BaseModel):
    """
    进球类玩法一个选项：竞彩价、矩阵推导概率、点估计 EV 与保守下界 EV_lower。

    EV 口径 = 模型概率 × 竞彩价 − 1；EV_lower 扣除不确定度惩罚以屏蔽高赔尾部噪声。
    无 Forecast 的场次 probability/p_lower/ev/ev_lower 诚实为 null。
    """

    code: str
    odds: float | None = None
    probability: float | None = None
    p_lower: float | None = None
    ev: float | None = None
    ev_lower: float | None = None


class GoalsMarketBlock(BaseModel):
    """一场比赛一个进球玩法（ttg/crs）的选项网格与销售/单固资格。"""

    selections: list[GoalsSelectionView] = Field(default_factory=list)
    single_eligible: bool | None = None
    sale_state: str | None = None
    updated_at: str | None = None


class GoalsFixtureView(BaseModel):
    """进球玩法页一行（票 wb-04）：场次信息 + ttg/crs 两块 + 模型出处。"""

    fixture_id: int
    match_code: str
    business_date: str
    competition: str
    tier: str
    home_team: str
    away_team: str
    kickoff_utc: str
    valuations: list[Selection] = Field(default_factory=list)
    ttg: GoalsMarketBlock = Field(default_factory=GoalsMarketBlock)
    crs: GoalsMarketBlock = Field(default_factory=GoalsMarketBlock)
    model_version: str | None = None
    issued_at: str | None = None


def _market_block(
    market_code: str,
    latest: dict[str, tuple[float, str]],
    sale: sqlite3.Row | None,
    matrix_payload: dict[str, Any] | None,
    *,
    valuations: list[Selection],
) -> GoalsMarketBlock:
    """组装一个进球玩法块：批量预取的竞彩价 + 矩阵概率 + 销售/单固资格。"""
    odds = {sel: value[0] for sel, value in latest.items()}
    selections = [
        GoalsSelectionView(**row)
        for row in goals_selection_rows(
            forecast_matrix_from_payload(matrix_payload) if matrix_payload else None,
            market_code,
            odds,
            valuations=valuations,
        )
    ]
    block = GoalsMarketBlock(
        selections=selections,
        updated_at=max((at for _, at in latest.values()), default=None),
    )
    if sale is not None:
        block.sale_state = str(sale["sale_state"])
        block.single_eligible = (
            None if sale["single_eligible"] is None else bool(sale["single_eligible"])
        )
    return block


@router.get(
    "/goals",
    summary="进球玩法页读模型(ttg/crs 报价+矩阵推导概率/EV)",
    response_model=list[GoalsFixtureView],
    responses={422: {"description": "as_of 缺少时区信息或格式非法"}},
)
def get_goals_market(
    request: Request,
    db: DbDep,
    date: Annotated[
        date_ | None, Query(description="起始业务日(北京日期, 默认今天)")
    ] = None,
    days: Annotated[
        int, Query(ge=1, le=MAX_WINDOW_DAYS, description="窗口天数(默认1=单日)")
    ] = 1,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="PIT 截止时点(带时区 ISO);默认当前时刻")
    ] = None,
) -> list[GoalsFixtureView]:
    """
    进球类玩法（总进球 ttg / 比分 crs）的场次行（票 wb-04/05）。

    每行带 ttg/crs 两块：官方选项网格 ×（竞彩在售价、比分矩阵推导概率、
    模型 EV=概率×竞彩价−1）+ 单固资格与销售状态。``days>1`` 返回业务日
    窗口（与场次列表同口径）。EV 口径为"模型×竞彩价"（进球类无欧共识），
    与 had 玩法页的共识 EV 不同源，页面须标注。
    """
    if as_of is not None:
        try:
            parsed = datetime.fromisoformat(as_of.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise HTTPException(
                status_code=422, detail="as_of 必须包含时区信息（如 Z 或 +08:00）"
            )
        moment = parsed.astimezone(UTC).isoformat(timespec="seconds")
    else:
        moment = datetime.now(UTC).isoformat(timespec="seconds")
    fixtures = fx_store.fixtures_for_business_dates(
        db,
        business_dates_from(business_date_or_today(date), days),
    )
    # 玩法共享报价、预测、销售窗和官方回执，按同一时点关联。
    fixture_ids = [int(fixture["id"]) for fixture in fixtures]
    odds_bulk = fx_store.latest_odds_by_selection_bulk(
        db,
        fixture_ids,
        ["ttg", "crs"],
        "sporttery",
        as_of=moment if as_of is not None else None,
    )
    forecasts = latest_forecasts_bulk(
        db, fixture_ids, as_of=moment if as_of is not None else None
    )
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    loaded_cal = (
        calibrated.load_calibration_artifact(
            settings.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        if settings.calibration_artifact_path is not None
        else None
    )
    sales = fx_store.sale_statuses_asof(db, fixture_ids, moment)
    book = (
        decision.read_book(
            db,
            datetime.fromisoformat(moment),
            fixture_ids,
            loaded_calibration=loaded_cal,
        )
        if loaded_cal is not None
        else decision.read_book(db, datetime.fromisoformat(moment), fixture_ids)
    )
    values = decision.by_fixture(book)
    rows: list[GoalsFixtureView] = []
    for fixture in fixtures:
        fixture_id = int(fixture["id"])
        forecast = forecasts.get(fixture_id)
        payload = json.loads(forecast["payload"]) if forecast is not None else None
        comp_name = str(fixture["competition_name"])
        comp_tier = str(fixture["competition_tier"])
        view = GoalsFixtureView(
            valuations=values.get(fixture_id, []),
            fixture_id=fixture_id,
            match_code=str(fixture["match_code"]),
            business_date=str(fixture["business_date"]),
            competition=comp_name,
            tier=comp_tier,
            home_team=str(fixture["home_team"]),
            away_team=str(fixture["away_team"]),
            kickoff_utc=str(fixture["kickoff_utc"]),
            model_version=str(forecast["model_version"]) if forecast else None,
            issued_at=str(forecast["issued_at"]) if forecast else None,
        )
        view.ttg = _market_block(
            "ttg",
            odds_bulk.get((fixture_id, "ttg"), {}),
            sales.get((fixture_id, "ttg"), sales.get((fixture_id, None))),
            payload,
            valuations=view.valuations,
        )
        view.crs = _market_block(
            "crs",
            odds_bulk.get((fixture_id, "crs"), {}),
            sales.get((fixture_id, "crs"), sales.get((fixture_id, None))),
            payload,
            valuations=view.valuations,
        )
        rows.append(view)
    return rows
