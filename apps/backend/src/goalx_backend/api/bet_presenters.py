"""View presenters and persistence adapters for bet routes."""

from __future__ import annotations

import dataclasses
import json
import math
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal, cast

from fastapi import Request
from pydantic import ValidationError

from goalx_backend.api.bet_schemas import (
    BetCreate,
    BetEvSnapshotView,
    BetExecutionReceiptView,
    BetLegView,
    BetsDayBucketView,
    BetsModeSummaryView,
    BetView,
    ParlayLegNodePayload,
    SlipView,
)
from goalx_backend.betting import approval, decision, summary
from goalx_backend.betting import settle as settle_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.bet_review import BetReviewView, review_views
from goalx_backend.betting.bets import (
    BetDraft,
    PriceMismatchError,
    check_parlay_legs,
    create_bet_with_legs,
    replay_bet_id,
    resolve_paper_price,
    validate_selections,
)
from goalx_backend.betting.pricing_gate import (
    ParlayLegCorrelationMeta,
    joint_parlay_uncertainty,
    resolve_max_pairwise_rho_stress,
)
from goalx_backend.betting.tax_cliff import (
    OpenLiveTaxBet,
    TaxLegRef,
    compute_conditional_tax_group_prize,
    evaluate_tax_cliff,
)
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import corpus_duckdb, mapping
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import today as today_mod
from goalx_backend.data.quote_evidence import bind_quote_reads
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.data.selection import Market as FixedMarket
from goalx_backend.db import atomic
from goalx_backend.markets import (
    BASE_TICKET_YUAN,
)
from goalx_backend.modelling import calibrated
from goalx_backend.models import (
    PRICE_SOURCE_LIVE_BACKFILL,
    BetMode,
    LegInput,
)


def _ev_snapshot_view(row: sqlite3.Row) -> BetEvSnapshotView | None:
    """行 → 注级 EV 快照视图；四列全空（存量注/口径外注）返回 None。"""
    snapshot = BetEvSnapshotView(
        prob_consensus=row["snap_prob_consensus"],
        prob_model=row["snap_prob_model"],
        ev_consensus=row["snap_ev_consensus"],
        ev_model=row["snap_ev_model"],
    )
    fields = (
        snapshot.prob_consensus,
        snapshot.prob_model,
        snapshot.ev_consensus,
        snapshot.ev_model,
    )
    return snapshot if any(value is not None for value in fields) else None


def _expected_payout_for_receipt(
    row: sqlite3.Row,
    bet_row: sqlite3.Row | None = None,
    leg_actual_odds: Mapping[int, float] | None = None,
) -> float | None:
    """按官方 ¥2 基础票银行家舍入与封顶单源核算实票预计派彩（WC-05 / Ex-A5）。"""
    if str(row["outcome"]) == "aborted_below_floor":
        return None
    stake_raw = row["printed_stake"]
    if stake_raw is None and bet_row is not None:
        stake_raw = (
            bet_row["actual_stake"]
            if bet_row["actual_stake"] is not None
            else bet_row["stake"]
        )
    if stake_raw is None:
        return None
    effective_stake = float(stake_raw)
    if effective_stake < BASE_TICKET_YUAN:
        return None
    multiple = round(effective_stake) // BASE_TICKET_YUAN
    odds_list: list[float] = []
    if bet_row is not None:
        raw_legs: list[dict[str, object]] = json.loads(bet_row["legs"])
        if len(raw_legs) > 1:
            if leg_actual_odds:
                odds_list = [
                    float(
                        leg_actual_odds.get(
                            int(str(leg["fixture_id"])),
                            float(
                                str(
                                    leg.get("actual_odds")
                                    if leg.get("actual_odds") is not None
                                    else leg["locked_odds"]
                                )
                            ),
                        )
                    )
                    for leg in raw_legs
                ]
            elif any(leg.get("actual_odds") is not None for leg in raw_legs):
                odds_list = [
                    float(
                        str(
                            leg["actual_odds"]
                            if leg.get("actual_odds") is not None
                            else leg["locked_odds"]
                        )
                    )
                    for leg in raw_legs
                ]
    if not odds_list:
        odds_list = [float(row["terminal_odds"])]
    return evaluate_tax_cliff(odds_list, multiple * BASE_TICKET_YUAN).gross_prize


