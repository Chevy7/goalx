"""Ticket 02 (Ex-V4-2): DuckDB pool, pruning, single-pass kernel, cache & slimming."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import polars as pl

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_silver


def _write_fixture_parquet(
    store: CorpusStore,
    season: str,
    match_ids: list[int],
    filename: str = "part-0.parquet",
) -> Path:
    ds_dir = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    part_dir = ds_dir / f"season={season}"
    part_dir.mkdir(parents=True, exist_ok=True)
    path = part_dir / filename
    pl.DataFrame(
        {"match_id": match_ids, "home_goals": [1] * len(match_ids)}
    ).write_parquet(path)
    return path


def test_empty_corpus_returns_none_without_creating_tmp(tmp_path: Path) -> None:
    corpus_root = tmp_path / "empty_corpus"
    corpus_root.mkdir()
    settings = Settings(
        _env_file=None, db_path=tmp_path / "ref.sqlite", corpus_root=corpus_root
    )
    with corpus_duckdb.reader(settings) as con:
        assert con is None
    assert not (corpus_root / "tmp").exists()


def test_reader_pool_reuses_connection_and_cleans_temp_tables(tmp_path: Path) -> None:
    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    _write_fixture_parquet(store, "2025-2026", [1, 2])
    settings = Settings(
        _env_file=None, db_path=tmp_path / "ref.sqlite", corpus_root=corpus_root
    )
    corpus_duckdb.reset_reader_pool()
    try:
        with corpus_duckdb.reader(settings) as con1:
            assert con1 is not None
            con1_id = id(con1)
            con1.execute("CREATE TEMP TABLE temp_leak AS SELECT 42 AS v")
            assert con1.execute("SELECT count(*) FROM fixture_universe").fetchone() == (
                2,
            )

        with corpus_duckdb.reader(settings) as con2:
            assert con2 is not None
            assert id(con2) == con1_id
            # Temp table from previous checkout must have been cleaned up on checkin.
            temp_tables = con2.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'temp' AND table_schema = 'main'"
            ).fetchall()
            assert temp_tables == []
    finally:
        corpus_duckdb.reset_reader_pool()


def test_reader_pool_refreshes_views_when_generation_changes(tmp_path: Path) -> None:
    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    _write_fixture_parquet(store, "2025-2026", [1, 2], filename="part-0.parquet")
    settings = Settings(
        _env_file=None, db_path=tmp_path / "ref.sqlite", corpus_root=corpus_root
    )
    corpus_duckdb.reset_reader_pool()
    try:
        with corpus_duckdb.reader(settings) as con1:
            assert con1 is not None
            assert con1.execute("SELECT count(*) FROM fixture_universe").fetchone() == (
                2,
            )
        fp1 = corpus_duckdb.corpus_fs_generation(corpus_root)

        # Ensure mtime_ns advances on coarse filesystems.
        time.sleep(0.01)
        _write_fixture_parquet(store, "2026-2027", [3, 4, 5], filename="part-1.parquet")
        fp2 = corpus_duckdb.corpus_fs_generation(corpus_root)
        assert fp2 != fp1

        with corpus_duckdb.reader(settings) as con2:
            assert con2 is not None
            assert con2.execute("SELECT count(*) FROM fixture_universe").fetchone() == (
                5,
            )
    finally:
        corpus_duckdb.reset_reader_pool()


def test_reader_pool_thread_safety_and_attach_sqlite_unpooled(tmp_path: Path) -> None:
    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    _write_fixture_parquet(store, "2025-2026", [10, 20, 30])
    db_path = tmp_path / "ref.sqlite"
    settings = Settings(_env_file=None, db_path=db_path, corpus_root=corpus_root)
    corpus_duckdb.reset_reader_pool()
    barrier = threading.Barrier(6)

    def worker(_idx: int) -> int:
        barrier.wait(timeout=5)
        with corpus_duckdb.reader(settings) as con:
            assert con is not None
            row = con.execute("SELECT count(*) FROM fixture_universe").fetchone()
            assert row is not None
            return int(row[0])

    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(worker, range(6)))
        assert results == [3] * 6

        with corpus_duckdb.reader(settings, attach_sqlite=True) as attached:
            assert attached is not None
            attached_id = id(attached)
        with corpus_duckdb.reader(settings) as pooled:
            assert pooled is not None
            assert id(pooled) != attached_id
    finally:
        corpus_duckdb.reset_reader_pool()


def test_candidate_seasons_excludes_unknown_by_default_for_valid_kickoffs() -> None:
    from goalx_backend.data import quote_evidence

    seasons = quote_evidence.candidate_seasons_for_kickoffs(
        ["2026-12-27T12:00:00+00:00"], as_of_iso="2026-12-27T08:00:00+00:00"
    )
    assert "_unknown" not in seasons
    assert "2026-27" in seasons

    # Explicit opt-in includes _unknown.
    full = quote_evidence.candidate_seasons_for_kickoffs(
        ["2026-12-27T12:00:00+00:00"],
        as_of_iso="2026-12-27T08:00:00+00:00",
        include_unknown=True,
    )
    assert "_unknown" in full

    # Missing/unparseable kickoff automatically falls back to include _unknown.
    bad = quote_evidence.candidate_seasons_for_kickoffs(
        ["not-a-timestamp"], as_of_iso="2026-12-27T08:00:00+00:00"
    )
    assert "_unknown" in bad

    empty = quote_evidence.candidate_seasons_for_kickoffs([])
    assert empty == ["_unknown"]


def test_polymarket_shadow_rows_pushes_fixture_and_market_ids() -> None:
    import duckdb

    from goalx_backend.data.ingest import polymarket as pm

    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TABLE polymarket_markets (
                market_id VARCHAR, fixture_id INT, outcome VARCHAR, title VARCHAR,
                rules_hash VARCHAR, contract_semantics VARCHAR,
                postponement_clause VARCHAR, fee_bps DOUBLE, observed_at VARCHAR
            );
            CREATE TABLE polymarket_orderbooks (
                market_id VARCHAR, observed_at VARCHAR,
                bids_json VARCHAR, asks_json VARCHAR
            );
            INSERT INTO polymarket_markets VALUES
                ('m1', 101, 'h', 'F1 H', 'r1', '90m_3way', NULL, 0,
                 '2026-12-27T08:00:00Z'),
                ('m2', 102, 'h', 'F2 H', 'r2', '90m_3way', NULL, 0,
                 '2026-12-27T08:00:00Z'),
                ('m3', 103, 'h', 'F3 H', 'r3', '90m_3way', NULL, 0,
                 '2026-12-27T08:00:00Z');
            INSERT INTO polymarket_orderbooks VALUES
                ('m1', '2026-12-27T08:00:00Z',
                 '[{"price":0.5,"size_usdc":100}]',
                 '[{"price":0.52,"size_usdc":100}]'),
                ('m2', '2026-12-27T08:00:00Z',
                 '[{"price":0.4,"size_usdc":100}]',
                 '[{"price":0.42,"size_usdc":100}]'),
                ('m3', '2026-12-27T08:00:00Z',
                 '[{"price":0.6,"size_usdc":100}]',
                 '[{"price":0.62,"size_usdc":100}]');
            """
        )
        rows = pm.read_polymarket_shadow_rows(
            con, fixture_ids=[101, 103], as_of="2026-12-27T09:00:00Z"
        )
        assert {r["market_id"] for r in rows} == {"m1", "m3"}
        assert all(r["bids"] and r["asks"] for r in rows)

        # Empty fixture_ids returns [] immediately without matching all rows.
        assert pm.read_polymarket_shadow_rows(con, fixture_ids=[]) == []
    finally:
        con.close()


