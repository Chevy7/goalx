"""Ticket 04 (G5 = Option A): DiagnosticMarketReference vs executable valuation."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from goalx_backend.betting import decision, saleable, ticket
from goalx_backend.config import Settings
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import (
    CanonicalSelectionValuation,
    LegRef,
    Unpriced,
)
from goalx_backend.data.today import SelectionTriple, TodayFixtureView
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import live_pricing
from goalx_backend.main import create_app

AT = datetime(2026, 10, 17, 11, tzinfo=UTC)


def test_diagnostic_market_reference_model_and_discriminated_union() -> None:
    from goalx_backend.data.selection import DiagnosticMarketReference

    ref = DiagnosticMarketReference(
        consensus_prob_point=0.5123,
        raw_price_delta_pct=0.0246,
        anchor_book_count=2,
        blocking_reason_code="calibration_missing",
    )
    assert ref.scope == "diagnostic_only_never_actionable"
    assert ref.consensus_prob_point == pytest.approx(0.5123)
    assert ref.raw_price_delta_pct == pytest.approx(0.0246)
    assert ref.anchor_book_count == 2
    assert ref.blocking_reason_code == "calibration_missing"

    with pytest.raises(ValidationError):
        ref.blocking_reason_code = "mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        DiagnosticMarketReference.model_validate(
            {
                "blocking_reason_code": "calibration_missing",
                "extra_field": 1,
            }
        )
    with pytest.raises(ValidationError):
        DiagnosticMarketReference(
            consensus_prob_point=1.0, blocking_reason_code="calibration_missing"
        )
    with pytest.raises(ValidationError):
        DiagnosticMarketReference(
            consensus_prob_point=0.0, blocking_reason_code="calibration_missing"
        )
    with pytest.raises(ValidationError):
        DiagnosticMarketReference(
            consensus_prob_point=float("nan"),
            blocking_reason_code="calibration_missing",
        )
    with pytest.raises(ValidationError):
        DiagnosticMarketReference(anchor_book_count=-1, blocking_reason_code="x")
    with pytest.raises(ValidationError):
        DiagnosticMarketReference(blocking_reason_code="")

    common = dict(  # noqa: C408
        fixture_id=1,
        market_code="had",
        selection_code="h",
        goal_line=None,
        valuation_id="v1",
        quote_version="q1",
        calibration_version=None,
        policy_version=saleable.STRICT.version,
        evidence_grade=EvidenceGrade.STRICT,
        model_version="m1-joint-v1",
        data_version="d1",
        decision_cutoff_utc=AT,
        quote_published_at_utc=AT,
        local_received_at_utc=AT,
        quote_confirmed_at_utc=AT,
        reference_anchor_at_utc=AT,
        effective_salestop_utc=AT + timedelta(hours=1),
        reasons=("calibration_missing",),
    )
    unpriced = Unpriced.model_validate(
        {**common, "status": "unpriced", "diagnostic_reference": ref}
    )
    assert unpriced.diagnostic_reference == ref

    with pytest.raises(ValidationError):
        CanonicalSelectionValuation.model_validate(
            {
                **common,
                "status": "priced",
                "calibration_version": "cal-v1",
                "quoted_odds": 2.0,
                "p_hat": 0.52,
                "sigma_p": 0.02,
                "p_feasible_min": 0.50,
                "p_lower": 0.49,
                "ev_point": 0.04,
                "ev_lower": -0.02,
                "ev_upper": 0.10,
                "single_eligible": True,
                "parlay_eligible": True,
                "diagnostic_reference": ref,
            }
        )


def _sharp_pages(fid: int, at: datetime, kickoff: datetime) -> decision.Pages:
    target = supply.Target(
        fid=fid,
        sid="88001",
        confirmed_at=at - timedelta(hours=2),
        kickoff=kickoff,
        cutoff=at,
        teams=("h1", "a1", "EPL"),
    )
    common = dict(  # noqa: C408
        requested=at - timedelta(seconds=10),
        received=at - timedelta(seconds=5),
        published=at - timedelta(seconds=10),
        digest="a" * 64,
        ref="raw://test",
    )
    return {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            prices=(
                supply.Price(
                    bookmaker="srct:1x2:177",
                    values=(1.90, 3.60, 4.20),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:545",
                    values=(1.92, 3.55, 4.15),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
        "ah": supply.Page(
            target=target,
            market="ah",
            prices=(
                supply.Price(
                    bookmaker="srct:ah:47",
                    values=(0.5, 0.90, 0.95),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:3",
                    values=(0.5, 0.91, 0.94),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
        "ou": supply.Page(
            target=target,
            market="ou",
            prices=(
                supply.Price(
                    bookmaker="srct:ou:47",
                    values=(2.5, 0.88, 0.97),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
    }


def _seed_official_face(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.backend.tests.fixtures import decision_pages

    monkeypatch.setattr(supply, "menu_receipt", decision_pages.receipt)
    monkeypatch.setattr(decision, "official_face", decision_pages.face)


@pytest.mark.usefixtures("official_page")
def test_read_book_populates_diagnostic_reference_and_execution_rejects_unpriced(
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_official_face(monkeypatch)
    kickoff = (AT + timedelta(days=1)).replace(hour=12)
    pages = _sharp_pages(1, AT, kickoff)
    monkeypatch.setattr(supply, "latest", lambda _c, ids: dict.fromkeys(ids, pages))

    book = decision.read_book(db, AT, [1])
    entry = book[(1, "had", "h")]
    assert isinstance(entry.value, Unpriced)
    assert entry.value.diagnostic_reference is not None
    diag = entry.value.diagnostic_reference
    assert diag.scope == "diagnostic_only_never_actionable"
    assert diag.blocking_reason_code == "calibration_missing"
    assert diag.anchor_book_count == 2  # pinnacle (177/47) + crown (545/3)
    assert diag.consensus_prob_point is not None
    assert 0.0 < diag.consensus_prob_point < 1.0
    assert entry.face.menu.markets["had"].prices["h"] > 1.0
    assert diag.raw_price_delta_pct == pytest.approx(
        round(
            diag.consensus_prob_point * entry.face.menu.markets["had"].prices["h"]
            - 1.0,
            6,
        )
    )

    # Unpriced with diagnostic_reference must remain strictly rejected everywhere.
    ref = LegRef(
        fixture_id=1,
        market_code="had",
        selection_code="h",
        goal_line=None,
        valuation_id=entry.value.valuation_id,
        quoted_odds=entry.face.menu.markets["had"].prices["h"],
    )
    assert decision.resolve(book, ref) is None
    with pytest.raises(ValueError, match="valuation_unavailable"):
        ticket.evaluate([entry], AT, 2, ticket.Exposure([]))


@pytest.mark.usefixtures("official_page")
def test_api_bets_endpoints_reject_unpriced_with_diagnostic_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "server.sqlite"
    conn = connect(path)
    migrate(conn)
    kickoff = (AT + timedelta(days=1)).replace(hour=12)
    pages = _sharp_pages(1, AT, kickoff)
    monkeypatch.setattr(supply, "latest", lambda _c, ids: dict.fromkeys(ids, pages))
    _seed_official_face(monkeypatch)
    book = decision.read_book(conn, AT, [1])
    entry = book[(1, "had", "h")]
    assert isinstance(entry.value, Unpriced)
    assert entry.value.diagnostic_reference is not None
    ref_payload = {
        "fixture_id": 1,
        "market_code": "had",
        "selection_code": "h",
        "goal_line": None,
        "valuation_id": entry.value.valuation_id,
        "quoted_odds": entry.face.menu.markets["had"].prices["h"],
    }
    conn.close()

    settings = Settings(
        db_path=path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings=settings)) as client:
        monkeypatch.setattr(decision, "read_book", lambda *_a, **_kw: book)
        draft = {"ticket_id": "t-diag", "legs": [ref_payload]}
        assert (
            client.post(
                "/api/v1/bets/ticket-valuation", json=draft | {"stake": 2}
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/portfolio-kelly/recommend", json={"tickets": [draft]}
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/bets/companion-legs", json={"primary": ref_payload}
            ).status_code
            == 409
        )


def test_live_pricing_removes_dead_weather_residual_heuristic() -> None:
    for symbol in (
        "_WEATHER_RAIN_TAU_DELTA",
        "_WEATHER_WIND_TAU_DELTA",
        "_residual_from_deep_context",
        "FundamentalResidualInput",
    ):
        assert not hasattr(live_pricing, symbol), f"Dead symbol leaked: {symbol}"


def _seed_fallback_fixture_and_duckdb(
    db: sqlite3.Connection,
    duck_path: Path,
    as_of: datetime,
    kickoff: datetime,
) -> tuple[int, duckdb.DuckDBPyConnection]:
    comp_id = fx_store.upsert_competition(db, "J1")
    home_id = fx_store.upsert_team(db, "Urawa")
    away_id = fx_store.upsert_team(db, "Kashima")
    fx_id = fx_store.upsert_fixture(db, comp_id, kickoff.isoformat(), home_id, away_id)
    db.execute(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, status, method,
            confirmed_at, mapped_at
        ) VALUES (?, 'srct', '88002', 'linked', 'manual', ?, ?)
        """,
        (fx_id, as_of.isoformat(), as_of.isoformat()),
    )
    for sel, odd in (("h", 1.85), ("d", 3.50), ("a", 3.90)):
        db.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at
            ) VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?)
            """,
            (fx_id, sel, odd, as_of.isoformat(), as_of.isoformat(), as_of.isoformat()),
        )
    meta_hhad = json.dumps({"goal_line": -1.0})
    for sel, odd in (("h", 3.45), ("d", 3.45), ("a", 1.85)):
        db.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at, meta
            ) VALUES (?, 'hhad', ?, 'sporttery', ?, ?, ?, ?, ?)
            """,
            (
                fx_id,
                sel,
                odd,
                as_of.isoformat(),
                as_of.isoformat(),
                as_of.isoformat(),
                meta_hhad,
            ),
        )
    db.commit()
    dcon = duckdb.connect(str(duck_path))
    dcon.execute(
        """
        CREATE TABLE odds_change_event (
            sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
            published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,
            kickoff TIMESTAMPTZ, source_order INT,
            odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,
            line DOUBLE, home_water DOUBLE, away_water DOUBLE, status VARCHAR,
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
        );
        CREATE TABLE market_quote (
            sid VARCHAR, market VARCHAR, cid VARCHAR, bookmaker_id VARCHAR,
            observed_at TIMESTAMPTZ, open_at TIMESTAMPTZ, latest_phase VARCHAR,
            open_line DOUBLE, open_home_water DOUBLE, open_away_water DOUBLE,
            latest_line DOUBLE, latest_home_water DOUBLE, latest_away_water DOUBLE,
            close_line DOUBLE, close_home_water DOUBLE, close_away_water DOUBLE,
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
        );
        """
    )
    t10 = as_of - timedelta(minutes=10)
    dcon.execute(
        """
        INSERT INTO odds_change_event VALUES
        ('88002', 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
         1.80, 3.60, 4.40, NULL, NULL, NULL, '即'),
        ('88002', 'srct:1x2:545', '1x2', ?, ?, NULL, 1,
         1.82, 3.55, 4.35, NULL, NULL, NULL, '即')
        """,
        [t10, t10, t10, t10],
    )
    return fx_id, dcon