def _receipt_view(
    row: sqlite3.Row,
    bet_row: sqlite3.Row | None = None,
    leg_actual_odds: Mapping[int, float] | None = None,
) -> BetExecutionReceiptView:
    """回执行 → API 视图。"""
    outcome: Literal["purchased", "aborted_below_floor"] = (
        "aborted_below_floor"
        if str(row["outcome"]) == "aborted_below_floor"
        else "purchased"
    )
    return BetExecutionReceiptView(
        id=int(row["id"]),
        bet_id=int(row["bet_id"]),
        slip_id=int(row["slip_id"]) if row["slip_id"] is not None else None,
        outcome=outcome,
        decision_joint_odds=float(row["decision_joint_odds"]),
        walk_away_floor=(
            float(row["walk_away_floor"])
            if row["walk_away_floor"] is not None
            else None
        ),
        terminal_odds=float(row["terminal_odds"]),
        slippage_odds=float(row["slippage_odds"]),
        slippage_ev_delta=(
            float(row["slippage_ev_delta"])
            if row["slippage_ev_delta"] is not None
            else None
        ),
        printed_stake=(
            float(row["printed_stake"]) if row["printed_stake"] is not None else None
        ),
        printed_at=row["printed_at"],
        bankroll_delta=float(row["bankroll_delta"]),
        expected_payout=_expected_payout_for_receipt(row, bet_row, leg_actual_odds),
        note=row["note"],
        recorded_at=str(row["recorded_at"]),
    )


def _leg_views(
    raw_legs: list[dict[str, object]],
    fixture_briefs: Mapping[int, fx_store.FixtureBrief] | None,
) -> list[BetLegView]:
    out: list[BetLegView] = []
    for leg in raw_legs:
        fid_raw = leg.get("fixture_id")
        brief = (
            fixture_briefs.get(int(fid_raw))
            if fixture_briefs is not None and isinstance(fid_raw, (int, str))
            else None
        )
        out.append(
            BetLegView.model_validate(
                {
                    **leg,
                    "match_code": brief.match_code if brief is not None else None,
                    "home_team": brief.home_team if brief is not None else None,
                    "away_team": brief.away_team if brief is not None else None,
                    "competition": brief.competition if brief is not None else None,
                    "business_date": brief.business_date if brief is not None else None,
                    "kickoff_utc": brief.kickoff_utc if brief is not None else None,
                }
            )
        )
    return out


_FIXED_ODDS_MARKETS: frozenset[str] = frozenset({"had", "hhad", "ttg", "crs", "hafu"})
_OPEN_LIVE_STATUSES: frozenset[str] = frozenset({"open", "pending", "purchased"})


def _parse_leg_valuation_receipt(raw_receipt: object) -> Priced | None:
    if raw_receipt is None:
        return None
    try:
        if isinstance(raw_receipt, str):
            return Priced.model_validate_json(raw_receipt)
        if isinstance(raw_receipt, Mapping):
            return Priced.model_validate(raw_receipt)
    except (ValidationError, ValueError):
        return None
    return None


def _derive_bet_tax_group(
    market_kind: str,
    leg_views: list[BetLegView],
) -> str | None:
    if market_kind != "fixed" or not leg_views:
        return None
    dates: list[str] = []
    for leg in leg_views:
        if leg.business_date:
            dates.append(leg.business_date)
        elif leg.kickoff_utc:
            dates.append(fx_store.beijing_day(leg.kickoff_utc))
    return max(dates) if dates else None


def _leg_correlation_metas(
    raw_legs: list[dict[str, object]],
    leg_views: list[BetLegView],
) -> list[ParlayLegCorrelationMeta | None]:
    metas: list[ParlayLegCorrelationMeta | None] = []
    for raw_leg, lv in zip(raw_legs, leg_views, strict=True):
        bdate = lv.business_date or (
            fx_store.beijing_day(lv.kickoff_utc) if lv.kickoff_utc else ""
        )
        comp = lv.competition or ""
        raw_cell = raw_leg.get("calibration_cell_key")
        cell_key = (
            raw_cell.strip() if isinstance(raw_cell, str) and raw_cell.strip() else None
        )
        metas.append(
            ParlayLegCorrelationMeta(
                fixture_id=lv.fixture_id,
                competition=comp,
                business_date=bdate,
                calibration_cell_key=cell_key,
            )
            if (comp or bdate or cell_key)
            else None
        )
    return metas


