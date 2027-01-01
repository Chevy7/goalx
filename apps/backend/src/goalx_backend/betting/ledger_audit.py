"""Read-only legacy ledger inspection; never infer or repair a purchase."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from goalx_backend.betting import store as bt_store
from goalx_backend.betting.settle import evaluate_bet
from goalx_backend.data import quote_evidence
from goalx_backend.data.results import draw_result_revisions_history
from goalx_backend.db import current_version, table_exists
from goalx_backend.money import cents_to_yuan, yuan_to_cents

REVISION_SCHEMA_VERSION = 4


def _legacy_safe_bets(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    v1+ 任意 schema 版本可读的注行（audit 面向未迁移旧库）。

    实际条款列（票 36 v6）与内容寻址报价列存在时一并带出，保证 live 实际条款注与
    锁价凭证核查口径与结算/重建引擎一致。
    """
    leg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(bet_legs)")}
    fields = [
        "'fixture_id', l.fixture_id",
        "'market_code', l.market_code",
        "'selection_code', l.selection_code",
        "'locked_odds', l.locked_odds",
        "'goal_line', json_extract(l.meta, '$.goal_line')",
    ]
    if "actual_odds" in leg_cols:
        fields.append("'actual_odds', l.actual_odds")
    if "snapshot_id" in leg_cols:
        fields.append("'snapshot_id', l.snapshot_id")
    for col in ("observation_sha256", "quote_source", "quote_observed_at"):
        if col in leg_cols:
            fields.append(f"'{col}', l.{col}")
    sql = (
        "SELECT b.*, "  # noqa: S608
        "ROUND(b.stake_cents / 100.0, 2) AS stake, "
        "CASE WHEN b.actual_stake_cents IS NULL THEN NULL "
        "ELSE ROUND(b.actual_stake_cents / 100.0, 2) END AS actual_stake, "
        "CASE WHEN b.payout_cents IS NULL THEN NULL "
        "ELSE ROUND(b.payout_cents / 100.0, 2) END AS payout, "
        "CASE WHEN b.profit_cents IS NULL THEN NULL "
        "ELSE ROUND(b.profit_cents / 100.0, 2) END AS profit, "
        "s.created_at AS locked_at, "
        "(SELECT json_group_array(json_object("
        + ", ".join(fields)
        + ")) FROM bet_legs l WHERE l.bet_id = b.id) AS legs"
        " FROM bets b LEFT JOIN bet_slips s ON s.id = b.slip_id ORDER BY b.id"
    )
    return conn.execute(sql).fetchall()