def _make_fake_selection(
    fixture_id: int,
    market: str,
    code: str,
    *,
    priced: bool = False,
    goal_line: float | None = None,
    ev_lower: float = 0.02,
    reason: str = "calibration_missing",
):
    from datetime import UTC, datetime

    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.data.selection import CanonicalSelectionValuation, Unpriced

    now = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
    common = {
        "fixture_id": fixture_id,
        "market_code": market,
        "selection_code": code,
        "goal_line": goal_line,
        "valuation_id": f"vid-{market}-{code}",
        "quote_version": "qv",
        "calibration_version": "cv" if priced else None,
        "policy_version": "pv",
        "model_version": "m1-joint-v1",
        "data_version": "dv",
        "evidence_grade": EvidenceGrade.STRICT,
        "decision_cutoff_utc": now,
        "quote_published_at_utc": now,
        "local_received_at_utc": now,
        "quote_confirmed_at_utc": now,
        "reference_anchor_at_utc": now,
        "effective_salestop_utc": now,
    }
    if priced:
        return CanonicalSelectionValuation.model_validate(
            {
                **common,
                "status": "priced",
                "quoted_odds": 2.0,
                "p_hat": 0.54,
                "sigma_p": 0.015,
                "p_feasible_min": 0.51,
                "p_lower": 0.51,
                "ev_point": 0.08,
                "ev_lower": ev_lower,
                "ev_upper": 0.14,
                "single_eligible": True,
                "parlay_eligible": True,
                "reasons": (),
            }
        )
    return Unpriced.model_validate(
        {
            **common,
            "status": "unpriced",
            "reasons": (reason,),
        }
    )


def _seed_54_selections(fixture_id: int, *, price_one_ttg: bool = False):
    vals = []
    for c in ("h", "d", "a"):
        vals.append(
            _make_fake_selection(fixture_id, "had", c, reason="calibration_missing")
        )
        vals.append(
            _make_fake_selection(
                fixture_id, "hhad", c, goal_line=-1.0, reason="calibration_missing"
            )
        )
    for i in range(8):
        if price_one_ttg and i == 2:
            vals.append(
                _make_fake_selection(
                    fixture_id, "ttg", f"s{i}", priced=True, ev_lower=0.045
                )
            )
        else:
            vals.append(
                _make_fake_selection(
                    fixture_id, "ttg", f"s{i}", reason="calibration_missing"
                )
            )
    for i in range(31):
        vals.append(
            _make_fake_selection(
                fixture_id, "crs", f"c{i}", reason="crs_unidentifiable"
            )
        )
    for i in range(9):
        vals.append(
            _make_fake_selection(
                fixture_id, "hafu", f"f{i}", reason="hafu_no_ht_anchor"
            )
        )
    assert len(vals) == 54
    return vals


def test_single_flight_live_cache_coalesces_concurrent_misses() -> None:
    from goalx_backend.data import today

    today.reset_live_today_cache()
    calls = 0
    calls_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def builder():
        nonlocal calls
        with calls_lock:
            calls += 1
        entered.set()
        release.wait(timeout=5)
        return [
            today.TodayFixtureView(
                fixture_id=1,
                match_code="周日001",
                business_date="2026-12-27",
                competition="英超",
                tier="tier1",
                home_team="Home",
                away_team="Away",
                kickoff_utc="2026-12-27T15:00:00+00:00",
                joined=True,
                jc_odds=today.SelectionTriple(h=2.0, d=3.2, a=3.5),
            )
        ]

    key = today.LiveTodayCacheKey(
        namespace="ns",
        target_date="2026-12-27",
        days=1,
        window="day",
        normalized_leagues=(),
        include_all_markets=False,
        sporttery_snapshot_wm="os:1",
        srct_shift_wm="ss:1",
        corpus_pub_gen="bp:1|fs1",
        identity_confirm_wm="sml:1",
        valuation_artifact_ver="v1",
    )

    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [
                ex.submit(today.cached_live_today_rows, key, builder) for _ in range(4)
            ]
            assert entered.wait(timeout=5)
            time.sleep(0.05)
            release.set()
            results = [f.result(timeout=5) for f in futs]
        assert calls == 1
        assert all(len(r) == 1 and r[0].fixture_id == 1 for r in results)
        # Returned copies must be isolated from the cached snapshot.
        results[0][0].home_team = "MUTATED"
        fresh = today.cached_live_today_rows(key, builder)
        assert fresh[0].home_team == "Home"
    finally:
        today.reset_live_today_cache()


