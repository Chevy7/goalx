"""Ex-V4-7: joint_parlay_uncertainty unification & dual-mode companion leg isolation."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import approval, decision, store, ticket
from goalx_backend.betting.pricing_gate import (
    NO_POSITIVE_COMPANION_REASON,
    CompanionPoolOption,
    CompanionPrimaryLeg,
    SelectionCandidate,
    compute_ev_lower,
    evaluate_two_leg_parlay,
    joint_parlay_uncertainty,
    rank_companion_legs,
)
from goalx_backend.config import Settings
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.research_ledger import Access
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation.cash_replay import lock
from goalx_backend.evaluation.challenge import Phase
from goalx_backend.evaluation.companion_modes import (
    CompanionMenuDay,
    compare_companion_modes,
    format_comparison_table,
)
from goalx_backend.main import create_app
from goalx_backend.modelling.calibrated import Estimate

_AT = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
_PRE = _AT - timedelta(minutes=5)
_STOP = _AT + timedelta(hours=2)


def _cand(
    fid: str,
    p_point: float,
    sigma_p: float,
    odds: float,
    *,
    market: str = "had",
    sel: str = "h",
) -> SelectionCandidate:
    return SelectionCandidate(
        fixture_id=fid,
        market_code=market,
        selection_code=sel,
        odds=odds,
        p_point=p_point,
        sigma_p=sigma_p,
        decision_clock=_AT,
        quote_observed_at=_PRE,
        salestop_utc=_STOP,
    )


def _entry(conn, fid: int, at: datetime, p: float, sigma: float, odds: float):
    page = approval.menu_receipt(conn, at)
    assert page is not None
    face = approval.official_face(conn, page, fid, at)
    assert face is not None
    part = face.menu.markets["hhad"]
    part.prices["h"] = odds
    est = Estimate(p, sigma, p)
    v = Priced(
        status="priced",
        fixture_id=fid,
        market_code="hhad",
        selection_code="h",
        goal_line=-1,
        valuation_id=f"v-{fid}-{odds}",
        quote_version="q",
        calibration_version="cal",
        policy_version="strict_change_5m",
        evidence_grade=EvidenceGrade.STRICT,
        model_version="model",
        data_version="data",
        decision_cutoff_utc=at,
        quote_published_at_utc=at,
        local_received_at_utc=at,
        quote_confirmed_at_utc=at,
        reference_anchor_at_utc=at,
        effective_salestop_utc=face.stop("hhad"),
        reasons=(),
        quoted_odds=odds,
        p_hat=p,
        sigma_p=est.sigma,
        p_feasible_min=est.feasible,
        p_lower=est.lower,
        ev_point=odds * p - 1,
        ev_lower=odds * est.lower - 1,
        ev_upper=odds * est.upper - 1,
        single_eligible=True,
        parlay_eligible=True,
    )
    ms = int(at.timestamp() * 1000)
    proof = decision.saleable.DecisionEvidence(ms + 60_000, ms, False, ms, ms, ms)
    return decision.Entry(v, face, proof)


def test_ex_v4_7_worked_example_and_single_haircut() -> None:
    """Two legs p=0.515, sigma=0.020, SP=2.08 (k=1.5) -> EV_lower ~= +5.29%."""
    est = joint_parlay_uncertainty(
        [0.515, 0.515], [0.020, 0.020], rho_stress=0.0, k=1.5
    )
    expected_p_joint = 0.515 * 0.515
    expected_sigma = math.hypot(0.515 * 0.020, 0.515 * 0.020)
    expected_lower = expected_p_joint - 1.5 * expected_sigma
    expected_ev = expected_lower * (2.08 * 2.08) - 1.0

    assert est.p_joint == pytest.approx(expected_p_joint, abs=1e-12)
    assert est.sigma_joint == pytest.approx(expected_sigma, abs=1e-12)
    assert est.p_joint_lower == pytest.approx(expected_lower, abs=1e-12)
    assert expected_ev == pytest.approx(0.052939, abs=1e-5)

    # Legacy 2-leg positional form remains backward-compatible (returns 2-tuple).
    p_j, s_j = joint_parlay_uncertainty(0.515, 0.020, 0.515, 0.020)
    assert p_j == pytest.approx(expected_p_joint, abs=1e-12)
    assert s_j == pytest.approx(expected_sigma, abs=1e-12)

    # evaluate_two_leg_parlay uses joint_parlay_uncertainty (not 0.485^2 = 0.235225).
    leg_a = _cand("f1", 0.515, 0.020, 2.08)
    leg_b = _cand("f2", 0.515, 0.020, 2.08)
    parlay = evaluate_two_leg_parlay(leg_a, leg_b, stake=100.0, k=1.5)
    assert parlay.admitted is True
    assert parlay.p_joint_conservative == pytest.approx(
        round(expected_lower, 6), abs=1e-6
    )
    assert parlay.tax_cliff is not None
    # Official ¥2 base ticket rounds 2 * 2.08^2 = 8.6528 -> 8.65 (payout/2 = 4.325)
    assert parlay.tax_cliff.base_ticket_prize == 8.65
    expected_rounded_ev = expected_lower * (8.65 / 2.0) - 1.0
    assert parlay.tax_cliff.after_tax_ev == pytest.approx(
        round(expected_rounded_ev, 4), abs=1e-4
    )

    # Single-haircut lower bound strictly dominates naive p_lower^2 when sigma > 0.
    # On p=0.515, sigma=0.020, SP=2.08, fee=¥3 on ¥100 stake flips old +1.77% negative
    # while unified single-haircut stays positive (+5.26% - 3.00% = +2.26%).
    narrow_a = _cand("n1", 0.515, 0.020, 2.08)
    narrow_b = _cand("n2", 0.515, 0.020, 2.08)
    res_n = evaluate_two_leg_parlay(narrow_a, narrow_b, stake=100.0, k=1.5)
    assert res_n.admitted is True
    assert res_n.p_joint_conservative > (0.485 * 0.485) + 0.007
    assert (0.485 * 0.485) * (8.65 / 2.0) - 1.0 - 0.03 < 0.0
    assert res_n.p_joint_conservative * (8.65 / 2.0) - 1.0 - 0.03 > 0.0


def test_joint_parlay_uncertainty_m1_m3_zero_prob_and_rho_stress() -> None:
    # m = 1 degenerates identically to single-leg p_lower.
    p_cons, _, _ = compute_ev_lower(0.515, 0.020, 2.08, k=1.5)
    one = joint_parlay_uncertainty([0.515], [0.020], rho_stress=0.35, k=1.5)
    assert one.p_joint == pytest.approx(0.515, abs=1e-12)
    assert one.sigma_joint == pytest.approx(0.020, abs=1e-12)
    assert one.p_joint_lower == pytest.approx(p_cons, abs=1e-12)

    # m = 3 analytical delta-method variance with and without rho_stress.
    ps = [0.60, 0.50, 0.40]
    ss = [0.02, 0.015, 0.01]
    p3 = 0.60 * 0.50 * 0.40
    sens = [0.50 * 0.40 * 0.02, 0.60 * 0.40 * 0.015, 0.60 * 0.50 * 0.01]
    indep = joint_parlay_uncertainty(ps, ss, rho_stress=0.0, k=1.5)
    assert indep.p_joint == pytest.approx(p3, abs=1e-12)
    assert indep.sigma_joint == pytest.approx(math.hypot(*sens), abs=1e-12)

    corr = joint_parlay_uncertainty(ps, ss, rho_stress=0.25, k=1.5)
    var_corr = sum(s * s for s in sens) + 2.0 * 0.25 * (
        sens[0] * sens[1] + sens[0] * sens[2] + sens[1] * sens[2]
    )
    assert corr.sigma_joint == pytest.approx(math.sqrt(var_corr), abs=1e-12)
    assert corr.sigma_joint > indep.sigma_joint
    assert corr.p_joint_lower < indep.p_joint_lower

    # rho_stress = 1.0 hits comonotonic linear sum bound.
    comon = joint_parlay_uncertainty(ps, ss, rho_stress=1.0, k=1.5)
    assert comon.sigma_joint == pytest.approx(sum(sens), abs=1e-12)

    # Zero probability leg never triggers ZeroDivisionError.
    zero = joint_parlay_uncertainty([0.0, 0.60], [0.02, 0.01], k=1.5)
    assert zero.p_joint == 0.0
    assert zero.sigma_joint == pytest.approx(0.60 * 0.02, abs=1e-12)
    assert zero.p_joint_lower == 0.0


def test_joint_parlay_uncertainty_validation_errors() -> None:
    with pytest.raises(ValueError, match="至少包含 1 腿"):
        joint_parlay_uncertainty([], [])
    with pytest.raises(ValueError, match="长度"):
        joint_parlay_uncertainty([0.5, 0.5], [0.02])
    with pytest.raises(ValueError, match="rho_stress"):
        joint_parlay_uncertainty([0.5, 0.5], [0.02, 0.02], rho_stress=-0.1)
    with pytest.raises(ValueError, match="sigma"):
        joint_parlay_uncertainty([0.5, 0.5], [-0.01, 0.02])
    with pytest.raises(ValueError, match="sigma_p"):
        compute_ev_lower(0.5, -0.01, 2.0)
    with pytest.raises(ValueError, match="rho_stress"):
        joint_parlay_uncertainty([0.5, 0.5], [0.02, 0.02], rho_stress=1.1)


@pytest.mark.usefixtures("official_page")
def test_four_entrypoints_bitwise_consistent(db) -> None:
    """ticket.evaluate, companion ranker, parlay gate, and cash_replay.lock align."""
    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    a = _entry(db, 1, at, 0.515, 0.020, 2.08)
    b = _entry(db, 2, at, 0.515, 0.020, 2.08)
    assert isinstance(a.value, Priced)
    assert isinstance(b.value, Priced)

    empty = ticket.Exposure([])
    q = ticket.evaluate([a, b], at, 100.0, empty)
    assert not q.reasons
    assert q.rule_version == "fixed-2yuan-v2"

    # Parlay gate (carrying identical server correlation_meta)
    from goalx_backend.betting.pricing_gate import ParlayLegCorrelationMeta

    meta_a = ParlayLegCorrelationMeta(
        fixture_id=1,
        competition=a.face.competition,
        business_date=a.face.listing.business_date,
        calibration_cell_key=a.calibration_cell_key,
    )
    meta_b = ParlayLegCorrelationMeta(
        fixture_id=2,
        competition=b.face.competition,
        business_date=b.face.listing.business_date,
        calibration_cell_key=b.calibration_cell_key,
    )
    pg = evaluate_two_leg_parlay(
        SelectionCandidate(
            fixture_id="1",
            market_code="hhad",
            selection_code="h",
            odds=2.08,
            p_point=0.515,
            sigma_p=0.020,
            decision_clock=at,
            quote_observed_at=at,
            salestop_utc=a.face.stop("hhad"),
            correlation_meta=meta_a,
        ),
        SelectionCandidate(
            fixture_id="2",
            market_code="hhad",
            selection_code="h",
            odds=2.08,
            p_point=0.515,
            sigma_p=0.020,
            decision_clock=at,
            quote_observed_at=at,
            salestop_utc=b.face.stop("hhad"),
            correlation_meta=meta_b,
        ),
        stake=100.0,
    )
    assert pg.admitted is True
    assert pg.p_joint_conservative == pytest.approx(q.p_lower, abs=1e-6)
    assert pg.tax_cliff is not None
    assert pg.tax_cliff.after_tax_ev == q.cliff.after_tax_ev

    # Companion recommender
    ranked = rank_companion_legs(
        CompanionPrimaryLeg(
            fixture_id=1,
            business_date=a.face.listing.business_date,
            market_code="hhad",
            selection_code="h",
            odds=2.08,
            p_conservative=a.value.p_lower,
            p_hat=0.515,
            sigma_p=0.020,
            goal_line=-1.0,
            correlation_meta=meta_a,
        ),
        [
            CompanionPoolOption(
                fixture_id=2,
                match_code="周六002",
                business_date=b.face.listing.business_date,
                home_team="H",
                away_team="A",
                kickoff_utc=b.face.listing.kickoff.isoformat(),
                market_code="hhad",
                selection_code="h",
                odds=2.08,
                p_conservative=b.value.p_lower,
                p_hat=0.515,
                sigma_p=0.020,
                goal_line=-1.0,
                correlation_meta=meta_b,
            )
        ],
        stake=100.0,
        mode="paper",
    )
    assert len(ranked) == 1
    assert ranked[0].joint_p_conservative == pytest.approx(q.p_lower, abs=1e-6)
    assert ranked[0].joint_after_tax_ev_lower == q.cliff.after_tax_ev

    # cash_replay.lock uses ticket.evaluate with default decision_costs.
    order = lock("ord-1", [a, b], at, 100.0, empty, ticket.decision_costs())
    assert order.order == "ord-1"
    assert order.risk.stake == 100.0


def test_companion_modes_strict_vs_bounded_friction() -> None:
    """Strong primary (+8% EV_lower) + near-fair -1.2% companion (Ex-V4-7)."""
    primary = CompanionPrimaryLeg(
        fixture_id=11,
        business_date="2026-12-30",
        market_code="hhad",
        selection_code="h",
        odds=2.00,
        p_conservative=0.54,  # EV_lower = +8.0%
        p_hat=0.57,
        sigma_p=0.02,
        goal_line=-1.0,
    )
    pool = [
        # Near-fair low friction: p_lower = 0.494, odds = 2.00 -> EV_lower = -1.2%
        CompanionPoolOption(
            fixture_id=21,
            match_code="周三021",
            business_date="2026-12-30",
            home_team="主1",
            away_team="客1",
            kickoff_utc="2026-12-30T14:00:00+00:00",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_conservative=0.494,
            p_hat=0.524,
            sigma_p=0.02,
        ),
        # Excessive friction: EV_lower = -5.0% (< -2.0%)
        CompanionPoolOption(
            fixture_id=22,
            match_code="周三022",
            business_date="2026-12-30",
            home_team="主2",
            away_team="客2",
            kickoff_utc="2026-12-30T15:00:00+00:00",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_conservative=0.475,
            p_hat=0.505,
            sigma_p=0.02,
        ),
        # Adverse drift trap: excluded in BOTH modes!
        CompanionPoolOption(
            fixture_id=23,
            match_code="周三023",
            business_date="2026-12-30",
            home_team="主3",
            away_team="客3",
            kickoff_utc="2026-12-30T16:00:00+00:00",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_conservative=0.498,
            p_hat=0.528,
            sigma_p=0.02,
            adverse_selection_trap=True,
        ),
    ]

    # Production default mode is strict_dual_positive -> empty!
    strict = rank_companion_legs(primary, pool, stake=100.0, mode="paper")
    assert strict == []

    # bounded_friction admits ONLY fixture 21 (near-fair, no trap, joint >= +1.5%).
    bounded = rank_companion_legs(
        primary,
        pool,
        stake=100.0,
        mode="paper",
        companion_mode="bounded_friction",
        epsilon_max=0.02,
        min_joint_ev_lower=0.015,
    )
    assert [c.option.fixture_id for c in bounded] == [21]
    assert bounded[0].leg_friction == pytest.approx(-0.012, abs=1e-4)
    assert bounded[0].joint_after_tax_ev_lower >= 0.015

    # Joint tax_cliff dead zone still rejected even in bounded_friction.
    dz = rank_companion_legs(
        primary,
        pool,
        stake=2600.0,  # 2600 * 4 = 10400 in dead zone!
        mode="paper",
        companion_mode="bounded_friction",
    )
    assert dz == []


@pytest.mark.usefixtures("official_page")
def test_http_companion_endpoint_locked_to_strict_dual_positive(tmp_path, monkeypatch):
    """HTTP companion-legs endpoint stays locked to strict_dual_positive."""
    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    path = tmp_path / "server.sqlite"
    conn = connect(path)
    migrate(conn)
    a = _entry(conn, 1, at, 0.57, 0.02, 2.00)  # single EV_lower = +8.0%
    b = _entry(conn, 2, at, 0.524, 0.02, 2.00)  # single EV_lower = -1.2%
    assert isinstance(a.value, Priced)
    assert isinstance(b.value, Priced)
    ref_a = a.value.ref().model_dump(mode="json")

    def book(conn, when, ids=None):
        return {
            (1, "hhad", "h"): _entry(conn, 1, when, 0.57, 0.02, 2.00),
            (2, "hhad", "h"): _entry(conn, 2, when, 0.524, 0.02, 2.00),
        }

    monkeypatch.setattr(decision, "read_book", book)
    monkeypatch.setattr(store, "bankroll_balance", lambda _: 50000)
    settings = Settings(
        db_path=path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    conn.close()
    with TestClient(create_app(settings=settings)) as client:
        # Passing companion_mode="bounded_friction" stays locked on HTTP.
        resp = client.post(
            "/api/v1/bets/companion-legs",
            json={
                "primary": ref_a,
                "stake": 100,
                "companion_mode": "bounded_friction",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["candidates"] == []
        assert body["empty_reason"] == NO_POSITIVE_COMPANION_REASON

        # Client-supplied probability overrides remain rejected.
        forged = client.post(
            "/api/v1/bets/companion-legs",
            json={"primary": ref_a | {"p_hat": 0.99}, "stake": 100},
        )
        assert forged.status_code == 422


def test_offline_comparator_guards_and_table() -> None:
    day1 = CompanionMenuDay(
        business_date="2026-12-01",
        primary=CompanionPrimaryLeg(
            fixture_id=101,
            business_date="2026-12-01",
            market_code="hhad",
            selection_code="h",
            odds=2.00,
            p_conservative=0.54,
            p_hat=0.57,
            sigma_p=0.02,
        ),
        pool=(
            CompanionPoolOption(
                fixture_id=201,
                match_code="周二201",
                business_date="2026-12-01",
                home_team="A",
                away_team="B",
                kickoff_utc="2026-12-01T14:00:00+00:00",
                market_code="had",
                selection_code="h",
                odds=2.00,
                p_conservative=0.494,
                p_hat=0.524,
                sigma_p=0.02,
            ),
        ),
        stake=100.0,
        winning_fixture_ids=frozenset({101, 201}),
        entity_keys=("jc:101", "jc:201"),
    )
    day2 = replace(
        day1,
        business_date="2026-12-08",
        primary=replace(day1.primary, fixture_id=102, business_date="2026-12-08"),
        pool=(
            replace(
                day1.pool[0],
                fixture_id=202,
                business_date="2026-12-08",
                odds=2.10,
                p_conservative=0.50,
                p_hat=0.53,
            ),
        ),
        winning_fixture_ids=frozenset({102, 202}),
        entity_keys=("jc:102", "jc:202"),
    )
    access = Access(
        touched=frozenset({"jc:101", "jc:201", "jc:102", "jc:202"}),
        reserved=frozenset(),
        attempts={},
        origins=frozenset({"dev-manifest"}),
    )

    # Phase.SEALED MUST be blocked!
    with pytest.raises(PermissionError, match="sealed"):
        compare_companion_modes(
            [day1, day2], access, origin="dev-manifest", phase=Phase.SEALED
        )

    # Unregistered / untouched entity MUST be blocked by require_development!
    bad_access = Access(
        touched=frozenset({"jc:101"}),
        reserved=frozenset(),
        attempts={},
        origins=frozenset({"dev-manifest"}),
    )
    with pytest.raises(PermissionError):
        compare_companion_modes(
            [day1, day2], bad_access, origin="dev-manifest", phase=Phase.DEVELOPMENT
        )

    comp = compare_companion_modes(
        [day1, day2], access, origin="dev-manifest", phase=Phase.DEVELOPMENT
    )
    assert comp.strict.tickets_n == 1
    assert comp.strict.effective_independent_weeks == 1
    assert comp.strict.disjoint_leg_tickets_n == 1
    assert comp.bounded.tickets_n == 2
    assert comp.bounded.effective_independent_weeks == 2
    assert comp.bounded.disjoint_leg_tickets_n == 2
    assert comp.delta_tickets == 1
    assert comp.delta_effective_weeks == 1
    assert comp.bounded.after_tax_net_yuan > comp.strict.after_tax_net_yuan

    md = format_comparison_table(comp)
    assert "strict_dual_positive" in md
    assert "bounded_friction" in md
    assert "G4" in md
