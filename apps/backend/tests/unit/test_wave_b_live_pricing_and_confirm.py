"""Wave B tests: PricingKernel end-to-end wiring, PIT sentinels, auto-v2 & confirm."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from goalx_backend import cli, tasks
from goalx_backend.api import fixtures as api_fixtures
from goalx_backend.betting import auto_strategy as au
from goalx_backend.betting import probes
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import kernel_reads
from goalx_backend.data.corpus_duckdb import corpus_duckdb_path
from goalx_backend.data.quote_evidence import QuoteReads
from goalx_backend.data.research_ledger import Access
from goalx_backend.data.today import SelectionTriple, TodayFixtureView
from goalx_backend.evaluation import corpus_pricing_confirmation, live_pricing


def _access(mid: str, sid: str) -> Access:
    return Access(
        frozenset((f"jc:{mid}", f"sid:{sid}")),
        frozenset(),
        {},
        frozenset(),
        frozenset({(mid, sid)}),
    )


def _research_builders() -> live_pricing.ResearchViewBuilders[
    api_fixtures.ScoreMatrixLabView,
    api_fixtures.KernelWaterfallStep,
    api_fixtures.MultiMarketTimelinePoint,
    api_fixtures.TimelineAnchorEvent,
    api_fixtures.HalfNpxgCardView,
    api_fixtures.LineupPlayerView,
]:
    return live_pricing.ResearchViewBuilders(
        lab=api_fixtures.ScoreMatrixLabView,
        step=api_fixtures.KernelWaterfallStep,
        timeline=api_fixtures.MultiMarketTimelinePoint,
        anchor=api_fixtures.TimelineAnchorEvent,
        half_card=api_fixtures.HalfNpxgCardView,
        lineup=api_fixtures.LineupPlayerView,
    )


def _create_synthetic_duckdb(path: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(path))
    con.execute(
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
        CREATE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP,
            home VARCHAR, away VARCHAR, home_goals INT, away_goals INT
        );
        CREATE TABLE jc_sp_change_event (
            match_id VARCHAR, playtype VARCHAR, goal_line DOUBLE,
            published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ, source_order INT,
            odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
        );
        CREATE TABLE srct_half_stats (
            sid VARCHAR, period VARCHAR, has_xg BOOLEAN,
            home_npxg DOUBLE, away_npxg DOUBLE,
            home_red_minutes INT, away_red_minutes INT, fetched_at VARCHAR
        );
        CREATE TABLE srct_lineups_deep (
            sid VARCHAR, side VARCHAR, player_name VARCHAR,
            expected_value DOUBLE, is_starter BOOLEAN, fetched_at VARCHAR
        );
        CREATE TABLE srct_injuries_deep (
            sid VARCHAR, side VARCHAR, player_name VARCHAR,
            reason VARCHAR, fetched_at VARCHAR
        );
        CREATE TABLE prematch_weather_forecast (
            fixture_key VARCHAR, stadium_name VARCHAR, temperature_c DOUBLE,
            effective_precipitation_mm DOUBLE, effective_wind_gusts_kmh DOUBLE,
            roof_type VARCHAR, forecast_issued_at VARCHAR, is_prematch_safe BOOLEAN
        );
        """
    )
    return con


