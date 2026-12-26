"""场次轴 API：竞彩场次对照表、赔率时序与单场研究视图(票 22 / wb-01 / wb-02)。"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from datetime import date as date_
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from goalx_backend import odds_math as om
from goalx_backend.api.deps import get_db
from goalx_backend.api.polymarket import (
    PolymarketShadowMarketView,
    build_shadow_market_views,
)
from goalx_backend.data import (
    corpus_duckdb,
    mapping,
    quote_evidence,
    sale_clock,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.quote_evidence import (
    DEFAULT_FRESHNESS_SECONDS,
    DEFAULT_PAIR_GAP_SECONDS,
    bind_quote_reads,
)
from goalx_backend.data.today import (
    HadQuoteStatus,
    NoCandidateAttribution,
    SelectionTriple,
    TodayFixtureView,
    build_today_view,
)
from goalx_backend.evaluation import bucket_face, live_pricing
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling.forecast import (
    forecast_matrix_from_payload,
    latest_forecast,
    latest_forecast_asof,
)
from goalx_backend.modelling.score_matrix import HALF_SPLIT, ScoreMatrix
from goalx_backend.models import IsoTimestamp

router = APIRouter(prefix="/api/v1/fixtures", tags=["fixtures"])

DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


MAX_WINDOW_DAYS = 7  # 场次列表日期窗口上限（票 wb-01：前端 3 日，留余量）


@router.get(
    "/today",
    summary="竞彩场次对照表(按业务日窗口)",
    response_model=list[TodayFixtureView],
)
def get_today_fixtures(
    db: DbDep,
    date: Annotated[
        date_ | None, Query(description="起始业务日(北京日期, 默认今天)")
    ] = None,
    days: Annotated[
        int, Query(ge=1, le=MAX_WINDOW_DAYS, description="窗口天数(默认1=单日)")
    ] = 1,
) -> list[TodayFixtureView]:
    """
    竞彩 vs 欧洲共识对照：赔率、隐含概率、EV、books 数、调盘时点。

    ``days>1`` 时返回 ``[date, date+days-1]`` 业务日窗口内的场次，行内
    ``business_date`` 标记归属日（票 wb-01 场次列表 3 日化）。

    duckdb+sqlite 同步查询走线程池，不阻塞事件循环（票 07①）。
    """
    start = fx_store.business_date_or_today(date)
    moment = datetime.now(tz=UTC)
    moment_iso = moment.isoformat(timespec="seconds")
    sids, seasons = today.window_srct_sids_and_seasons(
        db, start, days=days, as_of_iso=moment_iso
    )
    with (
        corpus_duckdb.reader() as duck_con,
        quote_evidence.pinned_odds_change_events(duck_con, sids, seasons=seasons),
    ):
        rows = build_today_view(
            db,
            start,
            now_iso=moment_iso,
            days=days,
            duck_con=duck_con,
        )
        # 错价桶只读标注（misprice 票 02 裁决①=c 双件，同一 now 判面归属）：
        # 已开球行=复盘面（gold 收盘判据），未开球行=临场态投影（as-of now
        # 判据逐步变齐，锚未到该面不标）；gold/查询缺席均降级零动作
        bucket_face.attach_review_faces(db, duck_con, rows, now=moment)
        bucket_face.attach_live_faces(db, duck_con, rows, now=moment)
        live_pricing.enrich_today_fixtures_with_kernel(db, duck_con, rows, as_of=moment)
        return rows


@router.get(
    "/today/attribution",
    summary="首页无候选六桶归因(按玩法/业务日,票 07)",
    response_model=NoCandidateAttribution,
)
def get_no_candidate_attribution(
    db: DbDep,
    date: Annotated[
        date_ | None, Query(description="起始业务日(北京日期, 默认今天)")
    ] = None,
    days: Annotated[
        int, Query(ge=1, le=MAX_WINDOW_DAYS, description="窗口天数(默认1=单日)")
    ] = 1,
    market_code: Annotated[
        Literal["had"], Query(description="玩法(现仅 had 有判定链,其他玩法后续)")
    ] = "had",
) -> NoCandidateAttribution:
    """
    今日"为什么没有候选"六桶归因（报告措辞桶 + 裁决原因映射表）。

    桶判定与 ``quote_evidence`` 裁决原因一一对应（单一真相，不新造第二
    套健康口径）：未开售←sale_not_on_sale/sale_window_closed；数据没采到
    ←jc_no_quote/sale_status_unknown*；国际参考断供←eu_no_quote/
    eu_no_valid_books/eu_observed_at_unknown；有价但证据不合格←stale_source/
    jc 观测与三向类（未映射新原因兜底进此桶并经 reasons_seen 浮出）；
    信息齐确实无优势←判定 valid 且无正 EV；有候选来不及执行=空桶占位
    （人裁决：依赖截止时间数据，首期不做）。已停售/已开赛入 window_closed
    脚注面不入六桶；positive_candidates=valid 且有正 EV 的对照面；
    board_coverage 与晨检第 8 项同函数同数（eu_cut 按判定原因计，与晨检
    链覆盖为间接对账）。days>1 时窗口合并为一组桶（board_coverage 跨
    窗口日求和）。corpus_reader=degraded 表示 EU 读面缺席（锁占/库缺），
    此时 eu_cut 桶可能混入读面缺席而非真断供——对账先看该字段。
    """
    start = fx_store.business_date_or_today(date)
    # 单一时间戳贯穿（correctness F3）：戳与行内裁决 cutoff 同刻
    moment = datetime.now(tz=UTC).isoformat(timespec="seconds")
    with corpus_duckdb.reader() as duck_con:
        rows = build_today_view(db, start, days=days, as_of=moment, duck_con=duck_con)
        return today.no_candidate_attribution(
            db,
            rows,
            start,
            as_of=moment,
            market_code=market_code,
            days=days,
            corpus_reader="ok" if duck_con is not None else "degraded",
        )


class OddsSnapshotView(BaseModel):
    """一条赔率快照。"""

    id: int
    fixture_id: int
    market_code: str
    selection_code: str
    source: str
    odds: float
    captured_at: str


@router.get(
    "/{fixture_id}/odds",
    summary="场次赔率时序",
    response_model=list[OddsSnapshotView],
    responses={404: {"description": "fixture 不存在"}},
)
def get_fixture_odds(
    fixture_id: int,
    db: DbDep,
    market: Annotated[str, Query(description="玩法 poolCode")] = "had",
) -> list[OddsSnapshotView]:
    """一场比赛某玩法的全部赔率快照时序(append-only, 票 19 验收)。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    return [
        OddsSnapshotView(
            id=int(row["id"]),
            fixture_id=fixture_id,
            market_code=market,
            selection_code=str(row["selection_code"]),
            source=str(row["source"]),
            odds=float(row["odds"]),
            captured_at=str(row["captured_at"]),
        )
        for row in fx_store.odds_history(db, fixture_id, market)
    ]


