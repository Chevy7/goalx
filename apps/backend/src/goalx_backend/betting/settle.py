"""结算编排用例：投影评估、批跑结算、开奖更正重算与影响预览（票 23/34/36）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast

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
    extract_pool_tier_prizes,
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


_POOL_GAME_FACE = {"ttt14": "sfc", "pick9": "rj", "goals4": "jqc", "htft6": "bqc"}


def _resolve_pool_market_code(
    period_market: str,
    sample_selections: object,
    stored_pool_market: object = None,
) -> str | None:
    """优先使用票级持久化的 pool_market_code；存量行按样本推断且缺证 fail-closed。"""
    if isinstance(stored_pool_market, str) and stored_pool_market in (
        "ttt14",
        "pick9",
        "goals4",
        "htft6",
    ):
        return stored_pool_market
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


def _extract_official_void_slots(
    prize_tiers: Mapping[str, Any] | None, market_code: str
) -> tuple[frozenset[int], str | None]:
    """解析官方开奖公告标记的无效/取消场次序号及来源。"""
    if not prize_tiers:
        return frozenset(), None
    face_key = _POOL_GAME_FACE.get(market_code, "")
    face = prize_tiers.get(face_key)
    raw_seqs: object = None
    source: str | None = None
    if isinstance(face, Mapping):
        raw_seqs = face.get("void_match_seqs")
        if isinstance(face.get("source"), str):
            source = str(face["source"])
    if raw_seqs is None:
        raw_seqs = prize_tiers.get("void_match_seqs")
    if source is None and isinstance(prize_tiers.get("source"), str):
        source = str(prize_tiers["source"])
    if not isinstance(raw_seqs, list):
        return frozenset(), source
    seqs = frozenset(
        int(x) for x in raw_seqs if isinstance(x, int) and not isinstance(x, bool)
    )
    return seqs, source


def _parse_prize_tiers_json(raw_tiers: object) -> dict[str, Any] | None:
    if not raw_tiers:
        return None
    try:
        parsed: object = json.loads(str(raw_tiers))
    except json.JSONDecodeError:
        return None
    return cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else None


def _build_pool_slot_facts(
    conn: sqlite3.Connection,
    period_id: int,
    market_code: str,
    pick_rows: Sequence[sqlite3.Row],
    prize_tiers: Mapping[str, Any] | None,
) -> tuple[dict[int, list[str]], set[int], dict[int, ResultFacts], str | None]:
    """构建单张池票的逐槽选项、胆码集合与赛果事实（含官方公告 void 场次）。"""
    match_fids: dict[int, int] = {
        int(match_row["match_seq"]): fid
        for match_row, fid in pool_store.match_rows_with_fixture_ids(conn, period_id)
        if fid is not None
    }
    by_slot: dict[int, list[str]] = {}
    bankers: set[int] = set()
    slot_to_fid: dict[int, int] = {}
    for row in pick_rows:
        seq = int(row["match_seq"])
        by_slot.setdefault(seq, []).append(str(row["selection_code"]))
        if "is_banker" in row.keys() and int(row["is_banker"] or 0) == 1:  # noqa: SIM118
            bankers.add(seq)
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
    void_seqs, payout_source = _extract_official_void_slots(prize_tiers, market_code)
    for seq in void_seqs:
        if seq in by_slot:
            results_by_slot[seq] = ResultFacts(
                home_goals=0,
                away_goals=0,
                void=True,
                void_reason=f"pool_official_void:{payout_source or 'official'}",
            )
    return by_slot, bankers, results_by_slot, payout_source


def _load_ready_pool_context(
    conn: sqlite3.Connection, slip: sqlite3.Row
) -> (
    tuple[
        str,
        str,
        dict[int, list[str]],
        set[int],
        dict[int, ResultFacts],
        dict[str, Any],
        str | None,
    ]
    | None
):
    """加载待结池票上下文；任一前置（期次/奖级/载荷）缺失返回 None。"""
    period_id = slip["pool_period_id"]
    if period_id is None:
        return None
    period_row = pool_store.pool_period_with_state(conn, int(period_id))
    if period_row is None:
        return None
    prize_tiers = _parse_prize_tiers_json(period_row["prize_tiers"])
    stored_market = (
        slip["pool_market_code"] if "pool_market_code" in slip.keys() else None  # noqa: SIM118
    )
    market_code = _resolve_pool_market_code(
        str(period_row["market_code"]), slip["sample_selections"], stored_market
    )
    if prize_tiers is None or market_code is None:
        return None
    pick_rows = bt_store.pool_picks_for_slip(conn, int(slip["id"]))
    if not pick_rows:
        return None
    by_slot, bankers, results_by_slot, payout_source = _build_pool_slot_facts(
        conn, int(period_id), market_code, pick_rows, prize_tiers
    )
    return (
        market_code,
        str(period_row["period_no"]),
        by_slot,
        bankers,
        results_by_slot,
        prize_tiers,
        payout_source,
    )


def _settle_one_pool_slip(conn: sqlite3.Connection, slip: sqlite3.Row) -> str:
    """尝试结算一张纸面传统足彩池票；live 票或未就绪严格保持 ``open``。"""
    if str(slip["mode"]) == "live":
        return "open"
    ctx = _load_ready_pool_context(conn, slip)
    if ctx is None:
        return "open"
    (
        market_code,
        period_no,
        by_slot,
        bankers,
        results_by_slot,
        prize_tiers,
        payout_source,
    ) = ctx
    slip_id = int(slip["id"])
    period_id = int(slip["pool_period_id"])
    prior_gross = bt_store.settled_pool_gross_by_period_game(
        conn, period_id, market_code, exclude_slip_id=slip_id
    )
    stake_per_comb = float(slip["stake_per_combination"] or 2.0)
    outcome = settle_pool_slip(
        market_code,
        by_slot,
        results_by_slot,
        prize_tiers,
        stake_per_combination=stake_per_comb,
        bankers=bankers,
        tax_group_prior_gross=prior_gross,
    )
    if not outcome.settled:
        return "open"
    detail: dict[str, Any] = {
        "status": outcome.status,
        "market_code": market_code,
        "period_no": period_no,
        "payout_source": payout_source or "agent",
        "combination_count": outcome.combination_count,
        "stake": outcome.stake,
        "gross_payout": outcome.gross_payout,
        "tax_withheld": outcome.tax_withheld,
        "payout": outcome.payout,
        "profit": outcome.profit,
        "tier_hits": {str(k): v for k, v in outcome.tier_hits.items()},
        "notes": outcome.notes,
    }
    if "settlement_detail" in slip.keys() and slip["settlement_detail"] is not None:  # noqa: SIM118
        try:
            existing_detail = json.loads(str(slip["settlement_detail"]))
        except json.JSONDecodeError:
            existing_detail = None
        if existing_detail == detail:
            return outcome.status
    bt_store.save_settlement(
        conn,
        SettlementInput(
            slip_id=slip_id,
            status=BetStatus(outcome.status),
            stake=outcome.stake,
            payout=outcome.payout,
            profit=outcome.profit,
            detail=detail,
        ),
        reason="pool_settlement",
    )
    return outcome.status


def settle_pool_slips_for_period(conn: sqlite3.Connection, pool_period_id: int) -> int:
    """官方派彩录入/更正后幂等核对并结算该期纸面池票；返回完成结算的票数。"""
    settled_count = 0
    with atomic(conn):
        for slip in bt_store.pool_slips_for_period(conn, pool_period_id):
            had_before = slip["settlement_detail"] is not None
            status = _settle_one_pool_slip(conn, slip)
            if status != "open" and not had_before:
                settled_count += 1
    return settled_count


PoolSettlementStatus = Literal["pending_results", "awaiting_payout_tier", "settled"]


@dataclass(frozen=True)
class PoolSlipLifecycle:
    """单张传统足彩池票的生命周期投影（无未结假 0，区分待赛果/待补派彩/已结算）。"""

    pool_period_id: int | None
    pool_period_no: str | None
    pool_market_code: str | None
    pool_settlement_status: PoolSettlementStatus
    pool_gross_payout: float | None = None
    pool_tax_withheld: float | None = None
    pool_net_payout: float | None = None
    pool_net_profit: float | None = None
    pool_tier_hits: dict[str, int] | None = None
    pool_settlement_notes: list[str] | None = None


def inspect_pool_slips_lifecycle(
    conn: sqlite3.Connection, slip_rows: Sequence[sqlite3.Row]
) -> dict[int, PoolSlipLifecycle]:
    """
    计算池票生命周期投影（pending_results / awaiting_payout_tier / settled）。

    赛果齐全但未录入对应玩法官方派彩奖金时，显式返回 ``awaiting_payout_tier``，
    绝不以 ¥0 或未中奖冒充已结算（Ex-A9）。
    """
    pool_rows = [
        row
        for row in slip_rows
        if int(row["pool_pick_count"] or 0) > 0 or row["pool_period_id"] is not None
    ]
    if not pool_rows:
        return {}
    picks_by_slip = bt_store.pool_picks_by_slip_ids(
        conn, [int(r["id"]) for r in pool_rows]
    )
    period_cache: dict[int, sqlite3.Row | None] = {}
    out: dict[int, PoolSlipLifecycle] = {}
    for row in pool_rows:
        sid = int(row["id"])
        period_id = (
            int(row["pool_period_id"]) if row["pool_period_id"] is not None else None
        )
        period_row: sqlite3.Row | None = None
        if period_id is not None:
            if period_id not in period_cache:
                period_cache[period_id] = pool_store.pool_period_with_state(
                    conn, period_id
                )
            period_row = period_cache[period_id]
        period_no = str(period_row["period_no"]) if period_row is not None else None
        period_market = (
            str(period_row["market_code"]) if period_row is not None else "ttt14"
        )
        stored_market = (
            row["pool_market_code"] if "pool_market_code" in row.keys() else None  # noqa: SIM118
        )
        market_code = _resolve_pool_market_code(
            period_market, row["sample_selections"], stored_market
        )
        if row["settlement_status"] is not None:
            raw_detail = row["settlement_detail"]
            try:
                detail = json.loads(str(raw_detail)) if raw_detail else {}
            except json.JSONDecodeError:
                detail = {}
            tier_hits = (
                {str(k): int(v) for k, v in detail.get("tier_hits", {}).items()}
                if isinstance(detail, dict)
                and isinstance(detail.get("tier_hits"), dict)
                else {}
            )
            notes = (
                [str(n) for n in detail.get("notes", [])]
                if isinstance(detail, dict) and isinstance(detail.get("notes"), list)
                else []
            )
            gross = (
                float(detail["gross_payout"])
                if isinstance(detail, dict)
                and isinstance(detail.get("gross_payout"), int | float)
                else float(row["settlement_payout"] or 0.0)
            )
            tax_w = (
                float(detail["tax_withheld"])
                if isinstance(detail, dict)
                and isinstance(detail.get("tax_withheld"), int | float)
                else 0.0
            )
            resolved_market = market_code or (
                str(detail["market_code"])
                if isinstance(detail, dict) and detail.get("market_code")
                else None
            )
            out[sid] = PoolSlipLifecycle(
                pool_period_id=period_id,
                pool_period_no=period_no,
                pool_market_code=resolved_market,
                pool_settlement_status="settled",
                pool_gross_payout=round(gross, 2),
                pool_tax_withheld=round(tax_w, 2),
                pool_net_payout=round(float(row["settlement_payout"] or 0.0), 2),
                pool_net_profit=round(float(row["settlement_profit"] or 0.0), 2),
                pool_tier_hits=tier_hits,
                pool_settlement_notes=notes,
            )
            continue
        prize_tiers = (
            _parse_prize_tiers_json(period_row["prize_tiers"])
            if period_row is not None
            else None
        )
        pick_rows = picks_by_slip.get(sid, [])
        status_str: PoolSettlementStatus = "pending_results"
        if period_id is not None and market_code is not None and pick_rows:
            by_slot, _bankers, results_by_slot, _src = _build_pool_slot_facts(
                conn, period_id, market_code, pick_rows, prize_tiers
            )
            all_results_ready = bool(by_slot) and all(
                slot in results_by_slot for slot in by_slot
            )
            if (
                all_results_ready
                and extract_pool_tier_prizes(market_code, prize_tiers) is None
            ):
                status_str = "awaiting_payout_tier"
        out[sid] = PoolSlipLifecycle(
            pool_period_id=period_id,
            pool_period_no=period_no,
            pool_market_code=market_code,
            pool_settlement_status=status_str,
        )
    return out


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
