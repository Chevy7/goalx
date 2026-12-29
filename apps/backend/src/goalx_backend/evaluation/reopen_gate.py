"""
Read-only four-gate evaluator for reopening G2/G3 quantitative strategy challenge.

Enforces Ticket 05 invariants without touching the sealed holdout confirmation
window or fabricating future calendar observations:
- Gate 1: 7 consecutive green ``batch5-observe`` v4 days (full weekend + lifecycle
  + ``identity-recompute`` parity + ``cutover-recompute`` matched + 0 pending
  adjudications).
- Gate 2: Forward post-cutover ``Grade A`` same-cut supply (>= 8 distinct ISO weeks
  AND >= 50 disjoint-leg 2-leg ``had`` tickets under ``strict_change_5m``).
- Gate 3: Paired ``strict_change_5m`` vs ``confirmed_menu_5m`` (``explicit_confirm_5m``)
  forward clock-policy comparison readiness.
- Gate 4: Governance seal invariants (``live_bankroll_cny == 0.0``, 0 live bets)
  and exactly 1 frozen candidate nominated before any single-shot ``G3`` unlock.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any, cast

from goalx_backend.betting import decision, ledger_audit, saleable
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    decision_window,
    identity_ledger,
    jc_srct_identity,
    sale_clock,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, connect_research, table_exists
from goalx_backend.evaluation import contraction, exposure
from goalx_backend.run_fingerprint import build_run_fingerprint
from goalx_backend.storage_layout import infer_domain_layout

MIN_IDENTITY_GREEN_DAYS = identity_ledger.CLOSURE_DAYS
MIN_FORWARD_GRADE_A_ISO_WEEKS = 8
MIN_FORWARD_GRADE_A_DISJOINT_TICKETS = 50
SEALED_G2_POLICY = saleable.STRICT.version
CHALLENGER_G2_POLICY = saleable.CHALLENGER.version
CHALLENGER_SPEC_ALIAS = "explicit_confirm_5m"
_ADVERSE_LOOKBACK = timedelta(minutes=15)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _iso_week_of_cut(cut: datetime) -> str:
    return sale_clock.sale_day_of(_ms(cut)).strftime("%G-W%V")


def _build_had_evidence(
    cut: datetime,
    fid: int,
    face: decision_window.OfficialFace,
    ref_pages: decision.Pages,
    prior_window: decision_window.DecisionWindow | None,
) -> saleable.DecisionEvidence | None:
    market = face.menu.market("had")
    play = face.listing.plays.get("had")
    if market is None or play is None:
        return None
    stop_ms = _ms(face.stop("had"))
    seen_ms = _ms(face.page.seen)
    ready_ms = _ms(face.page.ready)
    if not (seen_ms <= ready_ms <= _ms(cut)):
        return None
    confirmed_ms = (
        seen_ms
        if (
            market.sale_state == "on_sale"
            and market.pool_status == saleable.POOL_STATUS_SELLING
            and market.parlay_eligible is True
            and bool(saleable.parlay_max_legs(face.menu.parlay_formulas, "had"))
        )
        else None
    )
    anchor_dt = max((p.received for p in ref_pages.values() if p.prices), default=None)
    ref_ms = _ms(anchor_dt) if anchor_dt is not None else None
    adverse: bool | None = None
    if prior_window is not None and ref_pages:
        prior_face = prior_window.faces.get(fid)
        prior_pages = prior_window.pages.get(fid, {})
        prior_listing = prior_face.listing if prior_face is not None else None
        if prior_listing is not None and (
            prior_listing.kickoff,
            prior_listing.home,
            prior_listing.away,
        ) != (face.listing.kickoff, face.listing.home, face.listing.away):
            prior_listing = None
        if prior_listing is not None and prior_pages:
            ref = decision.Reference(
                pages=ref_pages,
                kernel=decision.solve_kernel(fid, ref_pages, face, cut),
                previous=decision.solve_kernel(
                    fid, prior_pages, face, cut - _ADVERSE_LOOKBACK
                ),
                previous_pages=prior_pages,
                prior_listing=prior_listing,
            )
            vals = [
                ref.adverse("had", code, play, market.goal_line)
                for code in ("h", "d", "a")
                if code in play.prices
            ]
            adverse = None if (not vals or any(v is None for v in vals)) else any(vals)
    return saleable.DecisionEvidence(
        stop_ms=stop_ms,
        reference_ms=ref_ms,
        adverse=adverse,
        ready_ms=ready_ms,
        received_ms=seen_ms,
        confirmed_ms=confirmed_ms,
    )


def _evaluate_policy_supply(
    conn: sqlite3.Connection,
    windows: list[tuple[datetime, decision_window.DecisionWindow]],
    policy: saleable.SalePolicy,
) -> dict[str, Any]:
    admitted_edges: set[tuple[str, str]] = set()
    iso_weeks: set[str] = set()
    admitted_pairs = 0
    stale_source_change_rejections = 0
    stale_confirmation_rejections = 0
    for cut, window in windows:
        fids = sorted(window.faces)
        if len(fids) < 2:  # noqa: PLR2004
            continue
        prior_window = decision_window.read_window(
            conn, set(fids), cut - _ADVERSE_LOOKBACK
        )
        week = _iso_week_of_cut(cut)
        cut_ms = _ms(cut)
        proofs: dict[int, saleable.DecisionEvidence] = {}
        menus: dict[int, Any] = {}
        for fid in fids:
            face = window.faces[fid]
            ref_pages = window.pages.get(fid, {})
            ev = _build_had_evidence(cut, fid, face, ref_pages, prior_window)
            if ev is not None:
                proofs[fid] = ev
            menus[fid] = face.menu
        for fid_a, fid_b in combinations(fids, 2):
            legs = (
                saleable.LegRequest(
                    fixture_id=fid_a, market_code="had", selection_code="h"
                ),
                saleable.LegRequest(
                    fixture_id=fid_b, market_code="had", selection_code="h"
                ),
            )
            verdict = saleable.admit_ticket(
                cut_ms, legs, menus, policy=policy, proofs=proofs
            )
            if "stale_source_change" in verdict.problems:
                stale_source_change_rejections += 1
            if "stale_confirmation" in verdict.problems:
                stale_confirmation_rejections += 1
            if verdict.eligibility == saleable.SALEABLE:
                admitted_pairs += 1
                admitted_edges.add((f"fixture:{fid_a}", f"fixture:{fid_b}"))
                iso_weeks.add(week)
    disjoint_count = exposure.disjoint(admitted_edges)
    return {
        "policy": policy.version,
        "admitted_pairs": admitted_pairs,
        "disjoint_tickets": disjoint_count,
        "iso_weeks": sorted(iso_weeks),
        "iso_week_count": len(iso_weeks),
        "stale_source_change_rejections": stale_source_change_rejections,
        "stale_confirmation_rejections": stale_confirmation_rejections,
    }


def _gate_1_identity(
    store_root_closure: dict[str, Any],
    *,
    catalog_present: bool,
    pending_adjudications: int,
) -> dict[str, Any]:
    blockers: list[str] = []
    green = int(store_root_closure.get("consecutive_green") or 0)
    if green < MIN_IDENTITY_GREEN_DAYS:
        blockers.append(f"consecutive_green={green}<{MIN_IDENTITY_GREEN_DAYS}")
    if not store_root_closure.get("weekend_covered"):
        blockers.append("weekend_covered=false")
    if not store_root_closure.get("lifecycles"):
        blockers.append("complete_lifecycle_missing")
    recompute = store_root_closure.get("recompute")
    if not (isinstance(recompute, dict) and recompute.get("consistent") is True):
        blockers.append("identity_recompute_not_consistent")
    cutover = store_root_closure.get("cutover_recompute")
    cutover_status = (
        str(cutover.get("status")) if isinstance(cutover, dict) else "missing"
    )
    if cutover_status != "matched":
        blockers.append(f"cutover_recompute={cutover_status}")
    if not catalog_present:
        blockers.append("jc_srct_catalog_absent")
    if pending_adjudications != 0:
        blockers.append(f"pending_adjudications={pending_adjudications}")
    passed = (
        bool(store_root_closure.get("closure_ready"))
        and catalog_present
        and pending_adjudications == 0
    )
    return {
        "passed": passed,
        "consecutive_green": green,
        "min_consecutive_green": MIN_IDENTITY_GREEN_DAYS,
        "weekend_covered": bool(store_root_closure.get("weekend_covered")),
        "complete_lifecycles": len(store_root_closure.get("lifecycles") or []),
        "recompute": recompute,
        "cutover_recompute": cutover,
        "catalog_present": catalog_present,
        "pending_adjudications": pending_adjudications,
        "blockers": blockers,
    }


def _as_float(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _build_supply_and_policy_gates(
    conn: sqlite3.Connection,
    *,
    effective_since: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    window_facts = decision_window.forward_grade_a_window_facts(
        conn, since_utc=effective_since
    )
    windows = cast(
        "list[tuple[datetime, decision_window.DecisionWindow]]",
        window_facts["windows"],
    )
    strict_supply = _evaluate_policy_supply(conn, windows, saleable.STRICT)
    challenger_supply = _evaluate_policy_supply(conn, windows, saleable.CHALLENGER)

    g2_blockers: list[str] = []
    if strict_supply["iso_week_count"] < MIN_FORWARD_GRADE_A_ISO_WEEKS:
        g2_blockers.append(
            f"iso_weeks={strict_supply['iso_week_count']}"
            f"<{MIN_FORWARD_GRADE_A_ISO_WEEKS}"
        )
    if strict_supply["disjoint_tickets"] < MIN_FORWARD_GRADE_A_DISJOINT_TICKETS:
        g2_blockers.append(
            f"disjoint_tickets={strict_supply['disjoint_tickets']}"
            f"<{MIN_FORWARD_GRADE_A_DISJOINT_TICKETS}"
        )
    gate_2 = {
        "passed": not g2_blockers,
        "since_utc": effective_since,
        "official_cuts": window_facts["official_cuts"],
        "srct_decision_observations": window_facts["srct_decision_observations"],
        "windows_reconstructed": len(windows),
        "min_iso_weeks": MIN_FORWARD_GRADE_A_ISO_WEEKS,
        "min_disjoint_tickets": MIN_FORWARD_GRADE_A_DISJOINT_TICKETS,
        "strict_supply": strict_supply,
        "blockers": g2_blockers,
    }

    g3_blockers: list[str] = []
    if not gate_2["passed"]:
        g3_blockers.append("gate_2_not_passed")
    if challenger_supply["disjoint_tickets"] < MIN_FORWARD_GRADE_A_DISJOINT_TICKETS:
        g3_blockers.append(
            f"challenger_disjoint_tickets={challenger_supply['disjoint_tickets']}"
            f"<{MIN_FORWARD_GRADE_A_DISJOINT_TICKETS}"
        )
    gate_3 = {
        "passed": not g3_blockers,
        "sealed_policy": SEALED_G2_POLICY,
        "challenger_policy": CHALLENGER_G2_POLICY,
        "challenger_spec_alias": CHALLENGER_SPEC_ALIAS,
        "strict": strict_supply,
        "challenger": challenger_supply,
        "adverse_selection_diff": None,
        "blockers": g3_blockers,
    }
    return gate_2, gate_3


def evaluate_reopen_gate(
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    since_utc: str | None = None,
) -> dict[str, Any]:
    """Evaluate all four Ticket-05 reopen hard gates strictly read-only."""
    resolved = settings if settings is not None else get_settings()
    resolved_now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    store = CorpusStore(resolved.corpus_root)
    storage_mode = (
        "v2" if infer_domain_layout(resolved.db_path) is not None else "legacy"
    )

    conn = connect(resolved.db_path, readonly=True)
    rconn = connect_research(resolved.research_db_path, readonly=True)
    try:
        closure = identity_ledger.closure_window(
            store.root, identity_ledger.previous_day(resolved_now)
        )
        _rows, catalog_present, _total_rows, unruled_n = (
            jc_srct_identity.list_adjudication_queue(rconn, limit=1)
        )
        gate_1 = _gate_1_identity(
            closure, catalog_present=catalog_present, pending_adjudications=unruled_n
        )

        win_start = identity_ledger.observation_window_start(store.root)
        effective_since = (
            since_utc
            if since_utc is not None
            else (
                identity_ledger.day_bounds_utc(win_start)[0]
                if win_start is not None
                else resolved_now.isoformat()
            )
        )
        gate_2, gate_3 = _build_supply_and_policy_gates(
            conn, effective_since=effective_since
        )

        gov = ledger_audit.live_governance_snapshot(conn)
        live_bankroll = _as_float(gov["live_bankroll_cny"])
        live_bets = _as_int(gov["live_bet_count"])
        raw_nominated = gov["nominated_candidates"]
        nominated = (
            list(cast("list[object]", raw_nominated))
            if isinstance(raw_nominated, list)
            else []
        )
        contraction_level = (
            contraction.current_level(conn).value
            if table_exists(conn, "contraction_transitions")
            else None
        )
        invariants_intact = live_bankroll == 0.0 and live_bets == 0

        g4_blockers: list[str] = []
        if not invariants_intact:
            g4_blockers.append(
                f"governance_seal_breach:bankroll={live_bankroll},live_bets={live_bets}"
            )
        if not gate_1["passed"]:
            g4_blockers.append("gate_1_not_passed")
        if not gate_2["passed"]:
            g4_blockers.append("gate_2_not_passed")
        if not gate_3["passed"]:
            g4_blockers.append("gate_3_not_passed")
        if len(nominated) != 1:
            g4_blockers.append(f"nominated_candidates={len(nominated)}!=1")
        gate_4 = {
            "passed": not g4_blockers,
            "live_bankroll_cny": live_bankroll,
            "bankroll_event_count": gov["bankroll_event_count"],
            "live_bet_count": live_bets,
            "contraction_level": contraction_level,
            "nominated_candidates": nominated,
            "invariants_intact": invariants_intact,
            "blockers": g4_blockers,
        }

        all_gates: dict[str, dict[str, Any]] = {
            "gate_1_identity_closure": gate_1,
            "gate_2_forward_grade_a_supply": gate_2,
            "gate_3_clock_policy_paired_evidence": gate_3,
            "gate_4_dev_challenge_and_g3_nomination": gate_4,
        }
        top_blockers = [
            f"{name}:{b}" for name, gate in all_gates.items() for b in gate["blockers"]
        ]
        fingerprint = build_run_fingerprint(conn=conn, store=store)
    finally:
        rconn.close()
        conn.close()
        store.close()

    return {
        "checked_at": resolved_now.isoformat(timespec="seconds"),
        "storage_mode": storage_mode,
        "invariants_intact": invariants_intact,
        "g2_active_policy": SEALED_G2_POLICY,
        "g3_holdout_status": "sealed_zero_touch",
        "live_bankroll_cny": live_bankroll,
        "reopen_ready": all(g["passed"] for g in all_gates.values()),
        "gates": all_gates,
        "blockers": top_blockers,
        "run_fingerprint": fingerprint,
    }