def test_today_api_cache_parity_invalidation_pit_bypass_and_slimming(  # noqa: PLR0915
    tmp_path: Path, monkeypatch
) -> None:
    from datetime import UTC, datetime

    from fastapi.testclient import TestClient

    from goalx_backend.api import fixtures as api_fixtures
    from goalx_backend.data import corpus_store as cs_mod
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import today
    from goalx_backend.db import connect, connect_research, migrate, migrate_research
    from goalx_backend.main import create_app
    from goalx_backend.models import MatchCodeInput

    db_path = tmp_path / "goalx.db"
    research_db_path = tmp_path / "research.db"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=research_db_path,
        corpus_root=corpus_root,
    )

    conn = connect(db_path)
    migrate(conn)
    rconn = connect_research(research_db_path)
    migrate_research(rconn)
    rconn.close()

    # Seed one Jingcai fixture on 2026-12-27
    comp_id = fx_store.upsert_competition(conn, "英超")
    home_id = fx_store.upsert_team(conn, "阿森纳")
    away_id = fx_store.upsert_team(conn, "切尔西")
    ko = datetime(2026, 12, 27, 16, 0, tzinfo=UTC)
    fx_id = fx_store.upsert_fixture(conn, comp_id, ko.isoformat(), home_id, away_id)
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fx_id,
            kind="jingcai",
            business_date="2026-12-27",
            code="周日001",
            source_match_id="90001",
            is_single=True,
        ),
    )
    t_early = "2026-12-27T08:00:00+00:00"
    for sel, odd in (("h", 1.80), ("d", 3.40), ("a", 4.20)):
        conn.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at
            ) VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?)
            """,
            (fx_id, sel, odd, t_early, t_early, t_early),
        )
    conn.commit()
    conn.close()

    # Stub 54 selections from decision.read_book via enrich_today_fixtures_with_kernel
    def _fake_enrich(_db, _duck, rows, *, as_of):
        for r in rows:
            r.valuations = _seed_54_selections(r.fixture_id, price_one_ttg=True)

    build_calls = 0
    orig_build = api_fixtures.build_today_view

    def _counting_build(*args, **kwargs):
        nonlocal build_calls
        build_calls += 1
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(
        api_fixtures.live_pricing, "enrich_today_fixtures_with_kernel", _fake_enrich
    )
    monkeypatch.setattr(api_fixtures, "build_today_view", _counting_build)

    today.reset_live_today_cache()
    corpus_duckdb.reset_reader_pool()
    app = create_app(settings)
    app.state.settings = settings
    client = TestClient(app)

    try:
        # 1) Cold default (include_all_markets=false)
        r1 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r1.status_code == 200
        assert build_calls == 1
        body1 = r1.json()
        assert len(body1) == 1
        row1 = body1[0]
        assert {v["market_code"] for v in row1["valuations"]} == {"had", "hhad"}
        assert len(row1["valuations"]) == 6
        assert row1["market_identifiability"] == {
            "had": True,
            "hhad": True,
            "ttg": True,
            "crs": False,
            "hafu": False,
        }
        assert row1["goals_market_summary"]["priced_count"] == 1
        assert row1["goals_market_summary"]["best_market_code"] == "ttg"
        assert row1["goals_market_summary"]["best_selection_code"] == "s2"
        assert row1["goals_market_summary"]["best_ev_lower"] == 0.045
        assert row1["goals_market_summary"]["unpriced_reason_counts"] == {
            "calibration_missing": 7,
            "crs_unidentifiable": 31,
            "hafu_no_ht_anchor": 9,
        }

        # 2) Warm hit: byte-for-byte identical, zero recompute
        r2 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r2.status_code == 200
        assert r2.content == r1.content
        assert build_calls == 1

        # Venue filter reuses pre-venue cache entry (zero recompute)
        r_venue = client.get(
            "/api/v1/fixtures/today?date=2026-12-27&days=1&window=day&venue=single"
        )
        assert r_venue.status_code == 200
        assert len(r_venue.json()) == 1
        assert build_calls == 1

        # 3) include_all_markets=true returns all 54 selections and is larger
        r_full = client.get(
            "/api/v1/fixtures/today?date=2026-12-27&days=1&window=day&include_all_markets=true"
        )
        assert r_full.status_code == 200
        assert len(r_full.json()[0]["valuations"]) == 54
        assert len(r1.content) < len(r_full.content)
        assert build_calls == 2

        # 4) Official snapshot watermark bump invalidates cache immediately
        t_new = "2026-12-27T09:00:00+00:00"
        c2 = connect(db_path)
        c2.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at
            ) VALUES (?, 'had', 'h', 'sporttery', 1.95, ?, ?, ?)
            """,
            (fx_id, t_new, t_new, t_new),
        )
        c2.commit()
        c2.close()
        r3 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r3.status_code == 200
        assert build_calls == 3
        assert r3.json()[0]["jc_odds"]["h"] == 1.95

        # 5) build_publications watermark bump invalidates cache
        c3 = connect(db_path)
        c3.execute(
            """
            INSERT INTO build_publications
                (dataset, status, ran_at, note, inputs, backlog)
            VALUES ('match_features', 'built', ?, '', '{}', '{}')
            """,
            ("2026-12-27T09:05:00+00:00",),
        )
        c3.commit()
        c3.close()
        r4 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r4.status_code == 200
        assert build_calls == 4

        # 6) PIT bypass: as_of never hits/writes live cache, immune to future sentinels
        as_of_str = "2026-12-27T08:30:00Z"
        pit1 = client.get(
            f"/api/v1/fixtures/today?date=2026-12-27&days=1&window=day&as_of={as_of_str}"
        )
        assert pit1.status_code == 200
        assert pit1.json()[0]["jc_odds"]["h"] == 1.80
        builds_after_pit1 = build_calls

        # Inject late quote strictly after as_of
        t_late = "2026-12-27T15:00:00+00:00"
        c4 = connect(db_path)
        c4.execute(
            """
            INSERT INTO odds_snapshots (
                fixture_id, market_code, selection_code, source, odds,
                captured_at, observed_at, created_at
            ) VALUES (?, 'had', 'h', 'sporttery', 2.50, ?, ?, ?)
            """,
            (fx_id, t_late, t_late, t_late),
        )
        # Also write a post-as_of draw result
        c4.execute(
            """
            INSERT INTO draw_results (
                fixture_id, home_goals, away_goals, void, source,
                published_at, first_seen_at, created_at
            ) VALUES (?, 3, 0, 0, 'sporttery', ?, ?, ?)
            """,
            (fx_id, t_late, t_late, t_late),
        )
        c4.commit()
        c4.close()

        pit2 = client.get(
            f"/api/v1/fixtures/today?date=2026-12-27&days=1&window=day&as_of={as_of_str}"
        )
        assert pit2.status_code == 200
        assert build_calls == builds_after_pit1 + 1  # strictly bypassed cache!
        assert pit2.content == pit1.content  # future-sentinel invariant!

        # 7) srct_shift_watermark changes when checkpoint updates
        store = cs_mod.CorpusStore(corpus_root)
        wm_before = cs_mod.srct_shift_watermark(corpus_root)
        store.upsert_shift_match(
            {
                "sid": "77001",
                "league": "英超",
                "home": "阿森纳",
                "away": "切尔西",
                "kickoff_utc": ko.isoformat(),
                "in_scope": 1,
                "beats": 1,
                "last_beat_at": "2026-12-27T09:10:00+00:00",
            }
        )
        store.close()
        wm_after = cs_mod.srct_shift_watermark(corpus_root)
        assert wm_after != wm_before
        r5 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r5.status_code == 200
        assert build_calls == builds_after_pit1 + 2

        # 8) identity link / team alias / adjudication watermark bumps invalidate cache
        c5 = connect(db_path)
        c5.execute(
            """
            INSERT INTO source_match_links (
                fixture_id, source, source_match_id, status, method,
                confirmed_at, mapped_at
            ) VALUES (?, 'srct', '77001', 'linked', 'manual', ?, ?)
            """,
            (fx_id, "2026-12-27T09:12:00+00:00", "2026-12-27T09:12:00+00:00"),
        )
        c5.commit()
        c5.close()
        r6 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r6.status_code == 200
        assert build_calls == builds_after_pit1 + 3

        c6 = connect(db_path)
        c6.execute(
            "INSERT INTO team_aliases (team_id, source, alias) "
            "VALUES (?, 'manual', 'Arsenal FC')",
            (home_id,),
        )
        c6.commit()
        c6.close()
        r7 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r7.status_code == 200
        assert build_calls == builds_after_pit1 + 4

        rc = connect_research(research_db_path)
        rc.execute(
            """
            INSERT INTO jc_identity_adjudications (
                subject, kind, decision, sid, reason, evidence_ref,
                decided_by, decided_at, supersedes
            ) VALUES (
                'jc:90001', 'catalog_link', 'confirm', '77001', 'manual check',
                'ref:1', 'tester', '2026-12-27T09:15:00+00:00', NULL
            )
            """
        )
        rc.commit()
        rc.close()
        r8 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=day")
        assert r8.status_code == 200
        assert build_calls == builds_after_pit1 + 5
    finally:
        today.reset_live_today_cache()
        corpus_duckdb.reset_reader_pool()