def _seed_non_big5_fixture(
    db: sqlite3.Connection,
    dcon: duckdb.DuckDBPyConnection,
    as_of: datetime,
    kickoff: datetime,
) -> int:
    comp_id = fx_store.upsert_competition(db, "J1")
    home_id = fx_store.upsert_team(db, "Urawa")
    away_id = fx_store.upsert_team(db, "Kashima")
    fx_id = fx_store.upsert_fixture(db, comp_id, kickoff.isoformat(), home_id, away_id)
    db.execute(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, status, method,
            confirmed_at, mapped_at
        ) VALUES (?, 'srct', '88001', 'linked', 'manual', ?, ?)
        """,
        (fx_id, as_of.isoformat(), as_of.isoformat()),
    )
    for sel, odd in (("h", 1.75), ("d", 3.55), ("a", 4.10)):
        db.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at
            ) VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?)
            """,
            (
                fx_id,
                sel,
                odd,
                as_of.isoformat(),
                as_of.isoformat(),
                as_of.isoformat(),
            ),
        )
    meta_hhad = json.dumps({"goal_line": -1.0})
    for sel, odd in (("h", 3.40), ("d", 3.50), ("a", 1.85)):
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
    t10 = as_of - timedelta(minutes=10)
    t5 = as_of - timedelta(minutes=5)
    t4h = as_of - timedelta(hours=4)
    dcon.execute(
        """
        INSERT INTO odds_change_event VALUES
        ('88001', 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
         1.65, 3.80, 5.10, NULL, NULL, NULL, '即'),
        ('88001', 'srct:1x2:545', '1x2', ?, ?, NULL, 1,
         1.68, 3.75, 4.95, NULL, NULL, NULL, '即')
        """,
        [t10, t10, t10, t10],
    )
    dcon.execute(
        """
        INSERT INTO market_quote VALUES
        ('88001', 'ah', '47', 'srct:ah:47', ?, ?, 'pre',
         0.75, 0.90, 0.95, 0.75, 0.92, 0.93, 2.5, 0.10, 0.10),
        ('88001', 'ou', '47', 'srct:ou:47', ?, ?, 'pre',
         2.5, 0.88, 0.97, 2.5, 0.90, 0.95, 4.5, 0.10, 0.10)
        """,
        [t5, t4h, t5, t4h],
    )
    dcon.execute(
        """
        INSERT INTO fixture_universe VALUES
        ('87900', 'J1', ?, 'Urawa', 'Other', 2, 0),
        ('88001', 'J1', ?, 'Urawa', 'Kashima', 3, 1)
        """,
        [datetime(2026, 12, 19, 19, 0), datetime(2026, 12, 27, 0, 0)],
    )
    dcon.execute(
        """
        INSERT INTO srct_half_stats VALUES
        ('87900', 'first_half', TRUE, 0.85, 0.30, 0, 0, ?),
        ('87900', 'second_half', TRUE, 1.15, 0.45, 0, 0, ?),
        ('88001', 'first_half', TRUE, 9.99, 9.99, 90, 0, ?)
        """,
        [
            (as_of - timedelta(days=2)).isoformat(),
            (as_of - timedelta(days=2)).isoformat(),
            (as_of - timedelta(minutes=1)).isoformat(),
        ],
    )
    dcon.execute(
        "INSERT INTO srct_lineups_deep VALUES "
        "('88001', 'home', 'Player A', 5000000.0, TRUE, ?)",
        [(as_of - timedelta(minutes=2)).isoformat()],
    )
    dcon.execute(
        "INSERT INTO prematch_weather_forecast VALUES "
        "(?, 'Saitama Stadium', 12.5, 3.0, 40.0, 'open', ?, TRUE)",
        [str(fx_id), (as_of - timedelta(minutes=30)).isoformat()],
    )
    return fx_id


def _make_today_row(fx_id: int, kickoff: datetime) -> TodayFixtureView:
    return TodayFixtureView(
        fixture_id=fx_id,
        match_code="周六001",
        business_date="2026-12-26",
        competition="J1",
        tier="tier2",
        home_team="Urawa",
        away_team="Kashima",
        kickoff_utc=kickoff.isoformat(),
        is_single=False,
        joined=True,
        jc_odds=SelectionTriple(h=1.75, d=3.55, a=4.10),
    )


def _make_research_view(
    fx_id: int, kickoff: datetime
) -> api_fixtures.FixtureResearchView:
    return api_fixtures.FixtureResearchView(
        fixture_id=fx_id,
        match_code="周六001",
        business_date="2026-12-26",
        competition="J1",
        tier="tier2",
        home_team="Urawa",
        away_team="Kashima",
        kickoff_utc=kickoff.isoformat(),
        is_single=False,
        joined=True,
        jc_odds=SelectionTriple(h=1.75, d=3.55, a=4.10),
    )


def test_ah_sign_negation_and_hk_water_conversion() -> None:
    """Source T +1.0 (home gives 1) -> kernel -1.0; HK water -> 1 + water."""
    assert kernel_reads.srct_ah_line_to_kernel(1.0) == -1.0
    assert kernel_reads.srct_ah_line_to_kernel(0.75) == -0.75
    assert kernel_reads.srct_ah_line_to_kernel(-0.5) == 0.5
    assert kernel_reads.srct_ah_line_to_kernel(0.0) == 0.0
    assert kernel_reads.hk_water_to_decimal(0.90) == pytest.approx(1.90)
    assert kernel_reads.hk_water_to_decimal(2.65) == pytest.approx(3.65)
    assert kernel_reads.hk_water_to_decimal(0.27) == pytest.approx(1.27)
    assert kernel_reads.hk_water_to_decimal(0.0) is None
    assert kernel_reads.hk_water_to_decimal(float("nan")) is None