def _make_diag_row(fx_id: int, kickoff: datetime) -> TodayFixtureView:
    return TodayFixtureView(
        fixture_id=fx_id,
        match_code="周六002",
        business_date="2026-12-26",
        competition="J1",
        tier="tier2",
        home_team="Urawa",
        away_team="Kashima",
        kickoff_utc=kickoff.isoformat(),
        is_single=False,
        joined=True,
        jc_odds=SelectionTriple(h=1.85, d=3.50, a=3.90),
    )


def test_live_pricing_fallback_populates_diagnostic_reference_only_on_unpriced(
    db: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    as_of = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    kickoff = datetime(2026, 12, 26, 16, 0, tzinfo=UTC)
    fx_id, dcon = _seed_fallback_fixture_and_duckdb(
        db, tmp_path / "diag.duckdb", as_of, kickoff
    )
    try:
        row = _make_diag_row(fx_id, kickoff)
        live_pricing.enrich_today_fixtures_with_kernel(db, dcon, [row], as_of=as_of)

        # Executable signal fields MUST remain absent without a certified valuation.
        assert row.ev is None
        assert row.ev_interval is None
        assert row.valuations
        assert all(isinstance(v, Unpriced) for v in row.valuations)
        assert not any(
            isinstance(v, CanonicalSelectionValuation) for v in row.valuations
        )

        had_h = next(
            v
            for v in row.valuations
            if v.market_code == "had" and v.selection_code == "h"
        )
        assert isinstance(had_h, Unpriced)
        assert had_h.diagnostic_reference is not None
        assert had_h.diagnostic_reference.scope == "diagnostic_only_never_actionable"
        assert (
            had_h.diagnostic_reference.blocking_reason_code
            == "missing_official_receipt"
        )
        assert had_h.diagnostic_reference.anchor_book_count == 2
        assert had_h.diagnostic_reference.consensus_prob_point is not None
        assert had_h.diagnostic_reference.raw_price_delta_pct == pytest.approx(
            round(had_h.diagnostic_reference.consensus_prob_point * 1.85 - 1.0, 6)
        )

        # Existing Unpriced with diagnostic_reference=None gets backfilled too.
        bare_unpriced = had_h.model_copy(
            update={"diagnostic_reference": None, "reasons": ("missing_reference",)}
        )
        row2 = _make_diag_row(fx_id, kickoff)
        dummy_entry = decision.Entry(
            bare_unpriced,
            None,  # type: ignore[arg-type]
            saleable.DecisionEvidence(0, None, None, 0, 0, None),
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                decision,
                "read_book",
                lambda *_a, **_kw: {(fx_id, "had", "h"): dummy_entry},
            )
            live_pricing.enrich_today_fixtures_with_kernel(
                db, dcon, [row2], as_of=as_of
            )
        assert len(row2.valuations) >= 1
        backfilled = next(
            v
            for v in row2.valuations
            if v.market_code == "had" and v.selection_code == "h"
        )
        assert isinstance(backfilled, Unpriced)
        assert backfilled.diagnostic_reference is not None
        assert backfilled.diagnostic_reference.blocking_reason_code == (
            "missing_reference"
        )
        assert backfilled.diagnostic_reference.consensus_prob_point is not None
        assert backfilled.diagnostic_reference.anchor_book_count == 2
        assert row2.ev is None
        assert row2.ev_interval is None
    finally:
        dcon.close()
