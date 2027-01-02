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
    decision_supply,
    decision_window,
    identity_ledger,
    jc_srct_identity,
    sale_clock,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, connect_research, table_exists
from goalx_backend.evaluation import contraction, exposure
from goalx_backend.odds_math import shin_implied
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
    sync_count = 0
    sharp_vel: float | None = None
    steam_lag = False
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
            kernel = decision.solve_kernel(fid, ref_pages, face, cut)
            ref = decision.Reference(
                pages=ref_pages,
                kernel=kernel,
                previous=decision.solve_kernel(
                    fid, prior_pages, face, cut - _ADVERSE_LOOKBACK
                ),
                previous_pages=prior_pages,
                prior_listing=prior_listing,
            )
            adverse = ref.adverse("had", "h", play, market.goal_line)
            if kernel is not None and kernel.nowcast is not None:
                sync_count = kernel.nowcast.synchronous_sharp_count
            sharp_vel = ref.sharp_velocity("had", "h")
            if adverse is False and "h" in market.prices:
                steam_lag = ref.positive_steam_lag("had", "h", play, market.prices["h"])
    return saleable.DecisionEvidence(
        stop_ms=stop_ms,
        reference_ms=ref_ms,
        adverse=adverse,
        ready_ms=ready_ms,
        received_ms=seen_ms,
        confirmed_ms=confirmed_ms,
        synchronous_sharp_count=sync_count,
        sharp_velocity_pp_per_15m=sharp_vel,
        positive_steam_lag=steam_lag,
    )


_ADVERSE_DROP_EPS = 1e-9
type _ForwardObs = tuple[datetime, float | None, int | None, float | None]


def _sharp_home_prob(ref_pages: decision.Pages) -> float | None:
    """Probability-space average Shin de-vigged 1X2 home probability."""
    page = ref_pages.get("1x2")
    if page is None or not page.prices:
        return None
    probs: list[float] = []
    for p in page.prices:
        if len(p.values) == 3 and all(v > 1.0 for v in p.values):  # noqa: PLR2004
            probs.append(
                float(shin_implied((p.values[0], p.values[1], p.values[2]))[0])
            )
    return sum(probs) / len(probs) if probs else None


def _collect_forward_observations(
    windows: list[tuple[datetime, decision_window.DecisionWindow]],
) -> dict[int, list[_ForwardObs]]:
    """Collect chronologically sorted per-fixture HAD + sharp 1X2 observations."""
    obs: dict[int, list[_ForwardObs]] = {}
    for cut, window in sorted(windows, key=lambda item: item[0]):
        for fid, face in window.faces.items():
            market = face.menu.market("had")
            home_odds = market.prices.get("h") if market is not None else None
            pub_ms = market.published_at if market is not None else None
            sharp_p = _sharp_home_prob(window.pages.get(fid, {}))
            obs.setdefault(fid, []).append((cut, home_odds, pub_ms, sharp_p))
    return obs


def _leg_followup(
    history: list[_ForwardObs],
    cut: datetime,
) -> tuple[_ForwardObs | None, float | None]:
    """Return earliest post-cut menu obs and latest post-cut sharp home prob."""
    next_obs: _ForwardObs | None = None
    closing_sharp_p: float | None = None
    for row in history:
        if row[0] <= cut:
            continue
        if next_obs is None and (row[1] is not None or row[2] is not None):
            next_obs = row
        if row[3] is not None:
            closing_sharp_p = row[3]
    return next_obs, closing_sharp_p


def _record_pair_outcomes(
    cut: datetime,
    fid_a: int,
    fid_b: int,
    menus: dict[int, Any],
    ref_probs: dict[int, float | None],
    forward_obs: dict[int, list[_ForwardObs]],
    *,
    clv_values: list[float],
) -> tuple[bool, bool, bool, bool]:
    """Return (has_reprice_obs, did_reprice, has_adverse_obs, did_adverse)."""
    has_reprice_obs = False
    did_reprice = False
    has_adverse_obs = False
    did_adverse = False
    for fid in (fid_a, fid_b):
        market = menus[fid].market("had")
        if market is None:
            continue
        entry_odds = market.prices.get("h")
        entry_pub = market.published_at
        entry_sharp = ref_probs.get(fid)
        next_obs, close_sharp = _leg_followup(forward_obs.get(fid, []), cut)
        if next_obs is not None:
            has_reprice_obs = True
            if (next_obs[1] is not None and next_obs[1] != entry_odds) or (
                next_obs[2] is not None and next_obs[2] != entry_pub
            ):
                did_reprice = True
        if close_sharp is not None and entry_odds is not None:
            clv_values.append(close_sharp * entry_odds - 1.0)
            if entry_sharp is not None:
                has_adverse_obs = True
                if close_sharp < entry_sharp - _ADVERSE_DROP_EPS:
                    did_adverse = True
    return has_reprice_obs, did_reprice, has_adverse_obs, did_adverse