def test_non_big5_live_pricing_research_and_pit_sentinels(
    db: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Non-Big-5 fixture gets kernel_lab, cross-line, half_npxg, & strict PIT."""
    as_of = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    kickoff = datetime(2026, 12, 26, 16, 0, tzinfo=UTC)
    future_ts = as_of + timedelta(seconds=1)
    dcon = _create_synthetic_duckdb(tmp_path / "test_corpus.duckdb")
    try:
        fx_id = _seed_non_big5_fixture(db, dcon, as_of, kickoff)
        row = _make_today_row(fx_id, kickoff)
        live_pricing.enrich_today_fixtures_with_kernel(db, dcon, [row], as_of=as_of)
        assert row.hhad_cross_line is not None
        assert row.hhad_cross_line.sharp_ah_line == -0.75
        assert row.hhad_cross_line.goal_line == -1.0
        # One legacy starter and a request timestamp prove neither condition.
        assert row.lineup_confirmed is False
        assert row.ev_interval is None  # No published official page or certified cell.
        assert row.valuations
        from goalx_backend.data.selection import Unpriced

        assert all(isinstance(v, Unpriced) for v in row.valuations)
        assert all(
            isinstance(v, Unpriced)
            and v.diagnostic_reference is not None
            and v.diagnostic_reference.scope == "diagnostic_only_never_actionable"
            and v.diagnostic_reference.blocking_reason_code
            == "missing_official_receipt"
            for v in row.valuations
        )
        assert len(row.trajectory_24h) >= 1

        view = _make_research_view(fx_id, kickoff)
        live_pricing.enrich_fixture_research_with_kernel(
            db, dcon, view, sid="88001", as_of=as_of, builders=_research_builders()
        )
        assert view.kernel_lab is not None
        assert view.kernel_lab.hhad_goal_line == -1.0
        assert view.kernel_lab.lam_home > view.kernel_lab.lam_away
        assert view.half_npxg_card.home_h1_npxg == pytest.approx(0.85)
        assert view.half_npxg_card.home_h2_npxg == pytest.approx(1.15)
        assert view.half_npxg_card.lineup_status == "pending_75m"
        assert view.half_npxg_card.weather_summary is None
        assert any(pt.pinnacle_prob is not None for pt in view.timeline)

        base_lab = view.kernel_lab.model_dump()
        base_hhad = row.hhad_cross_line.model_dump()
        base_tl = [pt.model_dump() for pt in view.timeline]

        # Future sentinels at as_of + 1s must remain invisible.
        dcon.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('88001', 'srct:1x2:177', '1x2', ?, ?, NULL, 99,
             9.90, 1.05, 12.0, NULL, NULL, NULL, '即')
            """,
            [future_ts, future_ts],
        )
        dcon.execute(
            "INSERT INTO srct_injuries_deep VALUES "
            "('88001', 'home', 'Future Injured', 'ACL', ?)",
            [future_ts.isoformat()],
        )
        row2 = _make_today_row(fx_id, kickoff)
        live_pricing.enrich_today_fixtures_with_kernel(db, dcon, [row2], as_of=as_of)
        assert row2.hhad_cross_line is not None
        assert row2.hhad_cross_line.model_dump() == base_hhad

        view2 = _make_research_view(fx_id, kickoff)
        live_pricing.enrich_fixture_research_with_kernel(
            db, dcon, view2, sid="88001", as_of=as_of, builders=_research_builders()
        )
        assert view2.kernel_lab is not None
        assert view2.kernel_lab.model_dump() == base_lab
        assert view2.half_npxg_card.injuries == []
        assert [pt.model_dump() for pt in view2.timeline] == base_tl
    finally:
        dcon.close()


