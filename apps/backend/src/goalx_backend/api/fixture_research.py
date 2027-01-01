"""Read-model assembly helpers for single-fixture research routes."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request

from goalx_backend import odds_math as om
from goalx_backend.api.fixture_schemas import (
    BookGroupTier,
    BookQuoteView,
    ConsensusView,
    EndogenousFeaturesView,
    FixtureResearchView,
    HalfNpxgCardView,
    KernelWaterfallStep,
    LineupPlayerView,
    ModelForecastView,
    MultiMarketTimelinePoint,
    ResearchGoalsQuoteView,
    ResearchGoalsSelectionView,
    ResearchHhadQuoteView,
    ScoreMatrixLabView,
    TimelineAnchorEvent,
    resolve_as_of,
)
from goalx_backend.api.polymarket import (
    build_fixture_synthesis_view,
    build_shadow_market_views,
)
from goalx_backend.betting import (
    decision,
    live_pricing,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    mapping,
    quote_evidence,
    sale_clock,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import polymarket_replay as pmr
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.leagues import (
    classify_competition_liquidity_tier,
)
from goalx_backend.data.quote_evidence import (
    bind_quote_reads,
)
from goalx_backend.data.selection import (
    CanonicalSelectionValuation as Priced,
)
from goalx_backend.data.today import (
    HadQuoteStatus,
    SelectionTriple,
)
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.forecast import (
    forecast_matrix_from_payload,
    latest_forecast,
    latest_forecast_asof,
)
from goalx_backend.modelling.goals import (
    goals_selection_rows,
)
from goalx_backend.modelling.score_matrix import HALF_SPLIT, ScoreMatrix
from goalx_backend.models import IsoTimestamp


def _load_endogenous_features_view(
    db: sqlite3.Connection,
    settings: Settings,
    *,
    sid: str | None,
    home_team: str,
) -> EndogenousFeaturesView | None:
    """Attach venue cluster & PIT endogenous features when available."""
    from goalx_backend.data import venues as venues_mod  # noqa: PLC0415

    venue = venues_mod.resolve_venue(home_team, conn=db)
    travel_km: float | None = None
    h_rest: float | None = None
    a_rest: float | None = None
    rest_diff: float | None = None
    ref_name: str | None = None
    ref_n: int | None = None
    ref_pen: float | None = None
    ref_red: float | None = None
    if sid:
        with corpus_duckdb.reader(settings) as duck_con:
            if duck_con is not None:
                try:
                    from goalx_backend.data import (  # noqa: PLC0415
                        endogenous_features as endo_mod,
                    )

                    feat = endo_mod.lookup_materialized_endogenous_row(duck_con, sid)
                except Exception:
                    feat = None
                if feat is not None:
                    tr = feat.travel_and_rest
                    rp = feat.referee_profile
                    travel_km = tr.away_travel_km
                    h_rest = tr.home_rest_hours
                    a_rest = tr.away_rest_hours
                    rest_diff = tr.rest_diff_hours
                    ref_name = rp.referee_name if rp is not None else None
                    ref_n = rp.prior_matches if rp is not None else None
                    ref_pen = rp.penalties_per_match if rp is not None else None
                    ref_red = rp.red_cards_per_match if rp is not None else None
    if venue is None and all(
        v is None for v in (travel_km, rest_diff, ref_pen, ref_red)
    ):
        return None
    return EndogenousFeaturesView(
        venue_name=venue.name if venue is not None else None,
        stadium_cluster=venue.stadium_cluster if venue is not None else None,
        away_travel_km=travel_km,
        home_rest_hours=h_rest,
        away_rest_hours=a_rest,
        rest_diff_hours=rest_diff,
        referee_name=ref_name,
        referee_prior_matches=ref_n,
        referee_penalty_rate=ref_pen,
        referee_red_card_rate=ref_red,
    )


_SHARP_BOOK_TOKENS = (
    "177",
    "104",
    "545",
    "47",
    "pinnacle",
    "crown",
    "sbobet",
    "betfair",
    "平博",
    "皇冠",
    "利记",
)


_MAINSTREAM_BOOK_TOKENS = (
    "281",
    "bet365",
    "williamhill",
    "william hill",
    "bwin",
    "unibet",
    "ladbrokes",
    "interwetten",
    "macauslot",
    "coral",
    "威廉",
    "立博",
    "澳彩",
)


def _classify_book_tier_group(book: str, name: str | None) -> BookGroupTier:
    tail = book.rsplit(":", 1)[-1].strip().lower()
    joined = f"{book} {name or ''}".lower()
    if tail in ("177", "104", "545", "3", "47") or any(
        tok in joined for tok in _SHARP_BOOK_TOKENS
    ):
        return "sharp"
    if tail == "281" or any(tok in joined for tok in _MAINSTREAM_BOOK_TOKENS):
        return "mainstream"
    return "other"


def _compute_rest_days(
    db: sqlite3.Connection,
    team_id: int,
    kickoff_utc: str,
) -> float | None:
    ko_dt = fx_store.kickoff_to_utc(kickoff_utc)
    if ko_dt is None:
        return None
    prev_str = fx_store.previous_team_kickoff_utc(db, team_id, kickoff_utc)
    if prev_str is None:
        return None
    prev_dt = fx_store.kickoff_to_utc(prev_str)
    if prev_dt is None or prev_dt >= ko_dt:
        return None
    return round((ko_dt - prev_dt).total_seconds() / 86400.0, 1)


def _attach_research_full_markets_and_schedule(
    db: sqlite3.Connection,
    view: FixtureResearchView,
    *,
    detail: sqlite3.Row,
    moment: str,
    as_of_active: bool,
    fallback_matrix: ScoreMatrix | None,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> None:
    """Attach HHAD/TTG/CRS quotes + EV_lower and schedule rest context (WC-02)."""
    home_rest = _compute_rest_days(
        db, int(detail["home_team_id"]), str(detail["kickoff_utc"])
    )
    away_rest = _compute_rest_days(
        db, int(detail["away_team_id"]), str(detail["kickoff_utc"])
    )
    stage_raw = detail["stage"]
    motivation = (
        f"赛程阶段：{stage_raw}"
        if stage_raw is not None and str(stage_raw).strip()
        else None
    )
    view.half_npxg_card = view.half_npxg_card.model_copy(
        update={
            "home_rest_days": home_rest,
            "away_rest_days": away_rest,
            "motivation_note": motivation,
        }
    )

    active_matrix = fallback_matrix
    if view.kernel_lab is not None and (
        view.kernel_lab.lam_home > 0 and view.kernel_lab.lam_away > 0
    ):
        active_matrix = ScoreMatrix.from_lambdas(
            view.kernel_lab.lam_home,
            view.kernel_lab.lam_away,
            rho=view.kernel_lab.rho,
        )

    ko_dt = fx_store.kickoff_to_utc(view.kickoff_utc)
    moment_dt = fx_store.kickoff_to_utc(moment)
    pre_salestop = False
    if ko_dt is not None and moment_dt is not None:
        stop_ms = sale_clock.sale_stop_ms(int(ko_dt.timestamp() * 1000.0))
        pre_salestop = int(moment_dt.timestamp() * 1000.0) < stop_ms
    if moment_dt is not None:
        book = (
            decision.read_book(
                db, moment_dt, [view.fixture_id], loaded_calibration=loaded_calibration
            )
            if loaded_calibration is not None
            else decision.read_book(db, moment_dt, [view.fixture_id])
        )
        view.valuations = [e.value for e in book.values()]
    priced = [v for v in view.valuations if isinstance(v, Priced)]
    odds_bulk = fx_store.latest_odds_by_selection_bulk(
        db,
        [view.fixture_id],
        ["hhad", "ttg", "crs"],
        "sporttery",
        as_of=moment if as_of_active else None,
    )
    sales = {
        code: fx_store.latest_sale_status_asof(db, view.fixture_id, code, moment)
        for code in ("hhad", "ttg", "crs")
    }

    # HHAD
    hhad_latest = odds_bulk.get((view.fixture_id, "hhad"), {})
    hhad_ev = fx_store.latest_odds_evidence_asof(
        db, view.fixture_id, "hhad", moment, source="sporttery"
    )
    hhad_line = today.extract_goal_line(hhad_ev)
    if hhad_latest:
        hhad_sale = sales["hhad"]
        sale_state = str(hhad_sale["sale_state"]) if hhad_sale is not None else None
        single_el = (
            bool(hhad_sale["single_eligible"])
            if hhad_sale is not None and hhad_sale["single_eligible"] is not None
            else None
        )
        hhad_pickable = (
            bool(view.match_code)
            and pre_salestop
            and sale_state == "on_sale"
            and any(
                not v.reasons and v.market_code == "hhad" and v.goal_line == hhad_line
                for v in priced
            )
            and hhad_line is not None
        )
        hhad_prob: SelectionTriple | None = None
        hhad_ev_low: SelectionTriple | None = None
        if (
            active_matrix is not None
            and hhad_line is not None
            and float(hhad_line).is_integer()
        ):
            probs = active_matrix.hhad(hhad_line)
            hhad_prob = SelectionTriple(**{s: round(probs[s], 4) for s in SELECTIONS})
        vals = {
            v.selection_code: v
            for v in priced
            if v.market_code == "hhad"
            and v.goal_line == hhad_line
            and v.selection_code in hhad_latest
            and hhad_latest[v.selection_code][0] == v.quoted_odds
        }
        if vals:
            hhad_ev_low = SelectionTriple(**{s: v.ev_lower for s, v in vals.items()})
            hhad_prob = SelectionTriple(**{s: v.p_hat for s, v in vals.items()})
        view.hhad_quote = ResearchHhadQuoteView(
            goal_line=hhad_line,
            odds=SelectionTriple(
                **{s: hhad_latest.get(s, (None,))[0] for s in SELECTIONS}
            ),
            probability=hhad_prob,
            ev_lower=hhad_ev_low,
            single_eligible=single_el,
            sale_state=sale_state,
            pickable=hhad_pickable,
            updated_at=max((at for _, at in hhad_latest.values()), default=None),
        )

    # TTG & CRS
    for mkt_code, attr_name in (("ttg", "ttg_quote"), ("crs", "crs_quote")):
        latest = odds_bulk.get((view.fixture_id, mkt_code), {})
        odds_map = {sel: val[0] for sel, val in latest.items()}
        sale_row = sales[mkt_code]
        sale_state = str(sale_row["sale_state"]) if sale_row is not None else None
        single_el = (
            bool(sale_row["single_eligible"])
            if sale_row is not None and sale_row["single_eligible"] is not None
            else None
        )
        mkt_pickable = (
            bool(view.match_code)
            and pre_salestop
            and sale_state == "on_sale"
            and any(not v.reasons and v.market_code == mkt_code for v in priced)
            and bool(odds_map)
        )
        sels = (
            [
                ResearchGoalsSelectionView(**row)
                for row in goals_selection_rows(
                    active_matrix, mkt_code, odds_map, valuations=view.valuations
                )
            ]
            if active_matrix or odds_map
            else []
        )
        if sels:
            setattr(
                view,
                attr_name,
                ResearchGoalsQuoteView(
                    selections=sels,
                    single_eligible=single_el,
                    sale_state=sale_state,
                    pickable=mkt_pickable,
                    updated_at=max((at for _, at in latest.values()), default=None),
                ),
            )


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


_PINNACLE_1X2_IDS = frozenset({"177", "srct:1x2:177", "pinnacle"})
_CROWN_1X2_IDS = frozenset({"545", "srct:1x2:545", "crown"})


def build_fixture_research_view(  # noqa: C901, PLR0912, PLR0915
    request: Request,
    fixture_id: int,
    db: sqlite3.Connection,
    as_of: IsoTimestamp | None = None,
) -> FixtureResearchView:
    """Build single-fixture research view across books, consensus, and markets."""
    detail = fx_store.fixture_detail(db, fixture_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="fixture not found")
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    _, moment = resolve_as_of(as_of)
    jc = (
        fx_store.latest_odds_by_selection_asof(
            db, fixture_id, "had", "sporttery", moment
        )
        if as_of is not None
        else fx_store.latest_odds_by_selection(db, fixture_id, "had", "sporttery")
    )
    jc_odds = SelectionTriple(**{s: jc.get(s, (None,))[0] for s in SELECTIONS})
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id, as_of=moment)
    with corpus_duckdb.reader(settings) as duck_con:
        quotes = quote_evidence.eu_book_quotes(
            db,
            fixture_id,
            duck_con=duck_con,
            sid=sid,
            as_of=moment if as_of is not None else None,
        )
        open_quotes = quote_evidence.eu_book_open_quotes(
            db,
            fixture_id,
            duck_con=duck_con,
            sid=sid,
            as_of=moment if as_of is not None else None,
        )
        book_names = quote_evidence.book_display_names(duck_con, quotes.keys())
        # 票 07：请求域 reader（闭包复用已解析的 sid，零重复查询）
        verdict = bind_quote_reads(db, duck_con, lambda _fid: sid).adjudicate_had_quote(
            fixture_id, moment
        )
        res = today.visible_result_fields(detail, moment)
        raw_mc = detail["match_code"]
        raw_bdate = detail["business_date"]
        ko_str = str(detail["kickoff_utc"])
        comp_name = str(detail["competition_name"])
        comp_tier_db = str(detail["competition_tier"])
        view = FixtureResearchView(
            fixture_id=fixture_id,
            match_code=str(raw_mc) if raw_mc is not None else None,
            business_date=(
                str(raw_bdate)
                if raw_bdate is not None
                else (fx_store.beijing_day(ko_str) or moment[:10])
            ),
            competition=comp_name,
            tier=comp_tier_db,
            competition_liquidity_tier=classify_competition_liquidity_tier(
                comp_name, comp_tier_db
            ),
            home_team=str(detail["home_team"]),
            away_team=str(detail["away_team"]),
            kickoff_utc=ko_str,
            is_single=bool(detail["is_single"]) if raw_mc is not None else False,
            joined=mapping.has_srct_link(db, fixture_id),
            jc_odds=jc_odds,
            jc_updated_at=max((at for _, at in jc.values()), default=None),
            home_goals=res.home_goals,
            away_goals=res.away_goals,
            half_home_goals=res.half_home_goals,
            half_away_goals=res.half_away_goals,
            result_void=res.result_void,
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
                odds=SelectionTriple(
                    **{s: sels.get(s, (None,))[0] for s in SELECTIONS}
                ),
                open_odds=(
                    SelectionTriple(**{s: open_quotes[book].get(s) for s in SELECTIONS})
                    if book in open_quotes
                    else None
                ),
                tier_group=_classify_book_tier_group(book, book_names.get(book)),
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
                probability=SelectionTriple(
                    **{s: round(had[s], 4) for s in SELECTIONS}
                ),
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
        kernel_had, kernel_matrix, _kernel_tau, _kernel_vel = (
            live_pricing.solve_fixture_research_kernel(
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
        )
        fair_probs: dict[str, float] | None = (
            kernel_had
            if kernel_had is not None
            else (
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
                else None
            )
        )
        if kernel_had is not None:
            view.fair_prob = SelectionTriple(
                h=round(kernel_had["h"], 4) if "h" in kernel_had else None,
                d=round(kernel_had["d"], 4) if "d" in kernel_had else None,
                a=round(kernel_had["a"], 4) if "a" in kernel_had else None,
            )
        pm_raw = pm.read_polymarket_shadow_rows(
            duck_con, fixture_id=fixture_id, as_of=moment
        )
        lag_sec: float | None = None
        lag_status = "no_sharp_jump"
        pm_home_ids = [
            str(r["market_id"])
            for r in pm_raw
            if str(r.get("contract_semantics")) == "90m_3way"
            and r.get("outcome") == "h"
        ]
        if pm_home_ids:
            moment_dt_obj = fx_store.kickoff_to_utc(moment) or datetime.now(tz=UTC)
            pm_hist_map = pm.read_polymarket_orderbook_history(
                duck_con,
                market_ids=pm_home_ids,
                as_of=moment,
                since_utc=(moment_dt_obj - timedelta(hours=24)).isoformat(
                    timespec="seconds"
                ),
            )
            pm_pts: list[tuple[datetime, float]] = []
            for mid in pm_home_ids:
                for snap in pm_hist_map.get(mid, ()):
                    fill = pmr.simulate_vwap_fill(snap.asks, 500.0)
                    if fill.vwap_price is not None:
                        pm_pts.append((snap.observed_at, fill.vwap_price))
            sharp_pts = [
                (t_dt, pt.pinnacle_prob)
                for pt in view.timeline
                if pt.pinnacle_prob is not None
                and (t_dt := fx_store.kickoff_to_utc(pt.captured_at)) is not None
            ]
            lag_sec, lag_status = pmr.compute_sharp_lead_lag(
                sharp_pts, pm_pts, as_of_utc=moment_dt_obj
            )
            if pm_pts:
                pm_sorted = sorted(pm_pts, key=lambda x: x[0])
                pm_idx = 0
                last_pm: float | None = None
                for i, pt in enumerate(view.timeline):
                    pt_dt = fx_store.kickoff_to_utc(pt.captured_at)
                    if pt_dt is None:
                        continue
                    while pm_idx < len(pm_sorted) and pm_sorted[pm_idx][0] <= pt_dt:
                        last_pm = round(pm_sorted[pm_idx][1], 4)
                        pm_idx += 1
                    if last_pm is not None:
                        view.timeline[i] = pt.model_copy(
                            update={"polymarket_prob": last_pm}
                        )
        view.polymarket_synthesis = build_fixture_synthesis_view(
            pm_raw,
            fair_probs_90m=fair_probs,
            lag_seconds=lag_sec,
            lag_status=lag_status,
        )
        view.polymarket_shadow = build_shadow_market_views(
            duck_con,
            fixture_id=fixture_id,
            as_of=moment,
            fair_probs_90m=fair_probs,
            score_matrix=kernel_matrix,
        )
    _attach_research_full_markets_and_schedule(
        db,
        view,
        detail=detail,
        moment=moment,
        as_of_active=as_of is not None,
        fallback_matrix=matrix,
        loaded_calibration=(
            calibrated.load_calibration_artifact(
                settings.calibration_artifact_path, expected_model=calibrated.MODEL
            )
            if settings.calibration_artifact_path is not None
            else None
        ),
    )
    view.endogenous_features = _load_endogenous_features_view(
        db, settings, sid=sid, home_team=str(detail["home_team"])
    )
    return view