class _PolicySupplyAcc:
    def __init__(self, obs_map: dict[int, list[_ForwardObs]]) -> None:
        self.obs_map = obs_map
        self.admitted_edges: set[tuple[str, str]] = set()
        self.iso_weeks: set[str] = set()
        self.admitted_pairs = 0
        self.stale_source_change_rejections = 0
        self.stale_confirmation_rejections = 0
        self.positive_steam_lag_admitted = 0
        self.reprice_eval_pairs = 0
        self.repriced_pairs = 0
        self.adverse_eval_pairs = 0
        self.adverse_hit_pairs = 0
        self.clv_values: list[float] = []

    def record(
        self,
        *,
        cut: datetime,
        week: str,
        pair: tuple[int, int],
        verdict: saleable.TicketVerdict,
        proofs: dict[int, saleable.DecisionEvidence],
        menus: dict[int, Any],
        ref_probs: dict[int, float | None],
    ) -> None:
        if "stale_source_change" in verdict.problems:
            self.stale_source_change_rejections += 1
        if "stale_confirmation" in verdict.problems:
            self.stale_confirmation_rejections += 1
        if verdict.eligibility != saleable.SALEABLE:
            return
        fid_a, fid_b = pair
        self.admitted_pairs += 1
        self.admitted_edges.add((f"fixture:{fid_a}", f"fixture:{fid_b}"))
        self.iso_weeks.add(week)
        ev_a = proofs.get(fid_a)
        ev_b = proofs.get(fid_b)
        if (ev_a is not None and ev_a.positive_steam_lag) or (
            ev_b is not None and ev_b.positive_steam_lag
        ):
            self.positive_steam_lag_admitted += 1
        has_rep, did_rep, has_adv, did_adv = _record_pair_outcomes(
            cut,
            fid_a,
            fid_b,
            menus,
            ref_probs,
            self.obs_map,
            clv_values=self.clv_values,
        )
        if has_rep:
            self.reprice_eval_pairs += 1
            self.repriced_pairs += int(did_rep)
        if has_adv:
            self.adverse_eval_pairs += 1
            self.adverse_hit_pairs += int(did_adv)

    def to_summary(self, policy_version: str) -> dict[str, Any]:
        return {
            "policy": policy_version,
            "admitted_pairs": self.admitted_pairs,
            "disjoint_tickets": exposure.disjoint(self.admitted_edges),
            "iso_weeks": sorted(self.iso_weeks),
            "iso_week_count": len(self.iso_weeks),
            "stale_source_change_rejections": self.stale_source_change_rejections,
            "stale_confirmation_rejections": self.stale_confirmation_rejections,
            "positive_steam_lag_admitted": self.positive_steam_lag_admitted,
            "conditional_reprice_rate": (
                round(self.repriced_pairs / self.reprice_eval_pairs, 6)
                if self.reprice_eval_pairs > 0
                else None
            ),
            "clv_mean": (
                round(sum(self.clv_values) / len(self.clv_values), 6)
                if self.clv_values
                else None
            ),
            "adverse_selection_rate": (
                round(self.adverse_hit_pairs / self.adverse_eval_pairs, 6)
                if self.adverse_eval_pairs > 0
                else None
            ),
        }