def _derive_conservative_prob_and_floor(
    row: sqlite3.Row,
    raw_legs: list[dict[str, object]],
    leg_views: list[BetLegView],
    *,
    status_str: str,
    tax_group: str | None,
    open_live_bets: list[OpenLiveTaxBet] | None = None,
) -> tuple[float | None, float | None]:
    if str(row["market_kind"]) != "fixed" or not raw_legs:
        return None, None
    valuations: list[Priced] = []
    leg_odds: list[float] = []
    for leg in raw_legs:
        val = _parse_leg_valuation_receipt(leg.get("valuation_receipt"))
        if val is None:
            return None, None
        odds_raw = leg.get("locked_odds")
        if not isinstance(odds_raw, (int, float, str)) or isinstance(odds_raw, bool):
            return None, None
        odds = float(odds_raw)
        if not math.isfinite(odds) or odds <= 1.0:
            return None, None
        valuations.append(val)
        leg_odds.append(odds)

    if len(valuations) == 1:
        p_cons = float(valuations[0].p_lower)
    else:
        eff_rho_stress = resolve_max_pairwise_rho_stress(
            _leg_correlation_metas(raw_legs, leg_views)
        )
        est = joint_parlay_uncertainty(
            [v.p_hat for v in valuations],
            [v.sigma_p for v in valuations],
            rho_stress=eff_rho_stress,
        )
        p_cons = float(est.p_joint_lower)

    if not math.isfinite(p_cons) or p_cons < 0.0:
        return None, None

    eff_stake_raw = (
        row["actual_stake"] if row["actual_stake"] is not None else row["stake"]
    )
    eff_stake = float(eff_stake_raw) if eff_stake_raw is not None else 0.0
    valid_stake = (
        eff_stake
        if (
            math.isfinite(eff_stake)
            and eff_stake >= BASE_TICKET_YUAN
            and float(eff_stake).is_integer()
            and int(eff_stake) % BASE_TICKET_YUAN == 0
        )
        else 0.0
    )
    existing_prize = 0.0
    if (
        str(row["mode"]) == "live"
        and status_str in _OPEN_LIVE_STATUSES
        and tax_group is not None
        and open_live_bets
    ):
        existing_prize = compute_conditional_tax_group_prize(
            open_live_bets,
            target_tax_group=tax_group,
            draft_legs=[
                TaxLegRef(
                    fixture_id=lv.fixture_id,
                    market_code=lv.market_code,
                    selection_code=lv.selection_code,
                    goal_line=lv.goal_line,
                )
                for lv in leg_views
            ],
            exclude_bet_id=int(row["id"]),
        )
    floor = evaluate_tax_cliff(
        leg_odds,
        valid_stake,
        same_group_existing_prize=existing_prize,
        conservative_prob=p_cons,
    ).walk_away_odds_floor
    return round(p_cons, 6), floor


def _briefs_for_rows(
    db: sqlite3.Connection, rows: list[sqlite3.Row]
) -> dict[int, fx_store.FixtureBrief]:
    fids: set[int] = set()
    for row in rows:
        for leg in json.loads(row["legs"]):
            fid = leg.get("fixture_id")
            if isinstance(fid, int):
                fids.add(fid)
    return fx_store.fixture_briefs_by_ids(db, fids)


def _open_live_bets_for_rows(
    db: sqlite3.Connection, rows: list[sqlite3.Row]
) -> list[OpenLiveTaxBet] | None:
    has_open_live = any(
        str(row["mode"]) == "live"
        and str(row["market_kind"]) == "fixed"
        and dict(row).get("cancelled_at") is None
        and str(row["status"]) in _OPEN_LIVE_STATUSES
        for row in rows
    )
    if not has_open_live:
        return None
    return bt_store.open_live_fixed_bets_for_tax(db)