def test_auto_v2_tax_cliff_dead_zone_and_adverse_guard(
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """auto-v2 blocks tax-cliff dead zone & adverse-selection stale traps."""
    run_at = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    pick = au.Pick(
        fixture_id=101,
        match_code="周六001",
        market_code="had",
        selection_code="h",
        goal_line=None,
        prob=0.55,
        odds=2.0,
        kickoff_utc="2026-12-26T16:00:00+00:00",
    )
    monkeypatch.setattr(au, "anchor_candidates", lambda _c, **_kw: ([pick], [], {}))
    placed: list[int] = []
    monkeypatch.setattr(
        au, "place_single", lambda *_a, **_kw: placed.append(1) or "placed"
    )
    # Simulate stake bypassing cap: ¥6000 × 2.0 = ¥12,000 -> dead zone.
    monkeypatch.setattr(probes.staking, "tax_free_stake_cap", lambda _o: 10000.0)
    params = probes.AutoV2Params(
        probes=(probes.ProbeSpec("calibration_probe", stake=6000.0, enabled=True),)
    )
    stats = probes._run_calibration_probe(
        db,
        anchor_label="12:00",
        business_date="2026-12-26",
        run_at=run_at,
        spec=params.probes[0],
        params=params,
        reads=None,
    )
    assert stats["tax_cliff_blocked"] == 1
    assert placed == []

    class _FakeStale:
        drift_selection = "h"
        drift = -0.04
        minutes_since_move = 25

    monkeypatch.setattr(
        probes.quote_evidence, "stale_line_signal", lambda *_a, **_kw: _FakeStale()
    )
    safe_params = probes.AutoV2Params(
        probes=(probes.ProbeSpec("calibration_probe", stake=2.0, enabled=True),)
    )
    dummy_duck = duckdb.connect(":memory:")
    try:
        reads = QuoteReads(db, dummy_duck, lambda _fid: "88001")
        stats2 = probes._run_calibration_probe(
            db,
            anchor_label="12:00",
            business_date="2026-12-26",
            run_at=run_at,
            spec=safe_params.probes[0],
            params=safe_params,
            reads=reads,
        )
    finally:
        dummy_duck.close()
    assert stats2["adverse_blocked"] == 1
    assert placed == []


def test_pricing_confirm_cli_and_salestop_pit_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pricing-confirm slices strictly at pre-SaleStop & writes JSON report."""
    corpus_root = tmp_path / "corpus"
    duck_path = corpus_duckdb_path(corpus_root)
    duck_path.parent.mkdir(parents=True, exist_ok=True)
    dcon = _create_synthetic_duckdb(duck_path)
    try:
        ko_bj = datetime(2025, 10, 4, 20, 0)
        pre_stop = datetime(2025, 10, 4, 10, 0, tzinfo=UTC)
        post_stop = datetime(2025, 10, 4, 15, 0, tzinfo=UTC)
        dcon.execute(
            "INSERT INTO fixture_universe VALUES ('99001', 'EPL', ?, 'H', 'A', 2, 0)",
            [ko_bj],
        )
        dcon.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('99001', 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
             1.80, 3.60, 4.50, NULL, NULL, NULL, '即'),
            ('99001', 'srct:1x2:177', '1x2', ?, ?, NULL, 9,
             9.99, 1.05, 9.99, NULL, NULL, NULL, '即')
            """,
            [pre_stop, pre_stop, post_stop, post_stop],
        )
        dcon.execute(
            """
            INSERT INTO jc_sp_change_event VALUES
            ('jc1', 'had', NULL, ?, ?, 1, 1.95, 3.50, 4.20),
            ('jc1', 'hhad', -1.0, ?, ?, 1, 3.60, 3.45, 1.85),
            ('jc1', 'had', NULL, ?, ?, 9, 9.99, 1.05, 9.99)
            """,
            [pre_stop, pre_stop, pre_stop, pre_stop, post_stop, post_stop],
        )
        report = corpus_pricing_confirmation.run_corpus_pricing_confirmation(
            dcon, jc_to_sid={"jc1": "99001"}, access=_access("jc1", "99001")
        )
    finally:
        dcon.close()

    assert report["matches_loaded"] == 1
    assert report["splits"]["2025"]["diagnostic_had"]["n"] == 1
    assert report["splits"]["2025"]["kernel_had"]["n"] == 0
    assert report["splits"]["2025"]["shin_1x2_had"]["n"] == 0
    assert report["splits"]["2025"]["kernel_hhad"]["n"] == 0  # no AH comparator
    assert report["splits"]["2025"]["sharp_ah_hhad"]["n"] == 0
    # Pre-stop home odds 1.80 wins 2-0 -> log_loss << 1.0 (post-stop 9.99 ignored).
    assert report["splits"]["2025"]["diagnostic_had"]["log_loss"] < 1.0
    assert report["splits"]["2025"]["pit_provenance"] == {
        "live_observed_pit": 1,
        "historical_published_cut": 0,
    }

    _assert_source_only_backfill(tmp_path)

    out_file = tmp_path / "reports" / "confirm.json"
    monkeypatch.setattr(
        tasks,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            corpus_root=corpus_root,
            research_db_path=tmp_path / "missing_research.db",
        ),
    )
    assert cli.main(["pricing-confirm", "--out", str(out_file), "--limit", "5"]) == 0
    assert out_file.is_file()
    assert "splits" in json.loads(out_file.read_text(encoding="utf-8"))