def _evaluate_policy_supply(
    windows: list[tuple[datetime, decision_window.DecisionWindow]],
    policy: saleable.SalePolicy,
    *,
    prior_windows: dict[datetime, decision_window.DecisionWindow | None],
    forward_obs: dict[int, list[_ForwardObs]] | None = None,
) -> dict[str, Any]:
    obs_map = (
        forward_obs
        if forward_obs is not None
        else _collect_forward_observations(windows)
    )
    acc = _PolicySupplyAcc(obs_map)
    for cut, window in windows:
        fids = sorted(window.faces)
        if len(fids) < 2:  # noqa: PLR2004
            continue
        prior_window = prior_windows.get(cut)
        week = _iso_week_of_cut(cut)
        cut_ms = _ms(cut)
        proofs: dict[int, saleable.DecisionEvidence] = {}
        menus: dict[int, Any] = {}
        ref_probs: dict[int, float | None] = {}
        for fid in fids:
            face = window.faces[fid]
            ref_pages = window.pages.get(fid, {})
            ev = _build_had_evidence(cut, fid, face, ref_pages, prior_window)
            if ev is not None:
                proofs[fid] = ev
            menus[fid] = face.menu
            ref_probs[fid] = _sharp_home_prob(ref_pages)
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
            acc.record(
                cut=cut,
                week=week,
                pair=(fid_a, fid_b),
                verdict=verdict,
                proofs=proofs,
                menus=menus,
                ref_probs=ref_probs,
            )
    return acc.to_summary(policy.version)