def _bet_view(
    row: sqlite3.Row,
    review: BetReviewView | None = None,
    execution_receipt: BetExecutionReceiptView | None = None,
    fixture_briefs: Mapping[int, fx_store.FixtureBrief] | None = None,
    open_live_bets: list[OpenLiveTaxBet] | None = None,
) -> BetView:
    """行 → API 视图。"""
    row_dict = dict(row)
    cancelled_at = (
        str(row_dict["cancelled_at"])
        if row_dict.get("cancelled_at") is not None
        else None
    )
    cancel_reason = (
        str(row_dict["cancel_reason"])
        if row_dict.get("cancel_reason") is not None
        else None
    )
    status_str = "cancelled" if cancelled_at is not None else str(row["status"])
    raw_legs: list[dict[str, object]] = json.loads(row["legs"])
    leg_views = _leg_views(raw_legs, fixture_briefs)
    tax_group = _derive_bet_tax_group(str(row["market_kind"]), leg_views)
    conservative_prob, walk_away_floor = _derive_conservative_prob_and_floor(
        row,
        raw_legs,
        leg_views,
        status_str=status_str,
        tax_group=tax_group,
        open_live_bets=open_live_bets,
    )
    return BetView(
        id=int(row["id"]),
        slip_id=row["slip_id"],
        mode=str(row["mode"]),
        market_kind=str(row["market_kind"]),
        purchased=bool(row["purchased"]),
        decision_stage=str(row["decision_stage"]),
        stake=float(row["stake"]),
        actual_stake=(
            float(row["actual_stake"]) if row["actual_stake"] is not None else None
        ),
        strategy_version=row["strategy_version"],
        placed_at=row["placed_at"],
        locked_at=row["locked_at"],
        created_at=str(row["created_at"]),
        status=status_str,
        payout=row["payout"],
        profit=row["profit"],
        settled_at=row["settled_at"],
        cancelled_at=cancelled_at,
        cancel_reason=cancel_reason,
        legs=leg_views,
        review=review,
        ev_snapshot=_ev_snapshot_view(row),
        conservative_prob=conservative_prob,
        walk_away_floor=walk_away_floor,
        tax_group=tax_group,
        price_source=row["price_source"],
        edge_source=row["edge_source"],
        clv=(float(row["clv"]) if row["clv"] is not None else None),
        client_request_id=row["client_request_id"],
        execution_receipt=execution_receipt,
    )


def _replay_or_conflict(
    db: sqlite3.Connection,
    client_request_id: str,
    fingerprint: str | None,
) -> BetView | None:
    """
    同键重放判定（票 06/09，API 视图层）。

    判定单源在域层 replay_bet_id（审计批C 附录⑦ 收敛），本函数只补
    BetView 呈现：同意图 → 既有注视图（201 同体回带）；异意图 →
    IntentConflictError（HTTP 层统一映射 409，不静默吞改）；无既有注/
    存量无指纹行 → None 走正常建注（v37 期旧行无可比对，降级旧回带）。
    并发竞态窗由域层同一异常兜底。
    """
    existing_id = replay_bet_id(db, client_request_id, fingerprint)
    if existing_id is None:
        return None
    existing = bt_store.get_bet(db, existing_id)
    if existing is None:
        return None
    return _bet_views(db, [existing])[0]


def _load_request_calibration(
    request: Request,
) -> calibrated.LoadedCalibration | None:
    """按请求上下文 Settings 装载已配置的折外校准工件（未配置返回 None）。"""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    if settings.calibration_artifact_path is None:
        return None
    return calibrated.load_calibration_artifact(
        settings.calibration_artifact_path, expected_model=calibrated.MODEL
    )