def _assert_source_only_backfill(tmp_path: Path) -> None:
    # Historical backfill match: published_at <= salestop < observed_at.
    hist_con = _create_synthetic_duckdb(tmp_path / "hist_confirm.duckdb")
    try:
        ko_hist = datetime(2021, 5, 1, 20, 0)
        pub_pre = datetime(2021, 5, 1, 10, 0, tzinfo=UTC)
        pub_post = datetime(2021, 5, 1, 15, 0, tzinfo=UTC)
        obs_backfill = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
        hist_con.execute(
            "INSERT INTO fixture_universe VALUES ('77001', 'EPL', ?, 'H', 'A', 1, 0)",
            [ko_hist],
        )
        hist_con.execute(
            """
            INSERT INTO odds_change_event VALUES
            ('77001', 'srct:1x2:177', '1x2', ?, ?, NULL, 1,
             1.90, 3.50, 4.10, NULL, NULL, NULL, '即'),
            ('77001', 'srct:1x2:177', '1x2', ?, ?, NULL, 9,
             9.99, 1.05, 9.99, NULL, NULL, NULL, '即')
            """,
            [pub_pre, obs_backfill, pub_post, obs_backfill],
        )
        hist_con.execute(
            """
            INSERT INTO jc_sp_change_event VALUES
            ('jch1', 'had', NULL, ?, ?, 1, 1.95, 3.40, 3.90),
            ('jch1', 'hhad', -1.0, ?, ?, 1, 3.50, 3.40, 1.85),
            ('jch1', 'had', NULL, ?, ?, 9, 9.99, 1.05, 9.99)
            """,
            [pub_pre, obs_backfill, pub_pre, obs_backfill, pub_post, obs_backfill],
        )
        strict = corpus_pricing_confirmation.run_corpus_pricing_confirmation(
            hist_con, jc_to_sid={"jch1": "77001"}, access=_access("jch1", "77001")
        )
        assert strict["matches_loaded"] == 0
        hist_report = corpus_pricing_confirmation.run_corpus_pricing_confirmation(
            hist_con,
            jc_to_sid={"jch1": "77001"},
            access=_access("jch1", "77001"),
            evidence_grade=kernel_reads.EvidenceGrade.SOURCE,
        )
        from goalx_backend.data import quote_evidence

        snap_batches = quote_evidence.srct_snapshot_rows_at_cutoffs(
            hist_con,
            [("77001", obs_backfill.isoformat())],
            max_age_seconds=3600.0,
        )
        assert len(snap_batches) == 1
        assert len(snap_batches[0]) == 3
    finally:
        hist_con.close()

    assert hist_report["splits"]["2016-2024"]["shin_1x2_had"]["n"] == 0
    assert hist_report["splits"]["2016-2024"]["diagnostic_had"]["n"] == 1
    assert hist_report["evidence_grade"] == "B_SOURCE_CLOCK_RESEARCH"
    assert hist_report["splits"]["2016-2024"]["kernel_hhad"]["n"] == 0
    assert hist_report["splits"]["2016-2024"]["diagnostic_had"]["log_loss"] < 1.0
    assert hist_report["splits"]["2016-2024"]["pit_provenance"] == {
        "live_observed_pit": 0,
        "historical_published_cut": 1,
    }