def test_live_pricing_reuses_read_book_kernel_at_most_one_solve_per_cut(  # noqa: PLR0915
    tmp_path: Path, monkeypatch
) -> None:
    from datetime import UTC, datetime, timedelta

    import duckdb

    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import today
    from goalx_backend.db import connect, migrate
    from goalx_backend.evaluation import live_pricing
    from goalx_backend.modelling import pricing_kernel as pk

    db_path = tmp_path / "goalx.db"
    conn = connect(db_path)
    migrate(conn)
    as_of = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
    ko = as_of + timedelta(hours=6)

    comp_id = fx_store.upsert_competition(conn, "英超")
    home_id = fx_store.upsert_team(conn, "Home")
    away_id = fx_store.upsert_team(conn, "Away")
    fx_id = fx_store.upsert_fixture(conn, comp_id, ko.isoformat(), home_id, away_id)
    conn.execute(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, status, method,
            confirmed_at, mapped_at
        ) VALUES (?, 'srct', '55001', 'linked', 'manual', ?, ?)
        """,
        (
            fx_id,
            (as_of - timedelta(hours=1)).isoformat(),
            (as_of - timedelta(hours=1)).isoformat(),
        ),
    )
    conn.commit()

    # Fake a decision.read_book returning an Entry with a real Reference.kernel
    dummy_bundle = pk.MarketQuotesBundle(
        fixture_key=str(fx_id),
        decision_clock=as_of,
        salestop_utc=ko,
        competition_tier="tier1",
        kickoff_utc=ko,
        quotes_1x2=(
            pk.Book1X2Quote(
                bookmaker_id="srct:1x2:177",
                home_odds=1.80,
                draw_odds=3.50,
                away_odds=4.50,
                observed_at=as_of - timedelta(minutes=5),
            ),
        ),
        quotes_ah=(),
        quotes_ou=(),
    )
    solved_kernel = pk.solve_pricing_kernel(dummy_bundle)
    assert solved_kernel is not None

    page = supply.Page(
        target=supply.Target(
            fid=fx_id,
            sid="55001",
            confirmed_at=as_of - timedelta(hours=1),
            kickoff=ko,
            cutoff=as_of,
            teams=("Home", "Away", "英超"),
        ),
        market="1x2",
        requested=as_of - timedelta(minutes=5),
        received=as_of - timedelta(minutes=5),
        published=as_of - timedelta(minutes=5),
        digest="a" * 64,
        ref="ref:1",
        prices=(
            supply.Price(
                bookmaker="177",
                values=(1.80, 3.50, 4.50),
                moved=as_of - timedelta(minutes=5),
            ),
        ),
    )
    ref = decision.Reference(
        pages={"1x2": page},
        kernel=solved_kernel,
        previous=None,
        previous_pages={},
        prior_listing=None,
    )
    fake_entry = decision.Entry(
        value=_make_fake_selection(fx_id, "had", "h"),
        face=None,  # type: ignore[arg-type]
        proof=None,  # type: ignore[arg-type]
        reference=ref,
    )

    monkeypatch.setattr(
        decision, "read_book", lambda _c, _cut, _fids: {(fx_id, "had", "h"): fake_entry}
    )

    solve_calls = 0
    orig_solve = live_pricing.solve_pricing_kernel

    def _counting_solve(*args, **kwargs):
        nonlocal solve_calls
        solve_calls += 1
        return orig_solve(*args, **kwargs)

    latest_calls = 0
    orig_latest = live_pricing.kernel_reads.decision_market_inputs

    def _counting_latest(*args, **kwargs):
        nonlocal latest_calls
        latest_calls += 1
        return orig_latest(*args, **kwargs)

    monkeypatch.setattr(live_pricing, "solve_pricing_kernel", _counting_solve)
    monkeypatch.setattr(
        live_pricing.kernel_reads, "decision_market_inputs", _counting_latest
    )

    row = today.TodayFixtureView(
        fixture_id=fx_id,
        match_code="周日001",
        business_date="2026-12-27",
        competition="英超",
        tier="tier1",
        home_team="Home",
        away_team="Away",
        kickoff_utc=ko.isoformat(),
        joined=True,
        jc_odds=today.SelectionTriple(h=1.85, d=3.40, a=4.20),
    )
    dcon = duckdb.connect(":memory:")
    try:
        live_pricing.enrich_today_fixtures_with_kernel(conn, dcon, [row], as_of=as_of)
    finally:
        dcon.close()
        conn.close()

    assert solve_calls == 0  # reused Reference.kernel from decision.read_book!
    assert latest_calls == 0  # did NOT re-call decision_supply.latest!
    assert row.fair_prob is not None
    assert row.anchor_tier == solved_kernel.anchor_tier


def test_reader_pool_detects_two_level_hive_parquet_update_without_meta_rewrite(
    tmp_path: Path,
) -> None:
    """In-place update in season={s}/competition={c}/part-*.parquet bumps gen."""
    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    ds_dir = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    part_dir = ds_dir / "season=2025-2026" / "competition=EPL"
    part_dir.mkdir(parents=True, exist_ok=True)
    meta_path = ds_dir / "_meta.json"
    meta_path.write_text('{"v": 1}', encoding="utf-8")
    pq_path = part_dir / "part-0.parquet"
    pl.DataFrame({"match_id": [1, 2], "home_goals": [1, 0]}).write_parquet(pq_path)

    settings = Settings(
        _env_file=None, db_path=tmp_path / "ref.sqlite", corpus_root=corpus_root
    )
    corpus_duckdb.reset_reader_pool()
    try:
        with corpus_duckdb.reader(settings) as con1:
            assert con1 is not None
            assert con1.execute("SELECT count(*) FROM fixture_universe").fetchone() == (
                2,
            )
        fp1 = corpus_duckdb.corpus_fs_generation(corpus_root)
        meta_mtime_before = meta_path.stat().st_mtime_ns

        time.sleep(0.02)
        pl.DataFrame(
            {"match_id": [1, 2, 3, 4], "home_goals": [1, 0, 2, 1]}
        ).write_parquet(pq_path)
        assert meta_path.stat().st_mtime_ns == meta_mtime_before
        fp2 = corpus_duckdb.corpus_fs_generation(corpus_root)
        assert fp2 != fp1

        with corpus_duckdb.reader(settings) as con2:
            assert con2 is not None
            assert con2.execute("SELECT count(*) FROM fixture_universe").fetchone() == (
                4,
            )
    finally:
        corpus_duckdb.reset_reader_pool()


def test_single_flight_live_cache_propagates_leader_exception() -> None:
    """Four concurrent callers sharing a failing leader all raise with 1 call."""
    import pytest

    from goalx_backend.data import today

    today.reset_live_today_cache()
    calls = 0
    calls_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def failing_builder():
        nonlocal calls
        with calls_lock:
            calls += 1
        entered.set()
        release.wait(timeout=5)
        raise RuntimeError("boom-single-flight")

    key = today.LiveTodayCacheKey(
        namespace="err",
        target_date="2026-12-27",
        days=1,
        window="day",
        normalized_leagues=(),
        include_all_markets=False,
        sporttery_snapshot_wm="os:1",
        srct_shift_wm="ss:1",
        corpus_pub_gen="bp:1|fs1",
        identity_confirm_wm="sml:1",
        valuation_artifact_ver="v1",
    )

    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [
                ex.submit(today.cached_live_today_rows, key, failing_builder)
                for _ in range(4)
            ]
            assert entered.wait(timeout=5)
            time.sleep(0.05)
            release.set()
            for fut in futs:
                with pytest.raises(RuntimeError, match="boom-single-flight"):
                    fut.result(timeout=5)
        assert calls == 1
    finally:
        today.reset_live_today_cache()


def test_pool_listings_two_step_lookup_and_source_match_id_index(
    tmp_path: Path,
) -> None:
    """pool_listings_for_fixtures deduplicates/orders and uses the new index."""
    from goalx_backend import db as db_mod
    from goalx_backend import migrations, storage_schemas
    from goalx_backend.data import pool as pool_store
    from goalx_backend.storage_layout import StorageLayout

    # 1) Legacy v80 migration path
    legacy_path = tmp_path / "legacy.db"
    conn = db_mod.connect(legacy_path)
    try:
        db_mod.migrate(conn)
        conn.execute("DROP INDEX IF EXISTS idx_pool_matches_source_match_id")
        conn.commit()
        assert migrations.v80_post_iteration_needs_upgrade(conn) is True
        migrations.ensure_v80_post_iteration_schema(conn)
        conn.commit()
        assert migrations.v80_post_iteration_needs_upgrade(conn) is False
        plan = " ".join(
            str(tuple(r))
            for r in conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT pm.source_match_id, pp.market_code, pp.period_no, pm.match_seq "
                "FROM pool_matches pm "
                "JOIN pool_periods pp ON pp.id = pm.pool_period_id "
                "WHERE pm.source_match_id IN ('2043770') "
                "AND pm.euro_odds_h IS NULL AND pm.euro_odds_d IS NULL "
                "AND pm.euro_odds_a IS NULL"
            ).fetchall()
        )
        assert "idx_pool_matches_source_match_id" in plan
    finally:
        conn.close()

    # 2) v2 storage_schemas path + multi-period ordering/dedup/Aoke exclusion
    layout = StorageLayout(state_root=tmp_path / "v2")
    storage_schemas.init_storage_v2(layout)
    v2_conn = db_mod.connect(layout.workstation_db_path)
    try:
        assert any(
            "idx_pool_matches_source_match_id" in ddl
            for ddl in storage_schemas._CATALOG_INDEX_DDL
        )
        from goalx_backend.data import fixtures as fx_store

        comp_id = fx_store.upsert_competition(v2_conn, "英超")
        h_id = fx_store.upsert_team(v2_conn, "主队A")
        a_id = fx_store.upsert_team(v2_conn, "客队A")
        fid = fx_store.upsert_fixture(
            v2_conn, comp_id, "2026-12-30T19:00:00+00:00", h_id, a_id
        )
        v2_conn.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code, "
            "source_match_id) VALUES "
            "(?, 'jingcai', '2026-12-30', '周三001', '2043770')",
            (fid,),
        )
        # Newer period + older period + Aoke collision (non-null euro_odds_h)
        v2_conn.execute(
            "INSERT INTO pool_periods (market_code, period_no) "
            "VALUES ('ttt14', '26199')"
        )
        p_old = int(v2_conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        v2_conn.execute(
            "INSERT INTO pool_periods (market_code, period_no) "
            "VALUES ('ttt14', '26200')"
        )
        p_new = int(v2_conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        v2_conn.execute(
            "INSERT INTO pool_periods (market_code, period_no) "
            "VALUES ('ttt14', '26201')"
        )
        p_aoke = int(v2_conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        v2_conn.execute(
            "INSERT INTO pool_matches (pool_period_id, match_seq, source_match_id, "
            "kickoff_utc, home_team, away_team) VALUES "
            "(?, 5, '2043770', '2026-12-30T19:00:00+00:00', '主队A', '客队A'), "
            "(?, 2, '2043770', '2026-12-30T19:00:00+00:00', '主队A', '客队A')",
            (p_old, p_new),
        )
        v2_conn.execute(
            "INSERT INTO pool_matches (pool_period_id, match_seq, source_match_id, "
            "kickoff_utc, home_team, away_team, euro_odds_h) VALUES "
            "(?, 1, '2043770', '2026-12-30T19:00:00+00:00', '主队A', '客队A', 1.85)",
            (p_aoke,),
        )
        v2_conn.commit()
        listings = pool_store.pool_listings_for_fixtures(v2_conn, [fid, 999999])
        assert listings == {
            fid: [
                {"game": "ttt14", "period": "26200", "slot_no": 2},
                {"game": "ttt14", "period": "26199", "slot_no": 5},
            ]
        }
        plan_v2 = " ".join(
            str(tuple(r))
            for r in v2_conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT pm.source_match_id, pp.market_code, pp.period_no, pm.match_seq "
                "FROM pool_matches pm "
                "JOIN pool_periods pp ON pp.id = pm.pool_period_id "
                "WHERE pm.source_match_id IN ('2043770') "
                "AND pm.euro_odds_h IS NULL AND pm.euro_odds_d IS NULL "
                "AND pm.euro_odds_a IS NULL"
            ).fetchall()
        )
        assert "idx_pool_matches_source_match_id" in plan_v2
    finally:
        v2_conn.close()


def test_sporttery_snapshot_watermark_uses_pk_tail_and_updates(tmp_path: Path) -> None:
    """Watermark tracks inserts on odds_snapshots/sale_statuses/quote_observations."""
    from goalx_backend import db as db_mod
    from goalx_backend.data import fixtures as fx_store

    db_path = tmp_path / "wm.db"
    conn = db_mod.connect(db_path)
    try:
        db_mod.migrate(conn)
        comp_id = fx_store.upsert_competition(conn, "英超")
        h_id = fx_store.upsert_team(conn, "H")
        a_id = fx_store.upsert_team(conn, "A")
        fid = fx_store.upsert_fixture(
            conn, comp_id, "2026-12-30T19:00:00+00:00", h_id, a_id
        )
        conn.commit()

        wm0 = fx_store.sporttery_snapshot_watermark(conn)
        assert "os:0::" in wm0
        assert "ss:0::" in wm0
        assert "qo:0:" in wm0

        t1 = "2026-12-30T08:00:00+00:00"
        conn.execute(
            "INSERT INTO odds_snapshots (fixture_id, market_code, selection_code, "
            "source, odds, captured_at, observed_at, created_at) "
            "VALUES (?, 'had', 'h', 'sporttery', 1.85, ?, ?, ?)",
            (fid, t1, t1, t1),
        )
        wm1 = fx_store.sporttery_snapshot_watermark(conn)
        assert wm1 != wm0

        conn.execute(
            "INSERT INTO sale_statuses (fixture_id, market_code, sale_state, "
            "observed_at, created_at) VALUES (?, 'had', 'on_sale', ?, ?)",
            (fid, t1, t1),
        )
        wm2 = fx_store.sporttery_snapshot_watermark(conn)
        assert wm2 != wm1

        conn.execute(
            "INSERT INTO quote_observations (source, observed_at, parse_version, "
            "raw_sha256, created_at) VALUES ('sporttery', ?, 'v1', 'abc', ?)",
            (t1, t1),
        )
        wm3 = fx_store.sporttery_snapshot_watermark(conn)
        assert wm3 != wm2

        for sql in (
            (
                "SELECT id, COALESCE(observed_at, ''), COALESCE(captured_at, '') "
                "FROM odds_snapshots ORDER BY id DESC LIMIT 1"
            ),
            (
                "SELECT id, COALESCE(observed_at, ''), COALESCE(sale_state, '') "
                "FROM sale_statuses ORDER BY id DESC LIMIT 1"
            ),
            (
                "SELECT id, COALESCE(observed_at, '') "
                "FROM quote_observations ORDER BY id DESC LIMIT 1"
            ),
        ):
            plan = " ".join(
                str(tuple(r))
                for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            )
            # SQLite prints `SCAN <table>` for a rowid B-tree reverse walk with
            # `ORDER BY id DESC LIMIT 1`; verify no sort B-tree is materialized.
            assert "USE TEMP B-TREE" not in plan
            assert "ORDER BY" not in plan
    finally:
        conn.close()


def test_srct_shift_watermark_tracks_raw_artifacts_insert_replace_delete(
    tmp_path: Path,
) -> None:
    """srct_shift_watermark tracks insert, non-tail upsert, replace, and delete."""
    from goalx_backend.data import corpus_store as cs_mod

    corpus_root = tmp_path / "corpus_ra"
    store = CorpusStore(corpus_root)
    try:
        ckpt = store._checkpoint()
        wm0 = cs_mod.srct_shift_watermark(corpus_root)
        assert "ra:0:" in wm0

        ckpt.execute(
            "INSERT INTO raw_artifacts (provider, dataset, key, sha256, path, "
            "byte_size, fetched_at) VALUES "
            "('srct', 'odds', 'k1', 'h1', 'p1', 10, '2026-12-30T08:00:00+00:00'), "
            "('srct', 'odds', 'k2', 'h2', 'p2', 10, '2026-12-30T08:01:00+00:00')"
        )
        ckpt.commit()
        wm1 = cs_mod.srct_shift_watermark(corpus_root)
        assert wm1 != wm0
        assert "ra:2:2026-12-30T08:01:00+00:00" in wm1

        # Non-tail in-place ON CONFLICT DO UPDATE (same shape as CorpusStore.ingest_raw)
        ckpt.execute(
            "INSERT INTO raw_artifacts (provider, dataset, key, sha256, path, "
            "byte_size, fetched_at) VALUES "
            "('srct', 'odds', 'k1', 'h1b', 'p1', 12, '2026-12-30T08:05:00+00:00') "
            "ON CONFLICT(provider, dataset, key) DO UPDATE SET "
            "sha256=excluded.sha256, path=excluded.path, "
            "byte_size=excluded.byte_size, fetched_at=excluded.fetched_at"
        )
        ckpt.commit()
        wm2 = cs_mod.srct_shift_watermark(corpus_root)
        assert wm2 != wm1
        assert "ra:2:2026-12-30T08:05:00+00:00" in wm2

        ckpt.execute(
            "INSERT OR REPLACE INTO raw_artifacts (provider, dataset, key, sha256, "
            "path, byte_size, fetched_at) VALUES "
            "('srct', 'odds', 'k1', 'h1c', 'p1', 14, '2026-12-30T08:10:00+00:00')"
        )
        ckpt.commit()
        wm3 = cs_mod.srct_shift_watermark(corpus_root)
        assert wm3 != wm2
        assert "ra:2:2026-12-30T08:10:00+00:00" in wm3

        ckpt.execute(
            "DELETE FROM raw_artifacts WHERE provider='srct' AND dataset='odds'"
        )
        ckpt.commit()
        wm4 = cs_mod.srct_shift_watermark(corpus_root)
        assert wm4 != wm3
        assert "ra:0:" in wm4

        plan = " ".join(
            str(tuple(r))
            for r in ckpt.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT COUNT(*), COALESCE(MAX(fetched_at), '') FROM raw_artifacts"
            ).fetchall()
        )
        assert "idx_raw_artifacts_fetched_at" in plan
    finally:
        store.close()


def test_spa_assets_immutable_cache_and_index_no_cache(tmp_path: Path) -> None:
    """/assets/* bundles carry immutable cache headers while / stays no-cache."""
    from fastapi.testclient import TestClient

    from goalx_backend import db as db_mod
    from goalx_backend.main import create_app

    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<html><body>ok</body></html>", encoding="utf-8"
    )
    (assets_dir / "index-abc123.js").write_text("console.log('ok');", encoding="utf-8")

    db_path = tmp_path / "app.db"
    conn = db_mod.connect(db_path)
    db_mod.migrate(conn)
    conn.close()

    settings = Settings(
        _env_file=None,
        db_path=db_path,
        corpus_root=tmp_path / "corpus",
        web_dist_dir=dist_dir,
        enable_embedded_scheduler=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert r_index.headers.get("cache-control") == "no-cache"

        r_asset = client.get("/assets/index-abc123.js")
        assert r_asset.status_code == 200
        assert (
            r_asset.headers.get("cache-control")
            == "public, max-age=31536000, immutable"
        )


def test_live_today_cache_swr_serves_stale_immediately_and_refreshes_async(  # noqa: PLR0915
    monkeypatch,
) -> None:
    """Same-key SWR serves stale immediately, coalesces refresh, and honors reset."""
    from goalx_backend.data import today

    today.reset_live_today_cache()
    now = [100.0]
    monkeypatch.setattr(today.time, "monotonic", lambda: now[0])

    def _row(home: str) -> list[today.TodayFixtureView]:
        return [
            today.TodayFixtureView(
                fixture_id=1,
                match_code="周日001",
                business_date="2026-12-27",
                competition="英超",
                tier="tier1",
                home_team=home,
                away_team="Away",
                kickoff_utc="2026-12-27T15:00:00+00:00",
                joined=True,
                jc_odds=today.SelectionTriple(h=2.0, d=3.2, a=3.5),
            )
        ]

    key = today.LiveTodayCacheKey(
        namespace="swr",
        target_date="2026-12-27",
        days=1,
        window="24h",
        normalized_leagues=(),
        include_all_markets=False,
        sporttery_snapshot_wm="os:1",
        srct_shift_wm="ss:1",
        corpus_pub_gen="bp:1|fs1",
        identity_confirm_wm="sml:1",
        valuation_artifact_ver="v1",
    )

    started = threading.Event()
    release = threading.Event()
    bg_calls = 0
    bg_lock = threading.Lock()

    def _async_builder() -> list[today.TodayFixtureView]:
        nonlocal bg_calls
        with bg_lock:
            bg_calls += 1
            count = bg_calls
        started.set()
        release.wait(timeout=5.0)
        return _row(f"Refreshed-{count}")

    try:
        # 1) Populate fresh entry at t=100.0
        first = today.cached_live_today_rows(
            key,
            lambda: _row("Initial"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert first[0].home_team == "Initial"

        # 2) Fresh hit at t=150.0 (age=50 <= 60)
        now[0] = 150.0
        fresh = today.cached_live_today_rows(
            key,
            lambda: _row("Unexpected"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert fresh[0].home_team == "Initial"
        assert bg_calls == 0

        # 3) SWR hit at t=200.0 (age=100 in (60, 960]): immediate stale + 1 bg refresh
        now[0] = 200.0
        stale1 = today.cached_live_today_rows(
            key,
            lambda: _row("SyncFallback"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        stale2 = today.cached_live_today_rows(
            key,
            lambda: _row("SyncFallback"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert stale1[0].home_team == "Initial"
        assert stale2[0].home_team == "Initial"
        assert started.wait(timeout=5.0)
        release.set()

        # Wait briefly for bg refresh thread to store Refreshed-1
        deadline = threading.Event()
        for _ in range(50):
            with today._LIVE_CACHE_LOCK:
                if key not in today._LIVE_CACHE_SWR_INFLIGHT:
                    break
            deadline.wait(0.01)
        assert bg_calls == 1
        refreshed = today.cached_live_today_rows(
            key,
            lambda: _row("Unexpected"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert refreshed[0].home_team == "Refreshed-1"

        # 4) Hard expiry past ttl + stale_ttl runs sync builder
        now[0] = 1200.0
        hard = today.cached_live_today_rows(
            key,
            lambda: _row("Rebuilt"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert hard[0].home_team == "Rebuilt"

        # 5) reset_live_today_cache bumps epoch so in-flight SWR cannot repopulate
        started.clear()
        release.clear()
        now[0] = 1300.0
        _ = today.cached_live_today_rows(
            key,
            lambda: _row("Unexpected"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert started.wait(timeout=5.0)
        today.reset_live_today_cache()
        release.set()
        for _ in range(50):
            with today._LIVE_CACHE_LOCK:
                if not today._LIVE_CACHE_SWR_INFLIGHT:
                    break
            deadline.wait(0.01)
        after_reset = today.cached_live_today_rows(
            key,
            lambda: _row("FreshAfterReset"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_async_builder,
        )
        assert after_reset[0].home_team == "FreshAfterReset"
    finally:
        release.set()
        today.reset_live_today_cache()


def test_today_endpoint_swr_uses_isolated_readonly_db_after_request_closes(
    tmp_path: Path, monkeypatch
) -> None:
    """Endpoint SWR thread opens its own readonly DB after request closes."""
    from fastapi.testclient import TestClient

    from goalx_backend.api import fixtures as api_fixtures
    from goalx_backend.data import today
    from goalx_backend.db import connect, connect_research, migrate, migrate_research
    from goalx_backend.main import create_app

    db_path = tmp_path / "swr_api.db"
    research_db_path = tmp_path / "swr_research.db"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    rconn = connect_research(research_db_path)
    migrate_research(rconn)
    rconn.close()

    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=research_db_path,
        corpus_root=corpus_root,
        enable_embedded_scheduler=False,
    )
    now = [500.0]
    monkeypatch.setattr(today.time, "monotonic", lambda: now[0])
    seen_threads: list[int] = []
    done = threading.Event()
    orig_build = api_fixtures._build_today_pre_venue

    def _tracking_build(*args, **kwargs):
        seen_threads.append(threading.get_ident())
        out = orig_build(*args, **kwargs)
        if len(seen_threads) >= 2:
            done.set()
        return out

    monkeypatch.setattr(api_fixtures, "_build_today_pre_venue", _tracking_build)
    today.reset_live_today_cache()
    corpus_duckdb.reset_reader_pool()
    app = create_app(settings)
    app.state.settings = settings
    try:
        with TestClient(app) as client:
            r1 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=24h")
            assert r1.status_code == 200
            # Advance past 60s TTL but well inside 60+900s SWR window
            now[0] = 620.0
            r2 = client.get("/api/v1/fixtures/today?date=2026-12-27&days=1&window=24h")
            assert r2.status_code == 200
            assert done.wait(timeout=5.0)
            for _ in range(50):
                with today._LIVE_CACHE_LOCK:
                    if not today._LIVE_CACHE_SWR_INFLIGHT:
                        break
                threading.Event().wait(0.01)
            assert len(seen_threads) == 2
            assert seen_threads[0] != seen_threads[1]
    finally:
        today.reset_live_today_cache()
        corpus_duckdb.reset_reader_pool()


def test_swr_failure_isolation_backoff_and_thread_start_rollback(  # noqa: PLR0915
    monkeypatch,
) -> None:
    """SWR failures never poison sync callers, respect backoff, and roll back."""
    from goalx_backend.data import today

    today.reset_live_today_cache()
    now = [100.0]
    monkeypatch.setattr(today.time, "monotonic", lambda: now[0])

    def _row(home: str) -> list[today.TodayFixtureView]:
        return [
            today.TodayFixtureView(
                fixture_id=1,
                match_code="周日001",
                business_date="2026-12-27",
                competition="英超",
                tier="tier1",
                home_team=home,
                away_team="Away",
                kickoff_utc="2026-12-27T15:00:00+00:00",
                joined=True,
                jc_odds=today.SelectionTriple(h=2.0, d=3.2, a=3.5),
            )
        ]

    key = today.LiveTodayCacheKey(
        namespace="swr-err",
        target_date="2026-12-27",
        days=1,
        window="24h",
        normalized_leagues=(),
        include_all_markets=False,
        sporttery_snapshot_wm="os:1",
        srct_shift_wm="ss:1",
        corpus_pub_gen="bp:1|fs1",
        identity_confirm_wm="sml:1",
        valuation_artifact_ver="v1",
    )

    fail_started = threading.Event()
    fail_release = threading.Event()
    fail_calls = 0

    def _failing_async() -> list[today.TodayFixtureView]:
        nonlocal fail_calls
        fail_calls += 1
        fail_started.set()
        fail_release.wait(timeout=5.0)
        raise RuntimeError("transient db error")

    try:
        today.cached_live_today_rows(key, lambda: _row("Seed"), ttl_seconds=60.0)
        now[0] = 200.0
        # 1) SWR caller starts failing background refresh and gets stale immediately.
        stale = today.cached_live_today_rows(
            key,
            lambda: _row("Sync"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_failing_async,
        )
        assert stale[0].home_team == "Seed"
        assert fail_started.wait(timeout=5.0)

        # 2) Sync caller (stale_ttl=0) MUST NOT inherit the SWR thread's failure.
        sync_val = today.cached_live_today_rows(
            key,
            lambda: _row("SyncWon"),
            ttl_seconds=60.0,
            stale_ttl_seconds=0.0,
        )
        assert sync_val[0].home_team == "SyncWon"
        fail_release.set()
        for _ in range(50):
            with today._LIVE_CACHE_LOCK:
                if not today._LIVE_CACHE_SWR_INFLIGHT:
                    break
            threading.Event().wait(0.01)
        assert fail_calls == 1

        # 3) Backoff prevents spawning a new SWR thread inside the 15s cooldown.
        # Put a stale entry directly and verify 205.0 < 215.0 skips spawning.
        with today._LIVE_CACHE_LOCK:
            today._LIVE_CACHE_ENTRIES[key] = (100.0, _row("StaleSeed"))
        now[0] = 205.0
        again = today.cached_live_today_rows(
            key,
            lambda: _row("Unused"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=_failing_async,
        )
        assert again[0].home_team == "StaleSeed"
        assert fail_calls == 1

        # Also verify the failing SWR did NOT pop or overwrite when sync won earlier.
        # 4) Thread.start() failure rolls back _LIVE_CACHE_SWR_INFLIGHT cleanly.
        today.reset_live_today_cache()
        now[0] = 300.0
        today.cached_live_today_rows(key, lambda: _row("Seed2"), ttl_seconds=60.0)
        now[0] = 400.0

        def _boom_start(_self: threading.Thread) -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(threading.Thread, "start", _boom_start)
        rolled_back = today.cached_live_today_rows(
            key,
            lambda: _row("Unused"),
            ttl_seconds=60.0,
            stale_ttl_seconds=900.0,
            async_builder=lambda: _row("Never"),
        )
        assert rolled_back[0].home_team == "Seed2"
        with today._LIVE_CACHE_LOCK:
            assert key not in today._LIVE_CACHE_SWR_INFLIGHT
    finally:
        fail_release.set()
        today.reset_live_today_cache()
