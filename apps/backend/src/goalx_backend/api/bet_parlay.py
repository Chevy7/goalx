"""Pool slip, paper account, and parlay optimizer handlers for bet routes."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from goalx_backend.api.bet_presenters import (
    _load_request_calibration,
    _resolve_server_leg_cell_key,
    _slip_view,
)
from goalx_backend.api.bet_schemas import (
    CompanionLegCandidateView,
    CompanionLegsRequest,
    CompanionLegsResponse,
    CrossPoolDominanceView,
    CurvePointView,
    DailyEquityPointView,
    EdgeSourceFaceView,
    MatchedParlayView,
    PaperAccountView,
    ParlayOptimizeRequest,
    ParlayOptimizeResponse,
    PerMarketView,
    PoolSlipCreate,
    PoolSlipPreview,
    PoolSlipPreviewRequest,
    SlipView,
    StrategyFaceView,
    SyntheticSplitLegView,
)
from goalx_backend.api.deps import ReadOnlyDbDep, get_db
from goalx_backend.betting import account, decision, ticket
from goalx_backend.betting import settle as settle_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.parlay_optimizer import (
    ParlayLegNode,
    check_cross_pool_dominance,
    match_global_two_leg_parlays,
)
from goalx_backend.betting.pricing_gate import ParlayLegCorrelationMeta
from goalx_backend.betting.tax_cliff import (
    build_tax_group_exposure_view,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import venues as venues_mod
from goalx_backend.data.pool import pool_period_exists
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.db import atomic
from goalx_backend.models import (
    BetMode,
)

DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def build_pool_slip_preview(
    payload: PoolSlipPreviewRequest, db: DbDep
) -> PoolSlipPreview:
    """Preview traditional pool slip combinations and total stake."""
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


def persist_pool_slip(payload: PoolSlipCreate, db: DbDep) -> SlipView:
    """Create a pending paper pool slip draft."""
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


def build_paper_account_view(db: ReadOnlyDbDep) -> PaperAccountView:
    """Assemble read-only paper account P&L summary."""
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


def compute_companion_legs(
    request: Request,
    payload: CompanionLegsRequest,
    db: ReadOnlyDbDep,
) -> CompanionLegsResponse:
    """Recommend tax-aware companion legs for non-single 2-leg parlays."""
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


def compute_parlay_optimize(
    request: Request,
    payload: ParlayOptimizeRequest,
    db: ReadOnlyDbDep,
) -> ParlayOptimizeResponse:
    """Run cross-pool dominance check and global 2-leg parlay matching."""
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
