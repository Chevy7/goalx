"""v4 Wave 1 focused tests for Ticket 02 (Ex-C2) and Ticket 03 (Ex-C3)."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from goalx_backend import datasets, schedules, tasks
from goalx_backend.betting import saleable
from goalx_backend.data import today
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import accuracy
from goalx_backend.modelling import forecast
from goalx_backend.modelling.score_matrix import ScoreMatrix

_CST = ZoneInfo("Asia/Shanghai")


def test_c2_schedules_and_heavy_demotion() -> None:
    jobs = datasets.build_scheduled_jobs()
    assert jobs["odds-anchor-dense"].cron == "*/2 * * * *"
    assert jobs["srct-tenure-sync"].cron == "30 4 * * 1"
    assert jobs["polymarket-shadow"].heavy is False
    assert jobs["weather-sync"].heavy is False
    assert "shadow-retrain" not in schedules.RESUME_DEPLOYMENTS
    assert "shadow-retrain" in schedules.DEAD_DEPLOYMENTS
    assert schedules.build_jobs()["morning-materialize"].heavy is False


def test_c2_odds_anchor_dense_skips_off_peak_minutes(
    tmp_path: Path, monkeypatch
) -> None:
    from goalx_backend.config import Settings

    db_path = tmp_path / "goalx.db"
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    settings = Settings(db_path=db_path)
    monkeypatch.setattr(tasks.ingest, "get_settings", lambda: settings)

    # 03:02 CST with zero on-sale fixtures -> skip with zero network calls.
    off_peak = datetime(2027, 1, 2, 3, 2, tzinfo=_CST).astimezone(UTC)
    skipped = tasks.odds_anchor_dense(now=off_peak)
    assert skipped["skipped"] == "off_peak_beat"
    assert skipped["sale_stop_probe"] == {"candidates": 0, "stopped": 0}


def test_c2_confirmed_age_gate_360s() -> None:
    assert saleable.STRICT.max_source_age_seconds == 360.0
    assert saleable.CHALLENGER.max_source_age_seconds == 360.0
    assert saleable.DEFAULT_MAX_CONFIRMED_AGE_MS == 360_000


def test_c2_online_scheduler_waits_for_catchup_after_dep(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    order: list[str] = []

    def _slow_upstream() -> dict[str, object]:
        import time

        order.append("up_start")
        time.sleep(0.15)
        order.append("up_end")
        return {"ok": True}

    def _downstream() -> dict[str, object]:
        order.append("down_start")
        return {"ok": True}

    up = datasets.ScheduledJob(
        key="morning-materialize",
        name="t",
        job_name="morning-materialize",
        cron="5 8 * * *",
        timezone="Asia/Shanghai",
        func=_slow_upstream,
        entrypoint="x:up",
    )
    down = datasets.ScheduledJob(
        key="anchor-sentinel-weekly",
        name="t",
        job_name="anchor-sentinel-weekly",
        cron="50 8 * * 1",
        timezone="Asia/Shanghai",
        func=_downstream,
        entrypoint="x:down",
        catchup_after=("morning-materialize",),
    )
    sched = schedules.EmbeddedScheduler(
        [up, down], store, run_heavy_in_subprocess=False
    )

    async def _run() -> None:
        t1 = asyncio.create_task(sched.execute_job(up))
        await asyncio.sleep(0.03)
        t2 = asyncio.create_task(sched.execute_job(down))
        await asyncio.gather(t1, t2)

    try:
        asyncio.run(_run())
    finally:
        store.close()
    assert order == ["up_start", "up_end", "down_start"]


def test_c2_today_watermark_micro_cache_and_invalidation() -> None:
    today.invalidate_today_watermarks()
    calls = 0
    now = [100.0]

    def _probe() -> tuple[str, ...]:
        nonlocal calls
        calls += 1
        return (f"v{calls}",)

    assert today.cached_today_watermarks("ns1", _probe, clock=lambda: now[0]) == ("v1",)
    now[0] += 1.0
    assert today.cached_today_watermarks("ns1", _probe, clock=lambda: now[0]) == ("v1",)
    assert calls == 1
    today.invalidate_today_watermarks()
    assert today.cached_today_watermarks("ns1", _probe, clock=lambda: now[0]) == ("v2",)
    assert calls == 2


def test_c3_canonical_valuation_freeze_and_forward_scoring(tmp_path: Path) -> None:
    conn = connect(tmp_path / "goalx.db")
    migrate(conn)
    try:
        conn.execute(
            "INSERT INTO competitions (name, tier, created_at) "
            "VALUES ('英超', 'tier1', '2027-01-01T00:00:00+00:00')"
        )
        comp_id = int(conn.execute("SELECT id FROM competitions").fetchone()[0])
        conn.execute(
            "INSERT INTO teams (canonical_name, created_at) VALUES "
            "('HomeFC', '2027-01-01T00:00:00+00:00'), "
            "('AwayFC', '2027-01-01T00:00:00+00:00')"
        )
        ko = datetime(2027, 1, 2, 15, 0, tzinfo=UTC)
        stop = datetime(2027, 1, 2, 14, 0, tzinfo=UTC)
        conn.execute(
            "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
            "away_team_id) VALUES (1, ?, ?, 1, 2)",
            (comp_id, ko.isoformat()),
        )
        conn.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code) "
            "VALUES (1, 'jingcai', '2027-01-02', '周六001')"
        )
        conn.execute(
            "INSERT INTO draw_results (fixture_id, home_goals, away_goals, "
            "source, created_at) VALUES (1, 2, 1, 'official', ?)",
            ((ko + timedelta(hours=3)).isoformat(),),
        )
        matrix = ScoreMatrix.from_lambdas(1.6, 1.1)
        # Post-SaleStop snapshot MUST be rejected.
        late = forecast.freeze_canonical_valuations(
            conn,
            cutoff_at=stop + timedelta(minutes=5),
            snapshots=[
                forecast.CanonicalSnapshot(
                    fixture_id=1,
                    matrix=matrix,
                    model_version="m1-test",
                    ht_source="prior",
                    effective_salestop_utc=stop,
                )
            ],
        )
        assert late == {"frozen": 0, "duplicates": 0, "skipped_past_salestop": 1}

        # Pre-SaleStop snapshot freezes cleanly with 0 track='ml' rows.
        ok = forecast.freeze_canonical_valuations(
            conn,
            cutoff_at=stop - timedelta(minutes=30),
            snapshots=[
                forecast.CanonicalSnapshot(
                    fixture_id=1,
                    matrix=matrix,
                    model_version="m1-test",
                    ht_source="prior",
                    effective_salestop_utc=stop,
                )
            ],
        )
        assert ok["frozen"] == 1
        conn.commit()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM forecasts WHERE track = 'ml'"
            ).fetchone()[0]
            == 0
        )

        stats = accuracy.score_settled_fixtures(conn)
        assert stats.skipped_no_forecast == 0
        assert stats.scored == 5
        rows = {
            str(r["market"]): r["skip_reason"]
            for r in conn.execute(
                "SELECT market, skip_reason FROM forecast_scores WHERE fixture_id = 1"
            ).fetchall()
        }
        assert rows["had"] is None
        assert rows["ttg"] is None
        assert rows["crs"] is None
        assert rows["hafu"] == "no_ht_anchor"
    finally:
        conn.close()


def test_c3_forecasts_table_accepts_canonical_on_v1_upgrade(tmp_path: Path) -> None:
    from goalx_backend import storage_schemas

    conn = sqlite3.connect(tmp_path / "ws.sqlite")
    try:
        conn.execute("CREATE TABLE strategy_versions (id INTEGER PRIMARY KEY) STRICT")
        conn.execute(
            'CREATE TABLE "forecasts" ('
            "id INTEGER PRIMARY KEY, fixture_id INTEGER NOT NULL, "
            "track TEXT NOT NULL CHECK (track IN ('ml', 'llm', 'fused', 'shadow')), "
            "model_version TEXT NOT NULL, issued_at TEXT NOT NULL, "
            "content_hash TEXT NOT NULL, payload TEXT NOT NULL, "
            "strategy_version_id INTEGER REFERENCES strategy_versions(id), "
            "UNIQUE (fixture_id, track, content_hash)) STRICT"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        assert storage_schemas.migrate_workstation(conn) == 1
        conn.execute(
            "INSERT INTO forecasts (fixture_id, track, model_version, issued_at, "
            "content_hash, payload) "
            "VALUES (1, 'canonical', 'm', '2027-01-01', 'h', '{}')"
        )
        conn.commit()
    finally:
        conn.close()


def test_c2_spawn_stages_distinct_worker_pid_and_deferred_upstream(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    from goalx_backend.config import Settings

    db_path = tmp_path / "goalx.db"
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    corpus = tmp_path / "corpus"
    store = CorpusStore(corpus)
    store.ensure_tree()
    store.close()
    settings = Settings(db_path=db_path, corpus_root=corpus)

    # Real spawn child process executes build stage in a distinct OS PID.
    res = tasks.materialize._run_stage_in_spawn_process(
        "player-impact-remat",
        settings,
        spawn_segments=False,
        force_deep=False,
        full_remat=False,
        timeout_seconds=60.0,
    )
    assert isinstance(res.get("worker_pid"), int)
    assert res["worker_pid"] != os.getpid()

    # Upstream failure propagates deferred_upstream to dependent stages.
    def _boom() -> dict[str, object]:
        raise RuntimeError("upstream_failed")

    def _ok() -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(
        tasks.materialize,
        "_morning_stage_runners",
        lambda *_a, **_kw: {
            "srct-remat": _boom,
            "srct-deep-silver": _ok,
            "player-impact-remat": _ok,
            "identity-reconcile": _ok,
            "gold-rebuild": _ok,
        },
    )
    dag = tasks.materialize.morning_materialize_run(
        settings=settings, spawn_stages=False
    )
    assert dag["mode"] == "failed"
    assert dag["stages"]["srct-deep-silver"]["deferred"] == (
        "deferred_upstream:srct-remat"
    )
    assert dag["stages"]["gold-rebuild"]["deferred"] == ("deferred_upstream:srct-remat")


def test_c3_uncalibrated_decision_adverse_move_and_hafu_fast_skip() -> None:
    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data import jc_calculator as jc
    from goalx_backend.data import jc_menu
    from goalx_backend.modelling import pricing_kernel as pk

    cut = datetime(2027, 1, 2, 13, 0, tzinfo=UTC)
    stop = cut + timedelta(hours=1)
    ko = cut + timedelta(hours=2)
    had_prices = {"h": 2.00, "d": 3.40, "a": 3.60}
    hafu_prices = {
        "hh": 3.10,
        "hd": 13.0,
        "ha": 25.0,
        "dh": 5.0,
        "dd": 5.5,
        "da": 7.5,
        "ah": 22.0,
        "ad": 13.0,
        "aa": 5.2,
    }
    had_play = supply.Play(
        change=cut - timedelta(minutes=2),
        closes=stop,
        status=jc.POOL_STATUS_SELLING,
        single=True,
        parlay=True,
        prices=had_prices,
        line=None,
    )
    hafu_play = supply.Play(
        change=cut - timedelta(minutes=2),
        closes=stop,
        status=jc.POOL_STATUS_SELLING,
        single=True,
        parlay=True,
        prices=hafu_prices,
        line=None,
    )
    listing = supply.Listing(
        kickoff=ko,
        business_date="2027-01-02",
        code="周六001",
        on_sale=True,
        home="HomeFC",
        away="AwayFC",
        plays={"had": had_play, "hafu": hafu_play},
    )
    prior_listing = supply.Listing(
        kickoff=ko,
        business_date="2027-01-02",
        code="周六001",
        on_sale=True,
        home="HomeFC",
        away="AwayFC",
        plays={"had": had_play},
    )
    page = supply.Official(
        oid=1,
        seen=cut - timedelta(seconds=30),
        ready=cut - timedelta(seconds=35),
        digest="d1",
        listings={"m1": listing},
    )
    seen_ms = int((cut - timedelta(seconds=30)).timestamp() * 1000)
    pub_ms = int((cut - timedelta(minutes=2)).timestamp() * 1000)
    menu = jc_menu.AnchorMenu(
        source="forward",
        anchor_ms=int(cut.timestamp() * 1000),
        match_id="m1",
        fixture_id=1,
        kickoff_ms=int(ko.timestamp() * 1000),
        business_date="2027-01-02",
        parlay_formulas={"had": frozenset({"2x1"}), "hafu": frozenset({"2x1"})},
        markets={
            "had": jc_menu.MarketMenu(
                market_code="had",
                prices=had_prices,
                goal_line=None,
                sale_state="on_sale",
                single_eligible=True,
                parlay_eligible=True,
                last_seen_at=seen_ms,
                published_at=pub_ms,
                confirmations=2,
                confirmed_from=seen_ms - 120_000,
                content_hashes=("d1",),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=True,
                pool_status=jc.POOL_STATUS_SELLING,
            ),
            "hafu": jc_menu.MarketMenu(
                market_code="hafu",
                prices=hafu_prices,
                goal_line=None,
                sale_state="on_sale",
                single_eligible=True,
                parlay_eligible=True,
                last_seen_at=seen_ms,
                published_at=pub_ms,
                confirmations=2,
                confirmed_from=seen_ms - 120_000,
                content_hashes=("d1",),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=True,
                pool_status=jc.POOL_STATUS_SELLING,
            ),
        },
    )
    face = decision.OfficialFace(
        page=page, listing=listing, menu=menu, tier="tier1", competition="英超"
    )
    prev_bundle = pk.MarketQuotesBundle(
        fixture_key="1",
        decision_clock=cut - timedelta(minutes=15),
        salestop_utc=stop,
        quotes_1x2=(
            pk.Book1X2Quote("pinnacle", 1.75, 3.60, 4.80, cut - timedelta(minutes=16)),
            pk.Book1X2Quote("sbobet", 1.76, 3.55, 4.70, cut - timedelta(minutes=16)),
        ),
        quotes_ou=(
            pk.BookLineQuote("pinnacle", 2.5, 1.90, 1.96, cut - timedelta(minutes=16)),
            pk.BookLineQuote("sbobet", 2.5, 1.91, 1.95, cut - timedelta(minutes=16)),
        ),
    )
    curr_bundle = pk.MarketQuotesBundle(
        fixture_key="1",
        decision_clock=cut,
        salestop_utc=stop,
        quotes_1x2=(
            pk.Book1X2Quote("pinnacle", 2.45, 3.30, 2.85, cut - timedelta(minutes=1)),
            pk.Book1X2Quote("sbobet", 2.42, 3.32, 2.88, cut - timedelta(minutes=1)),
        ),
        quotes_ou=(
            pk.BookLineQuote("pinnacle", 2.5, 1.90, 1.96, cut - timedelta(minutes=1)),
            pk.BookLineQuote("sbobet", 2.5, 1.91, 1.95, cut - timedelta(minutes=1)),
        ),
    )
    prev_k = pk.solve_pricing_kernel(prev_bundle)
    curr_k = pk.solve_pricing_kernel(curr_bundle)
    ref = decision.Reference(
        pages={},
        kernel=curr_k,
        previous=prev_k,
        previous_pages={},
        prior_listing=prior_listing,
    )
    frame = decision._Frame(
        fid=1,
        cut=cut,
        face=face,
        reference=ref,
        cells={},
        policy=saleable.STRICT,
        version="v-test",
    )

    # Empty calibration MUST still report adverse risk on a 15m sharp drop.
    had_entry = frame.project("had", "h")
    assert had_entry.proof.adverse is True
    assert "adverse_move" in had_entry.value.reasons or (
        "adverse_selection_stale_trap" in had_entry.value.reasons
    )

    # Non-market ht_source MUST fast-skip hafu with zero diagnostic_reference.
    hafu_entry = frame.project("hafu", "hh")
    assert hafu_entry.value.status == "unpriced"
    assert "hafu_frozen_no_ht_anchor" in hafu_entry.value.reasons
    assert hafu_entry.value.diagnostic_reference is None