class ManualJoinPayload(BaseModel):
    """人工映射输入（时间窗 join 残余补齐，票 20）。"""

    event_id: str = Field(min_length=1)
    sport_key: str = Field(min_length=1)


@router.post(
    "/{fixture_id}/join",
    summary="人工映射欧赔事件",
    response_model=dict[str, str],
    responses={404: {"description": "fixture 不存在"}},
)
def set_manual_join(
    fixture_id: int, payload: ManualJoinPayload, db: DbDep
) -> dict[str, str]:
    """把 fixture 手工映射到 The Odds API event（join_method=manual）。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    fx_store.set_odds_api_join(
        db, fixture_id, payload.event_id, payload.sport_key, "manual"
    )
    db.commit()
    return {"status": "joined", "method": "manual"}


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


@router.get(
    "/{fixture_id}/had-quote",
    summary="as-of had 报价证据判定",
    response_model=HadQuoteVerdictView,
    responses={404: {"description": "fixture 不存在"}},
)
def get_had_quote_verdict(
    fixture_id: int,
    db: DbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="决策时点(UTC ISO);默认现在")
    ] = None,
    freshness_seconds: Annotated[
        float, Query(ge=0, description="源新鲜度上限(秒),工程初值300")
    ] = DEFAULT_FRESHNESS_SECONDS,
    max_pair_gap_seconds: Annotated[
        float, Query(ge=0, description="两源时差上限(秒),工程初值300")
    ] = DEFAULT_PAIR_GAP_SECONDS,
) -> HadQuoteVerdictView:
    """按 as-of 取 had 报价证据，返回 有效/未知/拒绝、原因、age 与两源时差。"""
    if fx_store.get_fixture(db, fixture_id) is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    with corpus_duckdb.reader() as duck_con:
        # 票 07：请求域构造 reader（sid 解析注入）
        moment = as_of or datetime.now(UTC).isoformat(timespec="seconds")
        verdict = bind_quote_reads(
            db,
            duck_con,
            # 身份边界（批 1）：只认判定时刻已确认的身份（as-of）
            mapping.confirmed_sid_resolver(db, as_of=moment),
        ).adjudicate_had_quote(
            fixture_id,
            moment,
            freshness_seconds=freshness_seconds,
            max_pair_gap_seconds=max_pair_gap_seconds,
        )
    return HadQuoteVerdictView(
        fixture_id=verdict.fixture_id,
        as_of=verdict.as_of,
        kickoff_utc=verdict.kickoff_utc,
        status=verdict.status,
        reasons=verdict.reasons,
        sale_state=verdict.sale_state,
        single_eligible=verdict.single_eligible,
        jc_odds=verdict.jc_odds,
        jc_source_updated_at=verdict.jc_source_updated_at,
        jc_age_seconds=verdict.jc_age_seconds,
        jc_observed_at=verdict.jc_observed_at,
        jc_observed_age_seconds=verdict.jc_observed_age_seconds,
        sale_observed_at=verdict.sale_observed_at,
        sale_age_seconds=verdict.sale_age_seconds,
        eu_books=verdict.eu_books,
        eu_probabilities=verdict.eu_probabilities,
        eu_fair_odds=verdict.eu_fair_odds,
        eu_source_updated_at=verdict.eu_source_updated_at,
        eu_age_seconds=verdict.eu_age_seconds,
        pair_gap_seconds=verdict.pair_gap_seconds,
        sources=verdict.sources,
    )


class BookQuoteView(BaseModel):
    """
    研究页一行：某欧赔 book 的最新三向报价。

    ``book`` 为快照 source 原值（``srct:<space>:<cid>`` 或 legacy
    ``odds_api:<book>``）；``name`` 为书商字典显示名（name_en，仅
    srct 源且字典有名时给，否则前端回退 cid 剥前缀展示）；
    ``captured_at`` 取该 book 三向中最新的捕获时点。
    """

    book: str
    odds: SelectionTriple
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
    """单场深研室多市场去水隐含概率时序点（Ticket 16 / U3）。"""

    captured_at: str
    pinnacle_prob: float | None = None
    crown_prob: float | None = None
    jc_prob: float | None = None
    sharp_ah_line: float | None = None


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
    """半场分拆真 npxG、红牌减员分钟与首发身价卡（诚实标注 pending_75m）。"""

    home_h1_npxg: float | None = None
    home_h2_npxg: float | None = None
    away_h1_npxg: float | None = None
    away_h2_npxg: float | None = None
    home_red_minutes: int = 0
    away_red_minutes: int = 0
    lineup_value_drop_pct: float | None = None
    lineup_status: Literal["confirmed", "expected", "pending_75m"] = "pending_75m"
    home_lineup: list[LineupPlayerView] = Field(default_factory=list)
    away_lineup: list[LineupPlayerView] = Field(default_factory=list)
    injuries: list[str] = Field(default_factory=list)
    weather_summary: str | None = None


class FixtureResearchView(BaseModel):
    """单场研究页读模型（票 wb-02）：逐书赔率 + 共识 + 模型 + 资格判定。"""

    fixture_id: int
    match_code: str
    business_date: str
    competition: str
    tier: str
    home_team: str
    away_team: str
    kickoff_utc: str
    is_single: bool
    joined: bool
    jc_odds: SelectionTriple
    jc_updated_at: str | None = None
    books: list[BookQuoteView] = Field(default_factory=list)
    consensus: ConsensusView | None = None
    model: ModelForecastView | None = None
    had_quote: HadQuoteStatus | None = None
    timeline: list[MultiMarketTimelinePoint] = Field(default_factory=list)
    timeline_anchors: list[TimelineAnchorEvent] = Field(default_factory=list)
    kernel_lab: ScoreMatrixLabView | None = None
    half_npxg_card: HalfNpxgCardView = Field(default_factory=HalfNpxgCardView)
    polymarket_shadow: list[PolymarketShadowMarketView] = Field(default_factory=list)


@router.get(
    "/{fixture_id}/research",
    summary="单场研究页读模型",
    response_model=FixtureResearchView,
    responses={404: {"description": "fixture 不存在或无竞彩销售编号"}},
)
def get_fixture_research(
    fixture_id: int,
    db: DbDep,
    as_of: Annotated[
        IsoTimestamp | None, Query(description="判定时点(UTC ISO);默认现在")
    ] = None,
) -> FixtureResearchView:
    """
    一场比赛的研究视图。

    各欧赔 book 最新 H/D/A 与捕获时间、去水共识概率、模型（DC Forecast）
    概率与模型 EV、had 资格判定与开赛信息（票 wb-02）。

    共识口径与场次列表页一致（同 fixture 两页不出现两个共识）。
    duckdb+sqlite 同步查询走线程池，不阻塞事件循环（票 07①）。
    """
    detail = fx_store.fixture_detail(db, fixture_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    moment = as_of or datetime.now(UTC).isoformat(timespec="seconds")
    jc = fx_store.latest_odds_by_selection(db, fixture_id, "had", "sporttery")
    jc_odds = SelectionTriple(**{s: jc.get(s, (None,))[0] for s in SELECTIONS})
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id, as_of=moment)
    with corpus_duckdb.reader() as duck_con:
        quotes = quote_evidence.eu_book_quotes(
            db, fixture_id, duck_con=duck_con, sid=sid
        )
        book_names = quote_evidence.book_display_names(duck_con, quotes.keys())
        # 票 07：请求域 reader（闭包复用 :370 已解析的 sid，零重复查询；
        # eu_book_quotes 走 rows 家族外的逐书读取，原样）
        verdict = bind_quote_reads(db, duck_con, lambda _fid: sid).adjudicate_had_quote(
            fixture_id, moment
        )
    view = FixtureResearchView(
        fixture_id=fixture_id,
        match_code=str(detail["match_code"]),
        business_date=str(detail["business_date"]),
        competition=str(detail["competition_name"]),
        tier=str(detail["competition_tier"]),
        home_team=str(detail["home_team"]),
        away_team=str(detail["away_team"]),
        kickoff_utc=str(detail["kickoff_utc"]),
        is_single=bool(detail["is_single"]),
        joined=mapping.has_srct_link(db, fixture_id),
        jc_odds=jc_odds,
        jc_updated_at=max((at for _, at in jc.values()), default=None),
    )
    view.had_quote = HadQuoteStatus(
        as_of=moment,
        status=verdict.status,
        reasons=verdict.reasons,
        sale_state=verdict.sale_state,
        single_eligible=verdict.single_eligible,
        jc_source_updated_at=verdict.jc_source_updated_at,
        jc_age_seconds=verdict.jc_age_seconds,
        jc_observed_at=verdict.jc_observed_at,
        jc_observed_age_seconds=verdict.jc_observed_age_seconds,
        sale_observed_at=verdict.sale_observed_at,
        sale_age_seconds=verdict.sale_age_seconds,
        eu_age_seconds=verdict.eu_age_seconds,
        pair_gap_seconds=verdict.pair_gap_seconds,
        eu_books=verdict.eu_books,
    )
    view.books = [
        BookQuoteView(
            book=book,
            odds=SelectionTriple(**{s: sels.get(s, (None,))[0] for s in SELECTIONS}),
            captured_at=max((at for _, at in sels.values()), default=None),
            name=book_names.get(book),
        )
        for book, sels in sorted(quotes.items())
    ]
    by_selection: dict[str, dict[str, float]] = {s: {} for s in SELECTIONS}
    for book, sels in quotes.items():
        for sel, (odds, _) in sels.items():
            if sel in by_selection:
                by_selection[sel][book] = odds
    # 共识→Shin 装配单一正典在 odds_math.consensus_probs（与今日列表页同源）
    assembled = om.consensus_probs(by_selection, SELECTIONS)
    if assembled is not None:
        books, probs = assembled
        view.consensus = ConsensusView(
            books=books,
            low_confidence=om.consensus_low_confidence(books),
            probability=SelectionTriple(
                **{s: round(p, 4) for s, p in zip(SELECTIONS, probs, strict=True)}
            ),
        )
    forecast = (
        latest_forecast_asof(db, fixture_id, moment)
        if as_of is not None
        else latest_forecast(db, fixture_id)
    )
    matrix: ScoreMatrix | None = None
    if forecast is not None:
        payload = json.loads(forecast["payload"])
        matrix = forecast_matrix_from_payload(payload)
        had = matrix.had()
        view.model = ModelForecastView(
            model_version=str(forecast["model_version"]),
            issued_at=str(forecast["issued_at"]),
            probability=SelectionTriple(**{s: round(had[s], 4) for s in SELECTIONS}),
            ev=SelectionTriple(
                **{
                    s: round(om.expected_value(had[s], jc[s][0]), 4)
                    if s in jc and jc[s][0]
                    else None
                    for s in SELECTIONS
                }
            ),
        )
        hhad_ev = fx_store.latest_odds_evidence_asof(
            db, fixture_id, "hhad", moment, source="sporttery"
        )
        view.kernel_lab = _build_kernel_lab(
            matrix,
            payload,
            view.consensus,
            hhad_goal_line=today.extract_goal_line(hhad_ev),
        )
    view.timeline, view.timeline_anchors = _build_research_timeline(
        db, fixture_id, str(detail["kickoff_utc"]), moment, view.books
    )
    with corpus_duckdb.reader() as duck_con:
        kernel_had = live_pricing.enrich_fixture_research_with_kernel(
            db,
            duck_con,
            view,
            sid=sid,
            as_of=moment,
            builders=live_pricing.ResearchViewBuilders(
                lab=ScoreMatrixLabView,
                step=KernelWaterfallStep,
                timeline=MultiMarketTimelinePoint,
                anchor=TimelineAnchorEvent,
                half_card=HalfNpxgCardView,
                lineup=LineupPlayerView,
            ),
        )
        fair_probs: dict[str, float] | None = (
            {
                k: v
                for k, v in (
                    ("h", view.model.probability.h),
                    ("d", view.model.probability.d),
                    ("a", view.model.probability.a),
                )
                if v is not None
            }
            if view.model is not None
            else kernel_had
        )
        view.polymarket_shadow = build_shadow_market_views(
            duck_con,
            fixture_id=fixture_id,
            as_of=moment,
            fair_probs_90m=fair_probs,
        )
    return view


def _build_kernel_lab(
    matrix: ScoreMatrix,
    payload: dict[str, object],
    consensus: ConsensusView | None,
    *,
    hhad_goal_line: float | None = None,
) -> ScoreMatrixLabView:
    raw_rho = payload.get("rho")
    rho = (
        float(raw_rho)
        if not isinstance(raw_rho, bool)
        and isinstance(raw_rho, (int, float))
        and math.isfinite(float(raw_rho))
        else 0.0
    )
    size = len(matrix.grid)
    grid_7x7 = [
        [round(matrix.grid[h][a], 5) for a in range(min(7, len(matrix.grid[h])))]
        for h in range(min(7, size))
    ]
    raw_margins: dict[str, float] = {str(d): 0.0 for d in range(-4, 5)}
    for h in range(size):
        for a in range(len(matrix.grid[h])):
            diff = max(-4, min(4, h - a))
            raw_margins[str(diff)] += matrix.grid[h][a]
    margins = {k: round(v, 5) for k, v in raw_margins.items()}
    lam_h = round(matrix.lam_home, 4)
    lam_a = round(matrix.lam_away, 4)
    log_s = round(
        math.log(max(matrix.lam_home, 1e-6)) - math.log(max(matrix.lam_away, 1e-6)), 4
    )
    log_tau = round(
        math.log(max(matrix.lam_home, 1e-6)) + math.log(max(matrix.lam_away, 1e-6)), 4
    )
    sigma_p = round(
        0.015 if (consensus is not None and not consensus.low_confidence) else 0.028,
        4,
    )
    return ScoreMatrixLabView(
        lam_home=lam_h,
        lam_away=lam_a,
        rho=round(rho, 4),
        alpha_ht=HALF_SPLIT,
        ht_source="prior",
        sigma_p=sigma_p,
        grid_7x7=grid_7x7,
        skellam_margins=margins,
        hhad_goal_line=hhad_goal_line,
        waterfall=[
            KernelWaterfallStep(
                label="模型先验 (ln λ)",
                delta_s=log_s,
                delta_tau=log_tau,
                kind="prior",
            ),
            KernelWaterfallStep(
                label="基本面残差",
                delta_s=0.0,
                delta_tau=0.0,
                kind="fundamental",
            ),
            KernelWaterfallStep(
                label="合计强度 (ln λ)",
                delta_s=log_s,
                delta_tau=log_tau,
                kind="total",
            ),
        ],
    )


_PINNACLE_1X2_IDS = frozenset({"177", "srct:1x2:177", "pinnacle"})
_CROWN_1X2_IDS = frozenset({"545", "srct:1x2:545", "crown"})


def _latest_sharp_probs(
    books: list[BookQuoteView],
) -> tuple[float | None, float | None]:
    pin_prob: float | None = None
    crown_prob: float | None = None
    for b in books:
        h, d, a = b.odds.h, b.odds.d, b.odds.a
        if h is None or d is None or a is None or min(h, d, a) <= 1.0:
            continue
        p_h = om.shin_implied((h, d, a))[0]
        key = b.book.strip().lower()
        if key in _PINNACLE_1X2_IDS:
            pin_prob = round(p_h, 4)
        elif key in _CROWN_1X2_IDS:
            crown_prob = round(p_h, 4)
    return pin_prob, crown_prob


def _build_research_timeline(
    db: sqlite3.Connection,
    fixture_id: int,
    kickoff_utc: str,
    moment: str,
    books: list[BookQuoteView],
) -> tuple[list[MultiMarketTimelinePoint], list[TimelineAnchorEvent]]:
    pin_prob, crown_prob = _latest_sharp_probs(books)
    moment_dt = fx_store.kickoff_to_utc(moment)
    moment_ts = moment_dt.timestamp() if moment_dt is not None else float("inf")
    timeline: list[MultiMarketTimelinePoint] = []
    for row in fx_store.odds_history(db, fixture_id, "had", source="sporttery"):
        if str(row["selection_code"]) != "h":
            continue
        odds_val = float(row["odds"])
        if not math.isfinite(odds_val) or odds_val <= 1.0:
            continue
        obs_str = str(row["observed_at"] or row["captured_at"])
        obs_dt = fx_store.kickoff_to_utc(obs_str)
        if obs_dt is None or obs_dt.timestamp() > moment_ts:
            continue
        # 历史点仅记录真实竞彩轨迹；不将最新尖锐锚平铺回填历史
        timeline.append(
            MultiMarketTimelinePoint(
                captured_at=obs_str,
                pinnacle_prob=None,
                crown_prob=None,
                jc_prob=round(1.0 / odds_val, 4),
            )
        )
    timeline = today.downsample_evenly(timeline, 120)
    # 仅在末点（当前快照时刻）附着当前尖锐锚参考读数
    if timeline and (pin_prob is not None or crown_prob is not None):
        last = timeline[-1]
        timeline[-1] = MultiMarketTimelinePoint(
            captured_at=last.captured_at,
            pinnacle_prob=pin_prob,
            crown_prob=crown_prob,
            jc_prob=last.jc_prob,
        )

    anchors: list[TimelineAnchorEvent] = []
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is not None:
        anchors.append(
            TimelineAnchorEvent(
                at=(ko_dt - timedelta(minutes=75)).isoformat(),
                label="-75m 官方首发",
                kind="lineup_75m",
            )
        )
        stop_ms = sale_clock.sale_stop_ms(int(ko_dt.timestamp() * 1000))
        anchors.append(
            TimelineAnchorEvent(
                at=datetime.fromtimestamp(stop_ms / 1000.0, tz=UTC).isoformat(),
                label="SaleStop 停售锚",
                kind="salestop",
            )
        )
    return timeline, anchors
