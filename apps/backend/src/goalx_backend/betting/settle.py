"""结算编排用例：投影评估、批跑结算、开奖更正重算与影响预览（票 23/34/36）。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

from goalx_backend.betting import store as bt_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data import results as rs_store
from goalx_backend.db import atomic
from goalx_backend.markets import BASE_TICKET_YUAN, single_ticket_payout_cap
from goalx_backend.models import BetStatus, DrawResultInput, SettlementInput
from goalx_backend.settlement import (
    LegSpec,
    ResultFacts,
    SettlementOutcome,
    base_ticket_win_payout,
    detail_payload,
    settle_fixed_bet,
    settle_pool_slip,
)


@dataclass(frozen=True)
class ResultChangePreview:
    """预览里一条结果变化（票 36）。"""

    fixture_id: int
    is_correction: bool
    previous: dict[str, Any] | None
    replacement: dict[str, Any]


@dataclass(frozen=True)
class AffectedBetPreview:
    """预览里一注受影响注的当前 vs 投影结算。"""

    bet_id: int
    mode: str
    purchased: bool
    status_current: str
    payout_current: float | None
    status_projected: str
    payout_projected: float | None
    delta_payout: float | None


def _result_facts(row: sqlite3.Row) -> ResultFacts:
    """draw_results 行 → 结算投影。"""
    return ResultFacts(
        home_goals=int(row["home_goals"]),
        away_goals=int(row["away_goals"]),
        half_home_goals=(
            int(row["half_home_goals"]) if row["half_home_goals"] is not None else None
        ),
        half_away_goals=(
            int(row["half_away_goals"]) if row["half_away_goals"] is not None else None
        ),
        void=bool(row["void"]),
        void_reason=row["void_reason"],
    )


def _proposed_facts(result: DrawResultInput) -> ResultFacts:
    """导入载荷 → 结算投影（影响预览用，不落库）。"""
    return ResultFacts(
        home_goals=result.home_goals,
        away_goals=result.away_goals,
        half_home_goals=result.half_home_goals,
        half_away_goals=result.half_away_goals,
        void=result.void,
        void_reason=result.void_reason,
    )


def _effective_terms(
    bet: sqlite3.Row, *, legacy_paper_actuals: bool = False
) -> tuple[float, list[LegSpec]]:
    """
    一注的结算条款：实际执行条款优先，缺省回退建议条款（票 36）。

    兼容旧库/旧聚合行：actual_stake/actual_odds 缺失按建议条款结算。
    票 01 守卫：paper 注按建议（服务器绑定）条款结算——actual 列只对
    live 回录有意义，paper 行携带 actuals 属修复前异常旧行，不进结算。
    legacy_paper_actuals=True 仅供更正通道比对旧账（恢复修复前口径）。
    """
    paper = str(bet["mode"]) == "paper" and not legacy_paper_actuals
    fields = dict(bet)
    actual_stake = None if paper else fields.get("actual_stake")
    stake = float(actual_stake) if actual_stake is not None else float(bet["stake"])
    specs = [
        LegSpec(
            fixture_id=int(leg["fixture_id"]),
            market_code=str(leg["market_code"]),
            selection_code=str(leg["selection_code"]),
            locked_odds=float(
                leg["locked_odds"]
                if paper
                else (leg.get("actual_odds") or leg["locked_odds"])
            ),
            goal_line=leg["goal_line"],
        )
        for leg in json.loads(bet["legs"])
    ]
    return stake, specs


def _apply_live_parlay_receipt_odds(
    conn: sqlite3.Connection,
    bet: sqlite3.Row,
    stake: float,
    outcome: SettlementOutcome,
) -> SettlementOutcome:
    """按实票联合赔率重算未回录逐腿赔率的真金串关兑付（防资金账漂移）。"""
    if str(bet["mode"]) != "live" or outcome.status != "won":
        return outcome
    raw_legs = json.loads(bet["legs"])
    if len(raw_legs) < BASE_TICKET_YUAN or any(
        leg.get("actual_odds") is not None for leg in raw_legs
    ):
        return outcome
    receipt = bt_store.get_execution_receipt(conn, int(bet["id"]))
    if receipt is None or str(receipt["outcome"]) != "purchased":
        return outcome
    if any(leg.void for leg in outcome.legs):
        outcome.notes.append("receipt_joint_odds_skipped_void_leg")
        return outcome
    terminal_odds = float(receipt["terminal_odds"])
    is_even = (
        stake >= BASE_TICKET_YUAN
        and float(stake).is_integer()
        and int(stake) % BASE_TICKET_YUAN == 0
    )
    if is_even:
        base_prize, _ = base_ticket_win_payout([terminal_odds])
        cap = single_ticket_payout_cap(len(raw_legs))
        if cap is not None and base_prize > Decimal(cap):
            base_prize = Decimal(cap)
        payout = float(base_prize * (int(stake) // BASE_TICKET_YUAN))
    else:
        payout = round(stake * terminal_odds, 2)
    outcome.payout = payout
    outcome.profit = round(payout - stake, 2)
    outcome.notes.append(f"receipt_joint_odds:{terminal_odds}")
    return outcome


def evaluate_bet(
    conn: sqlite3.Connection, bet: sqlite3.Row, *, legacy_paper_actuals: bool = False
) -> SettlementOutcome:
    """Project a fixed bet against current results without changing stored facts."""
    stake, leg_specs = _effective_terms(bet, legacy_paper_actuals=legacy_paper_actuals)
    results = {
        int(fixture_id): _result_facts(row)
        for fixture_id, row in rs_store.draw_results_for_fixtures(
            conn, [spec.fixture_id for spec in leg_specs]
        ).items()
    }
    outcome = settle_fixed_bet(stake, leg_specs, results)
    if not legacy_paper_actuals:
        return _apply_live_parlay_receipt_odds(conn, bet, stake, outcome)
    return outcome


def _settle_one_bet(
    conn: sqlite3.Connection, bet: sqlite3.Row, *, reason: str = "settlement"
) -> str:
    """Persist settlement and append only the change in purchased live entitlement."""
    outcome = evaluate_bet(conn, bet)
    if not outcome.settled and bet["status"] == "open":
        return "open"
    real = bet["mode"] == "live" and str(bet["decision_stage"]) == "purchased_live"
    previous_payout = float(bet["payout"] or 0)
    events = bt_store.bankroll_events_for_bet(conn, int(bet["id"]))
    stakes = [event for event in events if event["kind"] == "bet_stake"]
    paid = sum(
        float(event["amount_cny"]) for event in events if event["kind"] == "bet_payout"
    )
    if real:
        consistent = (
            len(stakes) == 1
            and round(float(stakes[0]["amount_cny"]), 2) == -round(outcome.stake, 2)
            and bet["slip_id"] is not None
            and stakes[0]["slip_id"] in (None, bet["slip_id"])
            and round(paid - previous_payout, 2) == 0
        )
    else:
        consistent = not events
    if not consistent:
        raise ValueError(f"bet {bet['id']} 旧账异常, 请先执行 audit-ledger 并人工核查")
    delta = round(outcome.payout - previous_payout, 2)
    bt_store.save_settlement(
        conn,
        SettlementInput(
            bet_id=int(bet["id"]),
            status=BetStatus(outcome.status) if outcome.settled else BetStatus.PARTIAL,
            stake=outcome.stake,
            payout=outcome.payout,
            profit=outcome.profit,
            detail=detail_payload(outcome),
        ),
        reason=reason,
    )
    if real and delta:
        bt_store.record_bankroll_event(
            conn,
            "bet_payout",
            delta,
            bet_id=int(bet["id"]),
            slip_id=int(bet["slip_id"]),
            note=reason,
        )
    return outcome.status


def _matches_stored(bet: sqlite3.Row, outcome: SettlementOutcome) -> bool:
    """Stored 结算与投影一致（状态与派彩均等，票 01 更正通道比对用）。"""
    return outcome.status == bet["status"] and not round(
        outcome.payout - float(bet["payout"] or 0), 2
    )


def validate_correction_targets(
    conn: sqlite3.Connection, fixture_ids: set[int]
) -> None:
    """Refuse to silently repair legacy settlement errors while correcting facts."""
    for bet in bt_store.list_bets(conn):
        if bet["status"] == "open" or bet["market_kind"] != "fixed":
            continue
        if not any(
            int(leg["fixture_id"]) in fixture_ids for leg in json.loads(bet["legs"])
        ):
            continue
        if _matches_stored(bet, evaluate_bet(conn, bet)):
            continue
        # 票 01：已结 paper+actuals 旧行按绑定价重投影必与旧账分歧；若旧账
        # 恰与"尊重 actuals"的修复前口径一致，则分歧纯由本守卫引起——放行
        # 更正通道，resettle 按绑定价追加结算修订收敛（历史入 revisions）。
        if bt_store.paper_has_actual_terms(bet) and _matches_stored(
            bet, evaluate_bet(conn, bet, legacy_paper_actuals=True)
        ):
            continue
        raise ValueError(
            f"bet {bet['id']} 原结算与当前规则/事实不符, 请先 audit-ledger"
        )


def resettle_corrected_results(
    conn: sqlite3.Connection, fixture_ids: set[int], *, reason: str
) -> None:
    """Recompute affected finalized bets inside the result import transaction."""
    for bet in bt_store.list_bets(conn):
        if bet["market_kind"] != "fixed":
            continue
        if bet["status"] == "open" and not bt_store.settlement_exists(
            conn, int(bet["id"])
        ):
            continue
        affected = any(
            int(leg["fixture_id"]) in fixture_ids for leg in json.loads(bet["legs"])
        )
        if affected:
            _settle_one_bet(conn, bet, reason=reason)


def run_settlement(conn: sqlite3.Connection) -> dict[str, int]:
    """结算批跑：所有已开赛且有赛果的未结注/池票；返回统计。"""
    stats = {"settled": 0, "still_open": 0, "won": 0, "lost": 0, "void": 0}
    with atomic(conn):
        for bet in bt_store.list_bets(conn, only_open=True):
            status = (
                _settle_one_bet(conn, bet) if bet["market_kind"] == "fixed" else "open"
            )
            if status == "open":
                stats["still_open"] += 1
            else:
                stats["settled"] += 1
                stats[status] += 1
        # 传统足彩多奖级精确 DP 结算（W0-3 Bug 4）：缺赛果/缺官方 prize_tiers
        # 严格保持 open（绝不按 0 结算）
        for slip in bt_store.list_pending_pool_slips(conn):
            status = _settle_one_pool_slip(conn, slip)
            if status == "open":
                stats["still_open"] += 1
            else:
                stats["settled"] += 1
                stats[status] += 1
    return stats


def _resolve_pool_market_code(
    period_market: str, sample_selections: object
) -> str | None:
    """ttt14 与 pick9 共用期次市场码 ttt14，缺样本组合时 fail-closed 保持 open。"""
    if period_market != "ttt14":
        return period_market
    resolved: str | None = None
    if sample_selections:
        try:
            parsed: object = json.loads(str(sample_selections))
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            leg_len = len(cast("list[object]", parsed))
            resolved = {9: "pick9", 14: "ttt14"}.get(leg_len)
    return resolved


def _load_ready_pool_context(
    conn: sqlite3.Connection, slip: sqlite3.Row
) -> tuple[str, dict[int, list[str]], dict[int, ResultFacts], dict[str, Any]] | None:
    """加载待结池票上下文；任一前置（期次/奖级/载荷）缺失返回 None。"""
    period_id = slip["pool_period_id"]
    if period_id is None:
        return None
    period_row = pool_store.pool_period_with_state(conn, int(period_id))
    raw_tiers = period_row["prize_tiers"] if period_row is not None else None
    if period_row is None or not raw_tiers:
        return None
    try:
        raw_json: object = json.loads(str(raw_tiers))
    except json.JSONDecodeError:
        return None
    market_code = _resolve_pool_market_code(
        str(period_row["market_code"]), slip["sample_selections"]
    )
    if not isinstance(raw_json, dict) or market_code is None:
        return None
    pick_rows = bt_store.pool_picks_for_slip(conn, int(slip["id"]))
    if not pick_rows:
        return None
    match_fids: dict[int, int] = {
        int(match_row["match_seq"]): fid
        for match_row, fid in pool_store.match_rows_with_fixture_ids(
            conn, int(period_id)
        )
        if fid is not None
    }
    by_slot: dict[int, list[str]] = {}
    slot_to_fid: dict[int, int] = {}
    for row in pick_rows:
        seq = int(row["match_seq"])
        by_slot.setdefault(seq, []).append(str(row["selection_code"]))
        fid = (
            int(row["fixture_id"])
            if row["fixture_id"] is not None
            else match_fids.get(seq)
        )
        if fid is not None:
            slot_to_fid[seq] = fid
    draw_rows = rs_store.draw_results_for_fixtures(
        conn, sorted(set(slot_to_fid.values()))
    )
    results_by_slot = {
        seq: _result_facts(draw_rows[fid])
        for seq, fid in slot_to_fid.items()
        if fid in draw_rows
    }
    return market_code, by_slot, results_by_slot, cast("dict[str, Any]", raw_json)


def _settle_one_pool_slip(conn: sqlite3.Connection, slip: sqlite3.Row) -> str:
    """尝试结算一张纸面传统足彩池票；live 票或未就绪严格保持 ``open``。"""
    if str(slip["mode"]) == "live":
        return "open"
    ctx = _load_ready_pool_context(conn, slip)
    if ctx is None:
        return "open"
    market_code, by_slot, results_by_slot, prize_tiers = ctx
    slip_id = int(slip["id"])
    stake_per_comb = float(slip["stake_per_combination"] or 2.0)
    outcome = settle_pool_slip(
        market_code,
        by_slot,
        results_by_slot,
        prize_tiers,
        stake_per_combination=stake_per_comb,
    )
    if not outcome.settled:
        return "open"
    bt_store.save_settlement(
        conn,
        SettlementInput(
            slip_id=slip_id,
            status=BetStatus(outcome.status),
            stake=outcome.stake,
            payout=outcome.payout,
            profit=outcome.profit,
            detail={
                "status": outcome.status,
                "market_code": market_code,
                "combination_count": outcome.combination_count,
                "stake": outcome.stake,
                "gross_payout": outcome.gross_payout,
                "tax_withheld": outcome.tax_withheld,
                "payout": outcome.payout,
                "profit": outcome.profit,
                "tier_hits": {str(k): v for k, v in outcome.tier_hits.items()},
                "notes": outcome.notes,
            },
        ),
        reason="pool_settlement",
    )
    return outcome.status


@dataclass(frozen=True)
class DrawResultPreview:
    """开奖导入影响预览载荷（results 变化 + 受影响注投影）。"""

    results: list[ResultChangePreview]
    affected_bets: list[AffectedBetPreview]


def preview_draw_result_change(
    conn: sqlite3.Connection, results: list[DrawResultInput]
) -> DrawResultPreview:
    """
    开奖导入影响预览（票 36：只读，不落库、不冲正）。

    复用结算引擎：对受影响注用「现有事实 + 提议事实」投影对比，
    展示当前 vs 投影结算与资金差，导入路径才真正执行冲正。
    """
    with_results: dict[int, sqlite3.Row] = rs_store.draw_results_for_fixtures(
        conn, [r.fixture_id for r in results]
    )
    overlaid: dict[int, ResultFacts] = {
        fid: _result_facts(row) for fid, row in with_results.items()
    }
    effective: dict[int, DrawResultInput] = {}
    for result in results:
        previous = with_results.get(result.fixture_id)
        # 票 09：更正载荷 null 半场=保持现值（与 upsert 同语义），预览/显示/导入一致
        kept = rs_store.with_kept_halves(result, previous)
        effective[result.fixture_id] = kept
        overlaid[result.fixture_id] = _proposed_facts(kept)

    changes: list[ResultChangePreview] = []
    for result in results:
        previous = with_results.get(result.fixture_id)
        changes.append(
            ResultChangePreview(
                fixture_id=result.fixture_id,
                is_correction=previous is not None,
                previous=dict(previous) if previous is not None else None,
                replacement=effective[result.fixture_id].model_dump(
                    exclude={"correction_reason"}, mode="json"
                ),
            )
        )

    affected: list[AffectedBetPreview] = []
    for bet in bt_store.list_bets(conn):
        if bet["market_kind"] != "fixed":
            continue
        stake, leg_specs = _effective_terms(bet)
        if not any(spec.fixture_id in overlaid for spec in leg_specs):
            continue
        leg_fids = {spec.fixture_id for spec in leg_specs}
        facts = {fid: overlaid[fid] for fid in leg_fids if fid in overlaid}
        # 投影域 = 注的全部腿 fixture（票 A1）：payload 外的腿用现有事实补齐，
        # 仍缺事实的腿保持 awaiting——否则多腿更正预览恒报 open，冲正绕过审批门。
        for fid, row in rs_store.draw_results_for_fixtures(
            conn, sorted(leg_fids - overlaid.keys())
        ).items():
            facts[fid] = _result_facts(row)
        projected = settle_fixed_bet(stake, leg_specs, facts)
        settled_now = bet["status"] != "open"
        affected.append(
            AffectedBetPreview(
                bet_id=int(bet["id"]),
                mode=str(bet["mode"]),
                purchased=bool(bet["purchased"]),
                status_current=str(bet["status"]),
                payout_current=float(bet["payout"] or 0) if settled_now else None,
                status_projected=projected.status if projected.settled else "open",
                payout_projected=projected.payout if projected.settled else None,
                delta_payout=(
                    round(projected.payout - float(bet["payout"] or 0), 2)
                    if projected.settled and settled_now
                    else None
                ),
            )
        )
    return DrawResultPreview(results=changes, affected_bets=affected)