def audit_ledger(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return manual review evidence and correction history without writes."""
    findings: list[dict[str, Any]] = []
    balance_cents = 0
    for event in conn.execute(
        "SELECT id, occurred_at, kind, amount_cents, balance_after_cents, "
        "ROUND(amount_cents / 100.0, 2) AS amount_cny, "
        "ROUND(balance_after_cents / 100.0, 2) AS balance_after, "
        "bet_id, slip_id, note FROM bankroll_events ORDER BY id"
    ):
        balance_cents += int(event["amount_cents"])
        if balance_cents != int(event["balance_after_cents"]):
            findings.append(
                {
                    "kind": "balance_mismatch",
                    "event_id": event["id"],
                    "expected": cents_to_yuan(balance_cents),
                    "stored": event["balance_after"],
                }
            )
    for bet in _legacy_safe_bets(conn):
        events = conn.execute(
            "SELECT id, occurred_at, kind, amount_cents, balance_after_cents, "
            "ROUND(amount_cents / 100.0, 2) AS amount_cny, "
            "ROUND(balance_after_cents / 100.0, 2) AS balance_after, "
            "bet_id, slip_id, note FROM bankroll_events WHERE bet_id=? ORDER BY id",
            (bet["id"],),
        ).fetchall()
        issues = _bet_issues(conn, bet, events)
        if issues:
            findings.append(
                {
                    "bet_id": bet["id"],
                    "issues": issues,
                    "bet": dict(bet),
                    "events": [dict(e) for e in events],
                }
            )
    for row in conn.execute("SELECT * FROM settlements WHERE slip_id IS NOT NULL"):
        findings.append(
            {"kind": "unsupported_pool_finalization", "settlement": dict(row)}
        )
    history: dict[str, object] = {}
    if current_version(conn) >= REVISION_SCHEMA_VERSION or table_exists(
        conn, "settlement_revisions"
    ):
        # draw_result_revisions 归 data（ADR-0008，读经归属包函数）；
        # settlement_revisions 是 betting 自有表，包内字面量 SQL 合法
        history["draw_result_revisions"] = [
            dict(row) for row in draw_result_revisions_history(conn)
        ]
        history["settlement_revisions"] = [
            dict(row)
            for row in conn.execute("SELECT * FROM settlement_revisions ORDER BY id")
        ]
    return {
        "schema_version": current_version(conn),
        "manual_review": findings,
        "revision_history": history,
        "repairs_applied": False,
    }


def _bet_issues(  # noqa: C901
    conn: sqlite3.Connection, bet: sqlite3.Row, events: list[sqlite3.Row]
) -> list[str]:
    """Check one recorded bet against its ledger and the current rules."""
    issues: list[str] = []
    real = bet["mode"] == "live" and str(bet["decision_stage"]) == "purchased_live"
    stakes = [e for e in events if e["kind"] == "bet_stake"]
    paid_cents = sum(
        int(e["amount_cents"]) for e in events if e["kind"] == "bet_payout"
    )
    bet_dict = dict(bet)
    effective_stake_cents = int(
        bet_dict["actual_stake_cents"]
        if bet_dict.get("actual_stake_cents") is not None
        else bet_dict["stake_cents"]
    )
    # 票 01：paper 行携带 actual 条款=修复前异常旧行——结算/成绩面按绑定价
    # 忽略 actuals，异常本身在审计面点名（可见，不改写历史）
    if bt_store.paper_has_actual_terms(bet):
        issues.append("paper_actual_terms_anomaly")
    if not real and events:
        issues.append("events_without_live_purchase")
    if real:
        if len(stakes) != 1 or (
            sum(int(e["amount_cents"]) for e in stakes) + effective_stake_cents != 0
        ):
            issues.append("missing_or_duplicate_stake")
        if paid_cents != int(bet_dict["payout_cents"] or 0):
            issues.append("payout_mismatch")
    if bet["purchased"] and bet["slip_id"] is None:
        issues.append("purchase_without_slip")
    if any(e["slip_id"] is not None and e["slip_id"] != bet["slip_id"] for e in events):
        issues.append("slip_binding_mismatch")
    if bet["market_kind"] == "fixed" and bet["status"] != "open":
        outcome = evaluate_bet(conn, bet)
        if outcome.status != bet["status"] or (
            yuan_to_cents(outcome.payout) != int(bet_dict["payout_cents"] or 0)
        ):
            issues.append("settlement_differs_from_current_rules_or_result")
    if _has_locked_quote_evidence_mismatch(conn, bet):
        issues.append("locked_quote_evidence_mismatch")
    return issues


def _parse_audit_legs(bet: sqlite3.Row) -> list[dict[str, Any]]:
    raw_legs = bet["legs"]
    if not raw_legs:
        return []
    try:
        parsed = json.loads(raw_legs)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [leg for leg in parsed if isinstance(leg, dict)]


def _leg_quote_matches(conn: sqlite3.Connection, leg: dict[str, Any]) -> bool:
    obs_sha = leg.get("observation_sha256")
    snap_id = leg.get("snapshot_id")
    raw_goal_line = leg.get("goal_line")
    goal_line = float(raw_goal_line) if raw_goal_line is not None else None
    resolved = quote_evidence.resolve_quote_evidence(
        conn,
        observation_sha256=str(obs_sha) if obs_sha is not None else None,
        market_code=str(leg["market_code"]),
        selection_code=str(leg["selection_code"]),
        goal_line=goal_line,
        snapshot_id=int(snap_id) if snap_id is not None else None,
        fixture_id=int(leg["fixture_id"]),
        quote_source=(
            str(leg["quote_source"]) if leg.get("quote_source") is not None else None
        ),
    )
    if resolved is None:
        return False
    return (
        math.isclose(
            resolved.odds, float(leg["locked_odds"]), rel_tol=1e-9, abs_tol=1e-9
        )
        and resolved.fixture_id == int(leg["fixture_id"])
        and resolved.market_code == str(leg["market_code"])
        and resolved.selection_code == str(leg["selection_code"])
    )


def _has_locked_quote_evidence_mismatch(
    conn: sqlite3.Connection, bet: sqlite3.Row
) -> bool:
    """Verify locked quote evidence via content address (or legacy snapshot_id)."""
    if not quote_evidence.has_snapshot_table(conn):
        return False
    has_snapshot_rows: bool | None = None
    for leg in _parse_audit_legs(bet):
        obs_sha = leg.get("observation_sha256")
        if obs_sha is None and leg.get("snapshot_id") is None:
            continue
        if obs_sha is None:
            if has_snapshot_rows is None:
                has_snapshot_rows = quote_evidence.has_any_snapshot(conn)
            if not has_snapshot_rows:
                continue
        if not _leg_quote_matches(conn, leg):
            return True
    return False


def live_governance_snapshot(conn: sqlite3.Connection) -> dict[str, object]:
    """Read-only governance seal snapshot (bankroll, live bets, candidates)."""
    tables_present = {
        name: table_exists(conn, name)
        for name in (
            "bankroll_events",
            "bets",
            "strategy_versions",
            "version_transitions",
        )
    }
    balance = 0.0
    event_count = 0
    if tables_present["bankroll_events"]:
        event_count = int(
            conn.execute("SELECT COUNT(*) FROM bankroll_events").fetchone()[0]
        )
        latest = conn.execute(
            "SELECT balance_after_cents FROM bankroll_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latest is not None:
            balance = cents_to_yuan(int(latest["balance_after_cents"]))
    live_bet_count = 0
    if tables_present["bets"]:
        live_bet_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM bets "
                "WHERE mode = 'live' OR decision_stage = 'purchased_live'"
            ).fetchone()[0]
        )
    nominated: list[dict[str, object]] = []
    if tables_present["strategy_versions"] and tables_present["version_transitions"]:
        rows = conn.execute(
            """
            SELECT sv.id, sv.label, vt.to_state AS state, vt.ts
            FROM strategy_versions sv
            JOIN version_transitions vt
              ON vt.id = (
                  SELECT MAX(id) FROM version_transitions WHERE version_id = sv.id
              )
            WHERE vt.to_state IN ('candidate', 'live-real')
            ORDER BY sv.id
            """
        ).fetchall()
        nominated = [
            {
                "version_id": int(r["id"]),
                "label": str(r["label"]),
                "state": str(r["state"]),
                "ts": str(r["ts"]),
            }
            for r in rows
        ]
    return {
        "tables_present": tables_present,
        "live_bankroll_cny": round(balance, 2),
        "bankroll_event_count": event_count,
        "live_bet_count": live_bet_count,
        "nominated_candidates": nominated,
    }