def _attach_pit_valuation_receipts(
    db: sqlite3.Connection,
    legs: list[LegInput],
    at: datetime,
    *,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> list[LegInput]:
    """Attach PIT lock-time valuation receipts before opening a SQLite write tx."""
    missing_fids = sorted(
        {
            leg.fixture_id
            for leg in legs
            if leg.valuation_receipt is None and leg.market_code in _FIXED_ODDS_MARKETS
        }
    )
    if not missing_fids:
        return legs
    book = (
        decision.read_book(db, at, missing_fids, loaded_calibration=loaded_calibration)
        if loaded_calibration is not None
        else decision.read_book(db, at, missing_fids)
    )
    if not book:
        return legs
    out: list[LegInput] = []
    for leg in legs:
        if (
            leg.valuation_receipt is not None
            or leg.market_code not in _FIXED_ODDS_MARKETS
        ):
            out.append(leg)
            continue
        entry = book.get(
            (leg.fixture_id, cast("FixedMarket", leg.market_code), leg.selection_code)
        )
        if entry is None or not isinstance(entry.value, Priced):
            out.append(leg)
            continue
        if (
            leg.market_code == "hhad"
            and leg.goal_line is not None
            and entry.value.goal_line is not None
            and abs(float(entry.value.goal_line) - float(leg.goal_line))
            >= _GOAL_LINE_MATCH_TOL
        ):
            out.append(leg)
            continue
        out.append(
            leg.model_copy(
                update={
                    "valuation_receipt": entry.value.model_dump_json(),
                    "calibration_cell_key": entry.calibration_cell_key,
                }
            )
        )
    return out


def _bet_views(
    db: sqlite3.Connection,
    rows: list[sqlite3.Row],
    *,
    include_receipts: bool = False,
) -> list[BetView]:
    """Batch-enrich ``BetView`` rows with zero N+1 SQL queries."""
    if not rows:
        return []
    reviews = review_views(db, rows)
    receipts = (
        bt_store.execution_receipts_by_bet_ids(db, (int(row["id"]) for row in rows))
        if include_receipts
        else {}
    )
    briefs = _briefs_for_rows(db, rows)
    open_live_bets = _open_live_bets_for_rows(db, rows)
    return [
        _bet_view(
            row,
            reviews.get(int(row["id"])),
            _receipt_view(receipts[int(row["id"])], bet_row=row)
            if int(row["id"]) in receipts
            else None,
            fixture_briefs=briefs,
            open_live_bets=open_live_bets,
        )
        for row in rows
    ]


def _persist_new_bet(
    db: sqlite3.Connection,
    payload: BetCreate,
    legs: list[LegInput],
    fingerprint: str | None,
    *,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> int:
    """资格校验 + 价绑定 + 落库（create_bet 的建新注内块；返回 bet id）。"""
    now = datetime.now(UTC)
    with corpus_duckdb.reader() as duck_con:
        # 票 07：请求域构造 reader（sid 解析注入）域内下传
        reads = bind_quote_reads(
            db,
            duck_con,
            # 身份边界（批 1）：只认请求时刻已确认的身份（as-of）
            mapping.confirmed_sid_resolver(db, as_of=now.isoformat(timespec="seconds")),
        )
        check_parlay_legs(legs)
        validate_selections(db, legs, reads=reads)
        if payload.mode is BetMode.LIVE:
            # live 回录独立路径：按实际条款结算，不要求等于系统报价
            bound, price_source = legs, PRICE_SOURCE_LIVE_BACKFILL
        else:
            bound, price_source, mismatches = resolve_paper_price(db, legs)
            if mismatches and not payload.allow_manual_price:
                raise PriceMismatchError(mismatches)
            if mismatches:
                # 显式手工价通道：客户端价保留，类标签③
                price_source = "manual_research"
        checked = approval.revalue(
            db,
            bound,
            payload.stake,
            now,
            mode=payload.mode,
            loaded_calibration=loaded_calibration,
        )
        enriched_legs = _attach_pit_valuation_receipts(
            db,
            checked.legs,
            now,
            loaded_calibration=loaded_calibration,
        )
        checked = dataclasses.replace(checked, legs=enriched_legs)
        with atomic(db):
            approval.check_menu(
                db,
                checked,
                manual_price=bool(payload.allow_manual_price)
                or payload.mode is BetMode.LIVE,
            )
            bet = create_bet_with_legs(
                db,
                BetDraft(
                    mode=payload.mode,
                    stake=payload.stake,
                    legs=checked.legs,
                    strategy_version=payload.strategy_version,
                    client_request_id=payload.client_request_id,
                    intent_fingerprint=fingerprint,
                ),
                reads=reads,
                price_source=price_source,
            )
            today_mod.invalidate_today_watermarks()
            return bet


def _mode_summary_view(
    face: summary.ModeSummary,
    *,
    clv_stats: tuple[float | None, float | None, int] = (None, None, 0),
) -> BetsModeSummaryView:
    avg_clv, clv_beat_rate, clv_n = clv_stats
    return BetsModeSummaryView(
        mode=face.mode,
        bets_n=face.bets_n,
        open_n=face.open_n,
        settled_n=face.settled_n,
        won_n=face.won_n,
        decided_n=face.decided_n,
        total_pnl=face.total_pnl,
        stake_settled=face.stake_settled,
        roi_stake_weighted=face.roi_stake_weighted,
        max_drawdown=face.max_drawdown,
        avg_clv=avg_clv,
        clv_beat_rate=clv_beat_rate,
        clv_n=clv_n,
        sum_ev_consensus=face.sum_ev_consensus,
        n_ev_consensus=face.n_ev_consensus,
        sum_ev_model=face.sum_ev_model,
        n_ev_model=face.n_ev_model,
        days=[
            BetsDayBucketView(
                date=bucket.date,
                settled_n=bucket.settled_n,
                won_n=bucket.won_n,
                decided_n=bucket.decided_n,
                pnl=bucket.pnl,
                sum_ev_consensus=bucket.sum_ev_consensus,
                n_ev_consensus=bucket.n_ev_consensus,
                sum_ev_model=bucket.sum_ev_model,
                n_ev_model=bucket.n_ev_model,
            )
            for bucket in face.days
        ],
    )


def _slip_view(
    row: sqlite3.Row, pool_info: settle_mod.PoolSlipLifecycle | None = None
) -> SlipView:
    """票行 → API 视图。"""
    return SlipView(
        id=int(row["id"]),
        mode=str(row["mode"]),
        placed_at=row["placed_at"],
        note=row["note"],
        created_at=str(row["created_at"]),
        bet_count=int(row["bet_count"]),
        # SUM 聚合字段统一 round 到分（票 01 三方一致；浮点尾差不外漏——
        # 此前只 round 了 pool 字段，stake/profit 裸 float 会渗出 8.000000000000002）
        stake_total=round(float(row["stake_total"]), 2),
        profit_total=round(float(row["profit_total"]), 2),
        combination_count=int(row["combination_count"]),
        pool_stake_total=round(float(row["pool_stake_total"]), 2),
        quarantined_combinations=int(row["quarantined_combinations"]),
        pool_period_id=pool_info.pool_period_id if pool_info else None,
        pool_period_no=pool_info.pool_period_no if pool_info else None,
        pool_market_code=pool_info.pool_market_code if pool_info else None,
        pool_settlement_status=pool_info.pool_settlement_status if pool_info else None,
        pool_gross_payout=pool_info.pool_gross_payout if pool_info else None,
        pool_tax_withheld=pool_info.pool_tax_withheld if pool_info else None,
        pool_net_payout=pool_info.pool_net_payout if pool_info else None,
        pool_net_profit=pool_info.pool_net_profit if pool_info else None,
        pool_tier_hits=pool_info.pool_tier_hits if pool_info else None,
        pool_settlement_notes=pool_info.pool_settlement_notes if pool_info else None,
    )


def _resolve_server_leg_cell_key(
    leg: ParlayLegNodePayload,
    book_entries: dict[tuple[int, str, str], decision.Entry],
) -> str | None:
    if leg.calibration_cell_key and leg.calibration_cell_key.strip():
        return leg.calibration_cell_key.strip()
    entry = book_entries.get((leg.fixture_id, leg.market_code, leg.selection_code))
    if entry is None:
        return None
    if (
        leg.market_code == "hhad"
        and leg.goal_line is not None
        and isinstance(entry.value, Priced)
        and entry.value.goal_line is not None
        and abs(float(entry.value.goal_line) - float(leg.goal_line))
        >= _GOAL_LINE_MATCH_TOL
    ):
        return None
    return entry.calibration_cell_key


_GOAL_LINE_MATCH_TOL = 1e-6
