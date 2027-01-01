"""Ex-Q3 and Ex-Q4, server-side versions, same-price and dependence counterexamples."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import approval, decision, store, tax_cliff, ticket
from goalx_backend.config import Settings
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app
from goalx_backend.modelling.calibrated import Estimate

AT = datetime(2026, 10, 17, 11, tzinfo=UTC)
STRESS = ticket.Costs(dependence_radius=0)
EMPTY = ticket.Exposure([])


def _item(conn, fid, at, odds=2.25, *, p=0.48):
    page = approval.menu_receipt(conn, at)
    assert page
    face = approval.official_face(conn, page, fid, at)
    assert face
    part = face.menu.markets["hhad"]
    part.prices["h"] = odds
    est = Estimate(p, 0.02, p - 0.02)
    v = Priced(
        status="priced",
        fixture_id=fid,
        market_code="hhad",
        selection_code="h",
        goal_line=-1,
        valuation_id=f"v-{fid}",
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
    proof = decision.saleable.DecisionEvidence(ms + 60000, ms, False, ms, ms, ms)
    return decision.Entry(v, face, proof)


@pytest.mark.usefixtures("official_page")
def test_ex_q3_joint_sign_single_haircut_exposure_and_fee(db):
    item = _item(db, 1, AT)
    assert isinstance(item.value, Priced)
    assert item.value.p_lower == pytest.approx(0.45)
    assert item.value.ev_lower == pytest.approx(0.0125)
    assert item.value.ev_point == pytest.approx(0.08)
    negative = [_item(db, i, AT, 2.10, p=0.50) for i in (1, 2)]
    quote = ticket.evaluate(negative, AT, 2, EMPTY, costs=STRESS)
    # Fixture 1 ("英超") + Fixture 2 ("西甲") -> cross-match base rho_stress = 0.03
    neg_sens = 0.50 * 0.02
    expected_neg_lower = 0.50 * 0.50 - 1.5 * math.sqrt(
        2 * neg_sens**2 + 2 * 0.03 * neg_sens**2
    )
    assert quote.p_lower == pytest.approx(expected_neg_lower)
    assert set(quote.reasons) == {"ev_lower_non_positive"}
    pair = [item, _item(db, 2, AT)]
    joint = ticket.evaluate(pair, AT, 2, EMPTY, costs=STRESS)
    pair_sens = 0.48 * 0.02
    expected_pair_lower = 0.48 * 0.48 - 1.5 * math.sqrt(
        2 * pair_sens**2 + 2 * 0.03 * pair_sens**2
    )
    assert not joint.reasons
    assert joint.p_lower == pytest.approx(expected_pair_lower)
    assert joint.p_lower > 0.45**2
    assert joint.after_tax_lower == pytest.approx(
        joint.p_lower * joint.cliff.base_ticket_prize / 2 - 1
    )
    default_joint = ticket.evaluate(pair, AT, 2, EMPTY)
    assert not default_joint.reasons
    assert default_joint.p_lower == pytest.approx(expected_pair_lower)
    for costs in (
        replace(STRESS, fee_yuan=0.15),
        replace(STRESS, dependence_radius=0.015),
    ):
        assert (
            "after_tax_ev_non_positive"
            in ticket.evaluate(pair, AT, 2, EMPTY, costs=costs).reasons
        )
    open_bet = tax_cliff.OpenLiveTaxBet(
        99, "2026-10-17", 100, 9999, (tax_cliff.TaxLegRef(3, "had", "h"),)
    )
    exposed = ticket.evaluate(pair, AT, 2, ticket.Exposure([open_bet]), costs=STRESS)
    assert exposed.cliff.estimated_tax > 0
    assert "tax_exposure_blocked" in exposed.reasons
    shared = replace(open_bet, legs=(tax_cliff.TaxLegRef(1, "had", "h"),))
    assert (
        "existing_fixture_exposure"
        in ticket.evaluate(pair, AT, 2, ticket.Exposure([shared])).reasons
    )
    assert (
        "stale_valuation"
        in ticket.evaluate(pair, AT + timedelta(seconds=1), 2, EMPTY).reasons
    )
    with pytest.raises(ValueError, match="invalid_ticket"):
        ticket.evaluate([], AT, 0, EMPTY)


@pytest.mark.usefixtures("official_page")
def test_server_reloads_legs_and_ignores_client_estimates(tmp_path, monkeypatch):
    path = tmp_path / "server.sqlite"
    conn = connect(path)
    migrate(conn)
    a, b = [_item(conn, i, AT) for i in (1, 2)]
    assert isinstance(a.value, Priced)
    assert isinstance(b.value, Priced)
    refs = [v.ref().model_dump(mode="json") for v in (a.value, b.value)]

    def book(conn, at, ids=None):
        return {
            (i, "hhad", "h"): _item(conn, i, at)
            for i in (1, 2)
            if ids is None or i in ids
        }

    monkeypatch.setattr(decision, "read_book", book)
    monkeypatch.setattr(ticket, "decision_costs", lambda: STRESS)
    monkeypatch.setattr(store, "bankroll_balance", lambda _: 50000)
    settings = Settings(
        db_path=path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    conn.close()
    with TestClient(create_app(settings=settings)) as client:
        url = "/api/v1/bets/companion-legs"
        kelly = "/api/v1/portfolio-kelly/recommend"
        ok = client.post(url, json={"primary": refs[0], "stake": 2})
        assert ok.status_code == 200, ok.text
        result = ok.json()
        assert result["primary"]["p_lower"] == pytest.approx(0.45)
        assert len(result["candidates"]) == 1
        for invalid in ({"p_conservative": 0.90}, {"odds": 999.0}):
            assert (
                client.post(url, json={"primary": refs[0] | invalid}).status_code == 422
            )
        assert (
            client.post(
                url, json={"primary": refs[0] | {"quoted_odds": 99}}
            ).status_code
            == 409
        )
        draft = {"ticket_id": "t1", "legs": refs}
        quoted = client.post("/api/v1/bets/ticket-valuation", json=draft | {"stake": 2})
        assert quoted.status_code == 200, quoted.text
        assert quoted.json() == result["candidates"][0]["joint"]
        req = {"tickets": [draft]}
        allocation = client.post(kelly, json=req)
        assert allocation.status_code == 200, allocation.text
        alloc = allocation.json()["allocations"][0]
        pair_sens = 0.48 * 0.02
        expected_pair_lower = 0.48 * 0.48 - 1.5 * math.sqrt(
            2 * pair_sens**2 + 2 * 0.03 * pair_sens**2
        )
        assert alloc["p_conservative"] == pytest.approx(expected_pair_lower, abs=1e-4)
        assert alloc["baker_mchale_shrink"] == 1
        assert alloc["recommended_stake"] > 0
        assert alloc["recommended_stake"] % 2 == 0
        assert client.post(kelly, json=req | {"bankroll": 1e9}).status_code == 422
        bad = {"ticket_id": "t2", "legs": [refs[0] | {"valuation_id": "old"}]}
        assert client.post(kelly, json={"tickets": [bad]}).status_code == 409
        assert client.post(kelly, json={"tickets": [draft, draft]}).status_code == 409
        one = client.post(kelly, json={"tickets": [draft | {"legs": refs[:1]}]})
        assert one.json()["allocations"][0]["p_conservative"] == pytest.approx(0.45)


@pytest.mark.usefixtures("official_page")
def test_development_replay_locks_before_grading_and_drops_bad_companion(db):
    from goalx_backend.evaluation.cash_replay import lock
    from goalx_backend.settlement import ResultFacts

    first = _item(db, 1, AT, 2.0, p=0.545)
    second = _item(db, 2, AT, 2.0, p=0.8777 / 2 + 0.03)
    assert first.value.ev_lower == pytest.approx(0.03)
    assert second.value.ev_lower == pytest.approx(-0.1223)
    assert pytest.approx(-0.095969) == 1.03 * 0.8777 - 1
    with pytest.raises(ValueError, match="ev_lower_non_positive"):
        lock("bad", [first, second], AT, 2, EMPTY, STRESS)
    order = lock("x", [first, _item(db, 2, AT)], AT, 2, EMPTY, STRESS)
    win = ResultFacts(home_goals=2, away_goals=0)
    void = replace(win, void=True)
    with pytest.raises(ValueError, match="unresolved"):
        order.grade({1: win}, AT.date(), "r1")
    hit = order.grade({1: win, 2: void}, AT.date(), "r2")
    assert hit.prize == 4.0
    assert hit.exposure.tax_group == "jc:2026-10-17"
    assert order.grade({1: void, 2: void}, AT.date(), "r3").refund


@pytest.mark.usefixtures("official_page")
def test_submission_rechecks_reference_age_after_revalue(db, monkeypatch):
    from goalx_backend.models import LegInput

    active = datetime.now(UTC)
    e = _item(db, 1, active)
    expiry = active + timedelta(minutes=30, milliseconds=1)
    monkeypatch.setattr(
        decision, "read_book", lambda *args, **kw: {(1, "hhad", "h"): e}
    )
    leg = LegInput(
        fixture_id=1,
        market_code="hhad",
        selection_code="h",
        goal_line=-1,
        valuation_id="v-1",
        locked_odds=2.25,
    )
    checked = approval.revalue(db, [leg], 2, active)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return expiry

    monkeypatch.setattr(approval, "datetime", Later)
    fresh = _item(db, 1, expiry)
    monkeypatch.setattr(approval, "official_face", lambda *args: fresh.face)
    with pytest.raises(approval.RepriceRequired, match="reference_stale"):
        approval.check_menu(db, checked)