def _compute_paired_evaluation(
    strict_supply: dict[str, Any],
    challenger_supply: dict[str, Any],
    *,
    challenger_sample_ready: bool,
) -> dict[str, Any]:
    strict_adv = strict_supply.get("adverse_selection_rate")
    chall_adv = challenger_supply.get("adverse_selection_rate")
    adv_diff = (
        round(float(chall_adv) - float(strict_adv), 6)
        if isinstance(chall_adv, (int, float)) and isinstance(strict_adv, (int, float))
        else None
    )
    return {
        "challenger_sample_ready": challenger_sample_ready,
        "challenger_conditional_reprice_rate": challenger_supply.get(
            "conditional_reprice_rate"
        ),
        "challenger_clv_mean": challenger_supply.get("clv_mean"),
        "strict_clv_mean": strict_supply.get("clv_mean"),
        "adverse_selection_rate_challenger": chall_adv,
        "adverse_selection_rate_strict": strict_adv,
        "adverse_selection_diff": adv_diff,
        "positive_steam_lag_admitted": _as_int(
            challenger_supply.get("positive_steam_lag_admitted")
        ),
        "ready_for_human_g2_signoff": challenger_sample_ready,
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
    if not table_exists(conn, "quote_observations"):
        empty_supply: dict[str, Any] = {
            "policy": SEALED_G2_POLICY,
            "admitted_pairs": 0,
            "disjoint_tickets": 0,
            "iso_weeks": [],
            "iso_week_count": 0,
            "stale_source_change_rejections": 0,
            "stale_confirmation_rejections": 0,
            "positive_steam_lag_admitted": 0,
            "conditional_reprice_rate": None,
            "clv_mean": None,
            "adverse_selection_rate": None,
        }
        empty_challenger = {**empty_supply, "policy": CHALLENGER_G2_POLICY}
        return (
            {
                "passed": False,
                "since_utc": effective_since,
                "official_cuts": 0,
                "srct_decision_observations": 0,
                "windows_reconstructed": 0,
                "min_iso_weeks": MIN_FORWARD_GRADE_A_ISO_WEEKS,
                "min_disjoint_tickets": MIN_FORWARD_GRADE_A_DISJOINT_TICKETS,
                "strict_supply": empty_supply,
                "blockers": ["missing_table:quote_observations"],
            },
            {
                "passed": False,
                "sealed_policy": SEALED_G2_POLICY,
                "challenger_policy": CHALLENGER_G2_POLICY,
                "challenger_spec_alias": CHALLENGER_SPEC_ALIAS,
                "strict": empty_supply,
                "challenger": empty_challenger,
                "adverse_selection_diff": None,
                "paired_evaluation": _compute_paired_evaluation(
                    empty_supply,
                    empty_challenger,
                    challenger_sample_ready=False,
                ),
                "blockers": [
                    "missing_table:quote_observations",
                    "paired_clv_adverse_selection_unevaluated",
                    "human_g2_readjudication_pending",
                ],
            },
        )
    window_facts = decision_window.forward_grade_a_window_facts(
        conn, since_utc=effective_since
    )
    windows = cast(
        "list[tuple[datetime, decision_window.DecisionWindow]]",
        window_facts["windows"],
    )
    prior_windows = {
        cut: decision_window.read_window(
            conn, set(window.faces), cut - _ADVERSE_LOOKBACK
        )
        for cut, window in windows
        if len(window.faces) >= 2  # noqa: PLR2004
    }
    forward_obs = _collect_forward_observations(windows)
    strict_supply = _evaluate_policy_supply(
        windows,
        saleable.STRICT,
        prior_windows=prior_windows,
        forward_obs=forward_obs,
    )
    challenger_supply = _evaluate_policy_supply(
        windows,
        saleable.CHALLENGER,
        prior_windows=prior_windows,
        forward_obs=forward_obs,
    )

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

    # G1 = Option A: decouple Gate 3 from gate_2["passed"] (strict_change_5m deadlock).
    challenger_sample_ready = (
        challenger_supply["iso_week_count"] >= MIN_FORWARD_GRADE_A_ISO_WEEKS
        and challenger_supply["disjoint_tickets"]
        >= MIN_FORWARD_GRADE_A_DISJOINT_TICKETS
    )
    paired_evaluation = _compute_paired_evaluation(
        strict_supply,
        challenger_supply,
        challenger_sample_ready=challenger_sample_ready,
    )
    g3_blockers: list[str] = []
    if challenger_supply["iso_week_count"] < MIN_FORWARD_GRADE_A_ISO_WEEKS:
        g3_blockers.append(
            f"challenger_iso_weeks={challenger_supply['iso_week_count']}"
            f"<{MIN_FORWARD_GRADE_A_ISO_WEEKS}"
        )
    if challenger_supply["disjoint_tickets"] < MIN_FORWARD_GRADE_A_DISJOINT_TICKETS:
        g3_blockers.append(
            f"challenger_disjoint_tickets={challenger_supply['disjoint_tickets']}"
            f"<{MIN_FORWARD_GRADE_A_DISJOINT_TICKETS}"
        )
    if not challenger_sample_ready:
        g3_blockers.append("paired_clv_adverse_selection_unevaluated")
    # Human written G2 adjudication remains mandatory before switching active G2.
    g3_blockers.append("human_g2_readjudication_pending")
    gate_3 = {
        "passed": not g3_blockers,
        "sealed_policy": SEALED_G2_POLICY,
        "challenger_policy": CHALLENGER_G2_POLICY,
        "challenger_spec_alias": CHALLENGER_SPEC_ALIAS,
        "strict": strict_supply,
        "challenger": challenger_supply,
        "adverse_selection_diff": paired_evaluation["adverse_selection_diff"],
        "paired_evaluation": paired_evaluation,
        "blockers": g3_blockers,
    }
    return gate_2, gate_3


def _build_gate_4_governance(
    conn: sqlite3.Connection,
    *,
    gate_1_passed: bool,
    gate_2_passed: bool,
    gate_3_passed: bool,
) -> tuple[dict[str, Any], bool, float]:
    gov = ledger_audit.live_governance_snapshot(conn)
    raw_tables = gov.get("tables_present")
    tables_present = (
        dict(cast("dict[str, bool]", raw_tables))
        if isinstance(raw_tables, dict)
        else {}
    )
    has_contraction = table_exists(conn, "contraction_transitions")
    tables_present["contraction_transitions"] = has_contraction
    missing_tables = sorted(name for name, ok in tables_present.items() if not ok)

    live_bankroll = _as_float(gov["live_bankroll_cny"])
    live_bets = _as_int(gov["live_bet_count"])
    raw_nominated = gov["nominated_candidates"]
    nominated = (
        list(cast("list[dict[str, object]]", raw_nominated))
        if isinstance(raw_nominated, list)
        else []
    )
    contraction_level = (
        contraction.current_level(conn).value if has_contraction else None
    )
    invariants_intact = not missing_tables and live_bankroll == 0.0 and live_bets == 0

    quality_gate_passed = 0
    if len(nominated) == 1 and table_exists(conn, "quality_gate_events"):
        vid = _as_int(nominated[0].get("version_id"))
        quality_gate_passed = int(
            conn.execute(
                "SELECT COUNT(*) FROM quality_gate_events "
                "WHERE challenger_version_id = ? AND passed = 1",
                (vid,),
            ).fetchone()[0]
        )

    five_arm_attested = False
    g4_blockers = [f"missing_governance_table:{name}" for name in missing_tables]
    if not missing_tables and (live_bankroll != 0.0 or live_bets != 0):
        g4_blockers.append(
            f"governance_seal_breach:bankroll={live_bankroll},live_bets={live_bets}"
        )
    if not gate_1_passed:
        g4_blockers.append("gate_1_not_passed")
    if not gate_2_passed:
        g4_blockers.append("gate_2_not_passed")
    if not gate_3_passed:
        g4_blockers.append("gate_3_not_passed")
    if len(nominated) != 1:
        g4_blockers.append(f"nominated_candidates={len(nominated)}!=1")
    elif quality_gate_passed < 1:
        g4_blockers.append("candidate_quality_gate_unpassed")
    if not five_arm_attested:
        g4_blockers.append("dev_five_arm_challenge_and_tax_bootstrap_unattested")

    gate_4: dict[str, Any] = {
        "passed": not g4_blockers,
        "tables_present": tables_present,
        "live_bankroll_cny": live_bankroll,
        "bankroll_event_count": gov["bankroll_event_count"],
        "live_bet_count": live_bets,
        "contraction_level": contraction_level,
        "nominated_candidates": nominated,
        "quality_gate_passed_count": quality_gate_passed,
        "five_arm_and_tax_bootstrap_attested": five_arm_attested,
        "invariants_intact": invariants_intact,
        "blockers": g4_blockers,
    }
    return gate_4, invariants_intact, live_bankroll


def evaluate_reopen_gate(
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    since_utc: str | None = None,
) -> dict[str, Any]:
    """Evaluate all four Ticket-05 reopen hard gates strictly read-only."""
    resolved = settings if settings is not None else get_settings()
    resolved_now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    inferred = infer_domain_layout(resolved.db_path)
    store = CorpusStore(
        resolved.corpus_root,
        checkpoint_path=inferred[1].catalog_db_path if inferred is not None else None,
    )
    storage_mode = "v2" if inferred is not None else "legacy"
    normalized_since = (
        decision_supply.normalize_since_utc(since_utc)
        if since_utc is not None
        else None
    )

    conn = connect(resolved.db_path, readonly=True)
    rconn = connect_research(resolved.research_db_path, readonly=True)
    try:
        closure = identity_ledger.closure_window(
            store.root, identity_ledger.previous_day(resolved_now)
        )
        _rows, catalog_present, _total_rows, unruled_n = (
            jc_srct_identity.list_adjudication_queue(
                rconn, limit=1, today=resolved_now.astimezone(UTC).date()
            )
        )
        gate_1 = _gate_1_identity(
            closure, catalog_present=catalog_present, pending_adjudications=unruled_n
        )

        win_start = identity_ledger.observation_window_start(store.root)
        effective_since = (
            normalized_since
            if normalized_since is not None
            else (
                identity_ledger.day_bounds_utc(win_start)[0]
                if win_start is not None
                else resolved_now.isoformat()
            )
        )
        gate_2, gate_3 = _build_supply_and_policy_gates(
            conn, effective_since=effective_since
        )
        catalog_conn: sqlite3.Connection | None = None
        if inferred is not None and inferred[1].catalog_db_path.is_file():
            try:
                catalog_conn = connect(inferred[1].catalog_db_path, readonly=True)
            except sqlite3.Error:
                catalog_conn = None
        try:
            pre_salestop_supply_split = (
                decision_window.collect_pre_salestop_supply_split(
                    conn,
                    catalog_conn=catalog_conn,
                    since_utc=effective_since,
                )
            )
        finally:
            if catalog_conn is not None:
                catalog_conn.close()
        gate_4, invariants_intact, live_bankroll = _build_gate_4_governance(
            conn,
            gate_1_passed=bool(gate_1["passed"]),
            gate_2_passed=bool(gate_2["passed"]),
            gate_3_passed=bool(gate_3["passed"]),
        )

        all_gates: dict[str, dict[str, Any]] = {
            "gate_1_identity_closure": gate_1,
            "gate_2_forward_grade_a_supply": gate_2,
            "gate_3_clock_policy_paired_evidence": gate_3,
            "gate_4_dev_challenge_and_g3_nomination": gate_4,
        }
        top_blockers = [
            f"{name}:{b}" for name, gate in all_gates.items() for b in gate["blockers"]
        ]
        try:
            fingerprint: dict[str, Any] | None = build_run_fingerprint(
                conn=conn, store=store
            )
        except sqlite3.Error:
            fingerprint = None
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
        "pre_salestop_supply_split": pre_salestop_supply_split,
        "blockers": top_blockers,
        "run_fingerprint": fingerprint,
    }
