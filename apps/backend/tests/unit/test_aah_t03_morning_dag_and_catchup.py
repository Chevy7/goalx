"""Tests for Ticket 03: morning 6-stage materialization DAG & topological catch-up."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from goalx_backend import cli, datasets, db, schedules, storage_schemas, tasks
from goalx_backend.config import Settings
from goalx_backend.data import publications
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct_deep, srct_remat
from goalx_backend.datasets import ScheduledJob
from goalx_backend.storage_layout import StorageLayout


def _stub_job(
    key: str,
    *,
    cron: str = "0 8 * * *",
    catchup: bool = True,
    catchup_after: tuple[str, ...] = (),
) -> ScheduledJob:
    return ScheduledJob(
        key=key,
        name="protocol-v1",
        job_name=key,
        cron=cron,
        timezone="Asia/Shanghai",
        func=lambda: {"ok": True},
        entrypoint="goalx_backend.flows:morning_materialize_flow",
        heavy=False,
        catchup=catchup,
        catchup_after=catchup_after,
    )


def test_topological_sort_orders_upstream_and_preserves_ties() -> None:
    """Seam 1: reversed registration still sorts strictly upstream-first."""
    observe = _stub_job(
        "identity-observe",
        catchup_after=(
            "srct-remat",
            "srct-deep-silver",
            "player-impact-remat",
            "identity-reconcile",
            "gold-rebuild",
        ),
    )
    gold = _stub_job(
        "gold-rebuild",
        catchup_after=(
            "srct-remat",
            "srct-deep-silver",
            "player-impact-remat",
            "identity-reconcile",
        ),
    )
    remat = _stub_job("srct-remat", catchup_after=("draw-results-sweep",))
    deep = _stub_job("srct-deep-silver", catchup_after=("srct-remat",))
    impact = _stub_job("player-impact-remat", catchup_after=("srct-deep-silver",))
    reconcile = _stub_job(
        "identity-reconcile", catchup_after=("srct-remat", "srct-deep-silver")
    )
    independent_a = _stub_job("ind-a")
    independent_b = _stub_job("ind-b")

    # Intentionally reversed relative to dependency order
    input_jobs = [
        observe,
        independent_b,
        gold,
        impact,
        reconcile,
        deep,
        independent_a,
        remat,
    ]
    ordered = schedules.topological_sort_catchup_jobs(input_jobs)
    keys = [j.key for j in ordered]

    # External dep "draw-results-sweep" is absent and must be ignored cleanly.
    assert set(keys) == {j.key for j in input_jobs}
    assert keys.index("srct-remat") < keys.index("srct-deep-silver")
    assert keys.index("srct-deep-silver") < keys.index("player-impact-remat")
    assert keys.index("srct-deep-silver") < keys.index("identity-reconcile")
    assert keys.index("srct-remat") < keys.index("identity-reconcile")
    assert keys.index("player-impact-remat") < keys.index("gold-rebuild")
    assert keys.index("identity-reconcile") < keys.index("gold-rebuild")
    assert keys.index("gold-rebuild") < keys.index("identity-observe")
    # Independent root jobs keep declaration order relative to each other and remat
    assert keys.index("ind-b") < keys.index("ind-a") < keys.index("srct-remat")


def test_topological_sort_rejects_self_loop_and_cycle() -> None:
    """Seam 1 boundary: illegal self-loop and 2-node cycle raise ValueError."""
    self_loop = _stub_job("self-a", catchup_after=("self-a",))
    with pytest.raises(ValueError, match=r"cycle|self-loop|self"):
        schedules.topological_sort_catchup_jobs([self_loop])

    cyc_a = _stub_job("cyc-a", catchup_after=("cyc-b",))
    cyc_b = _stub_job("cyc-b", catchup_after=("cyc-a",))
    with pytest.raises(ValueError, match="cycle"):
        schedules.topological_sort_catchup_jobs([cyc_a, cyc_b])


def test_detect_missed_jobs_returns_topological_order() -> None:
    """Seam 1: detect_missed_jobs sorts missed jobs by catchup_after."""
    observe = _stub_job(
        "identity-observe",
        cron="50 8 * * *",
        catchup_after=("gold-rebuild",),
    )
    gold = _stub_job(
        "gold-rebuild",
        cron="40 8 * * *",
        catchup_after=("srct-remat",),
    )
    remat = _stub_job("srct-remat", cron="10 8 * * *")

    # 2026-12-31 09:20 Asia/Shanghai == 01:20 UTC
    now_utc = datetime(2026, 12, 31, 1, 20, tzinfo=UTC)
    missed = schedules.detect_missed_jobs(now_utc, [observe, gold, remat], {})
    assert [j.key for j in missed] == [
        "srct-remat",
        "gold-rebuild",
        "identity-observe",
    ]


def test_schedule_registry_wires_morning_materialize_and_catchup_after(
    tmp_path: Path,
) -> None:
    """Registry wires morning-materialize at 08:05 and disables competing crons."""
    _ = tmp_path
    jobs = schedules.build_jobs()
    morning = jobs["morning-materialize"]
    assert morning.cron == "5 8 * * *"
    assert morning.timezone == "Asia/Shanghai"
    assert morning.name == "protocol-v1"
    assert morning.job_name == "morning-materialize"
    assert morning.entrypoint == "goalx_backend.flows:morning_materialize_flow"
    assert morning.heavy is False  # v4 Ticket 02: parent spawns per-stage workers
    assert morning.catchup is True
    assert morning.catchup_after == ("draw-results-sweep",)
    assert "morning-materialize" in schedules.RESUME_DEPLOYMENTS

    assert jobs["identity-reconcile"].cron == "15 13 * * *"
    assert "identity-reconcile" in schedules.RESUME_DEPLOYMENTS
    assert jobs["anchor-sentinel-weekly"].catchup_after == ("morning-materialize",)
    assert jobs["h8-drift-weekly"].catchup_after == ("morning-materialize",)

    by_name = {spec.name: spec for spec in datasets.DATASETS}
    for name in (
        "srct-remat",
        "srct-deep-silver",
        "gold-rebuild",
        "identity-observe",
        "player-impact-remat",
    ):
        assert by_name[name].resume is False, name
        assert name not in schedules.RESUME_DEPLOYMENTS
        assert name in schedules.DEAD_DEPLOYMENTS

    assert by_name["player-impact-remat"].cli is True
    assert by_name["player-impact-remat"].heavy is True
    assert by_name["player-impact-remat"].catchup is True
    assert by_name["srct-deep-silver"].catchup_after == (
        "morning-materialize",
        "srct-remat",
    )
    assert by_name["player-impact-remat"].catchup_after == (
        "morning-materialize",
        "srct-deep-silver",
    )
    assert by_name["identity-reconcile"].catchup_after == (
        "morning-materialize",
        "srct-remat",
        "srct-deep-silver",
    )
    assert by_name["gold-rebuild"].catchup_after == (
        "morning-materialize",
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "identity-reconcile",
    )
    assert by_name["identity-observe"].catchup_after == (
        "morning-materialize",
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "identity-reconcile",
        "gold-rebuild",
    )

    # Subset --only identity-reconcile,morning-materialize MUST order morning first
    subset_sorted = schedules.topological_sort_catchup_jobs(
        [jobs["identity-reconcile"], jobs["morning-materialize"]]
    )
    assert [j.key for j in subset_sorted] == [
        "morning-materialize",
        "identity-reconcile",
    ]


def _write_deep_silver_parquet(store: CorpusStore, *, sid: str = "9001") -> None:
    """Write minimal zero-odds Silver Parquet tables for one completed match."""
    con = duckdb.connect(":memory:")
    try:
        fu_dir = store.silver_path("srct", "fixture_universe")
        lu_dir = store.silver_path("srct", "srct_lineups_deep")
        hs_dir = store.silver_path("srct", "srct_half_stats")
        ev_dir = store.silver_path("srct", "srct_match_events")
        for d in (fu_dir, lu_dir, hs_dir, ev_dir):
            d.mkdir(parents=True, exist_ok=True)
        con.execute(
            f"""
            COPY (
                SELECT '{sid}'::VARCHAR AS sid,
                       '英超'::VARCHAR AS league,
                       TIMESTAMP '2026-12-30 15:00:00' AS kickoff,
                       'Arsenal'::VARCHAR AS home,
                       'Chelsea'::VARCHAR AS away,
                       2::SMALLINT AS home_goals,
                       0::SMALLINT AS away_goals
            ) TO '{fu_dir / "part-0.parquet"}' (FORMAT PARQUET)
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT '{sid}'::VARCHAR AS sid,
                       'home'::VARCHAR AS side,
                       't1'::VARCHAR AS team_id,
                       '4-3-3'::VARCHAR AS formation,
                       TRUE AS is_starter,
                       'FW'::VARCHAR AS position,
                       FALSE AS is_predicted,
                       'p_home_1'::VARCHAR AS player_id,
                       'Striker H'::VARCHAR AS player_name,
                       25::SMALLINT AS age,
                       50.0::DOUBLE AS expected_value,
                       0.5::DOUBLE AS site_x,
                       0.8::DOUBLE AS site_y,
                       '2026-12-30T14:00:00+00:00'::VARCHAR AS fetched_at
                UNION ALL
                SELECT '{sid}'::VARCHAR, 'away'::VARCHAR, 't2'::VARCHAR,
                       '4-4-2'::VARCHAR, TRUE, 'MF'::VARCHAR, FALSE,
                       'p_away_1'::VARCHAR, 'Mid A'::VARCHAR, 26::SMALLINT,
                       35.0::DOUBLE, 0.5::DOUBLE, 0.5::DOUBLE,
                       '2026-12-30T14:00:00+00:00'::VARCHAR
            ) TO '{lu_dir / "part-0.parquet"}' (FORMAT PARQUET)
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT '{sid}'::VARCHAR AS sid,
                       'full'::VARCHAR AS period,
                       1.9::DOUBLE AS home_npxg,
                       0.4::DOUBLE AS away_npxg,
                       2.1::DOUBLE AS home_xg,
                       0.5::DOUBLE AS away_xg,
                       0::SMALLINT AS home_red_minutes,
                       0::SMALLINT AS away_red_minutes
            ) TO '{hs_dir / "part-0.parquet"}' (FORMAT PARQUET)
            """
        )
        con.execute(
            f"""
            COPY (
                SELECT '{sid}'::VARCHAR AS sid,
                       1::INTEGER AS event_idx,
                       23::SMALLINT AS minute,
                       0::SMALLINT AS injury_minute,
                       'home'::VARCHAR AS side,
                       'goal'::VARCHAR AS kind,
                       'p_home_1'::VARCHAR AS player_id,
                       'Striker H'::VARCHAR AS player_name,
                       '{{}}'::VARCHAR AS detail_json,
                       '2026-12-30T17:00:00+00:00'::VARCHAR AS fetched_at
                UNION ALL
                SELECT '{sid}'::VARCHAR, 2::INTEGER, 67::SMALLINT, 0::SMALLINT,
                       'home'::VARCHAR, 'goal'::VARCHAR, 'p_home_1'::VARCHAR,
                       'Striker H'::VARCHAR, '{{}}'::VARCHAR,
                       '2026-12-30T17:00:00+00:00'::VARCHAR
            ) TO '{ev_dir / "part-0.parquet"}' (FORMAT PARQUET)
            """
        )
    finally:
        con.close()


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
    )
    conn = db.connect(settings.db_path)
    try:
        db.migrate(conn)
    finally:
        conn.close()
    return settings


def _write_gold_parquet_stub(corpus_root: Path, *, sid: str = "9001") -> None:
    gold_dir = corpus_root / "gold" / "goalx" / "match_features"
    gold_dir.mkdir(parents=True, exist_ok=True)
    gcon = duckdb.connect(":memory:")
    try:
        gcon.execute(
            f"""
            COPY (
                SELECT '{sid}'::VARCHAR AS sid,
                       TIMESTAMP '2026-12-30 15:00:00' AS kickoff,
                       1550.0::DOUBLE AS elo_home_pre,
                       'srct'::VARCHAR AS xg_source
            ) TO '{gold_dir / "part-0.parquet"}' (FORMAT PARQUET)
            """
        )
    finally:
        gcon.close()


def _install_morning_dag_fakes(
    monkeypatch: pytest.MonkeyPatch,
    call_order: list[str],
    saw_impact_in_gold: list[int],
) -> None:
    def _forbid_pool(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("ProcessPoolExecutor must not be nested in morning DAG")

    def _fake_remat(
        _store: CorpusStore,
        *,
        full: bool = False,
        allow_full: bool = True,
        lock_held: bool = False,
        **_kwargs: object,
    ) -> srct_remat.RematReport:
        assert lock_held is True
        _ = (full, allow_full)
        call_order.append("srct-remat")
        return srct_remat.RematReport(
            built_at="2026-12-31T00:05:01+00:00",
            mode="incremental",
            new_raw={"odds": 2},
        )

    def _fake_deep(store: CorpusStore) -> srct_deep.SilverDeepReport:
        call_order.append("srct-deep-silver")
        _write_deep_silver_parquet(store, sid="9001")
        return srct_deep.SilverDeepReport(
            sids_scanned=1,
            half_stats_rows=1,
            events_rows=2,
            lineups_rows=2,
            built_at="2026-12-31T00:05:05+00:00",
        )

    orig_impact = tasks.player_impact_remat_run

    def _spy_impact(
        *,
        lookback_days: int = 90,
        lock_held: bool = False,
        settings: Settings | None = None,
    ) -> dict[str, object]:
        assert lock_held is True
        call_order.append("player-impact-remat")
        return orig_impact(
            lookback_days=lookback_days, lock_held=lock_held, settings=settings
        )

    def _fake_identity(
        resolved: Settings, *, lock_held: bool = False
    ) -> dict[str, object]:
        assert lock_held is True
        call_order.append("identity-reconcile")
        tasks._record_publication(
            resolved,
            publications.IDENTITY_DATASET,
            status=publications.STATUS_BUILT,
            note="noop",
            inputs={"mode": "noop"},
            reads=1,
            new=0,
        )
        return {"mode": "build", "catalog": {"mode": "noop"}}

    def _fake_gold_segments(
        *,
        settings: Settings | None = None,
        lock_held: bool = False,
        spawn_segments: bool = True,
    ) -> dict[str, object]:
        assert settings is not None
        assert lock_held is True
        assert spawn_segments is False
        call_order.append("gold-rebuild")
        conn = db.connect(settings.db_path, readonly=True)
        try:
            row = conn.execute(
                "SELECT count(*) FROM srct_player_impact WHERE sid = '9001'"
            ).fetchone()
            cnt = int(row[0])
        finally:
            conn.close()
        saw_impact_in_gold.append(cnt)
        val, deferred = tasks._segment_in_child_or_defer(
            lambda _s: {"in_process": True},
            settings,
            "market",
            {},
            spawn_segments=False,
        )
        assert deferred is None
        assert val == {"in_process": True}
        _write_gold_parquet_stub(settings.corpus_root, sid="9001")
        return {
            "market": {"rows": 1},
            "gold": {
                "rows": 1,
                "built_at": "2026-12-31T00:05:20+00:00",
                "duckdb": "ok",
            },
        }

    def _fake_observe(
        *, settings: Settings | None = None, now: datetime | None = None
    ) -> dict[str, object]:
        _ = (settings, now)
        call_order.append("identity-observe")
        return {"complete": True, "gates": {"missed_runs": 0}}

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", _forbid_pool)
    monkeypatch.setattr(srct_remat, "run_remat", _fake_remat)
    monkeypatch.setattr(srct_deep, "srct_deep_needs_rebuild", lambda _s: True)
    monkeypatch.setattr(srct_deep, "build_srct_deep_silver", _fake_deep)
    monkeypatch.setattr(
        tasks.corpus_duckdb,
        "build_corpus_duckdb",
        lambda s: s.root / "corpus.duckdb",
    )
    monkeypatch.setattr(tasks, "player_impact_remat_run", _spy_impact)
    monkeypatch.setattr(tasks, "_identity_reconcile_run", _fake_identity)
    monkeypatch.setattr(tasks, "_gold_rebuild_segments", _fake_gold_segments)
    monkeypatch.setattr(tasks, "identity_observe_run", _fake_observe)


def test_morning_materialize_runs_6_stages_populates_impact_and_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 2: 6 stages run in one lock; fresh deep silver flows into impact & gold."""
    settings = _make_settings(tmp_path)
    call_order: list[str] = []
    saw_impact_in_gold: list[int] = []
    _install_morning_dag_fakes(monkeypatch, call_order, saw_impact_in_gold)

    result = tasks.morning_materialize_run(
        settings=settings,
        now=datetime(2026, 12, 31, 0, 5, tzinfo=UTC),
    )

    assert result["mode"] == "completed"
    assert result["lock_busy"] is None
    assert result["deferred_upstream"] == {}
    assert result["failed_stages"] == []
    assert call_order == [
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "identity-reconcile",
        "gold-rebuild",
        "identity-observe",
    ]
    assert saw_impact_in_gold == [2]

    conn = db.connect(settings.db_path, readonly=True)
    try:
        pubs = publications.latest_publications(conn)
        impact_rows = conn.execute(
            "SELECT sid, player_id FROM srct_player_impact ORDER BY player_id"
        ).fetchall()
    finally:
        conn.close()

    assert [(str(r[0]), str(r[1])) for r in impact_rows] == [
        ("9001", "p_away_1"),
        ("9001", "p_home_1"),
    ]
    for dataset_key in (
        publications.SRCT_REMAT_DATASET,
        publications.SRCT_DEEP_SILVER_DATASET,
        publications.PLAYER_IMPACT_DATASET,
        publications.IDENTITY_DATASET,
        publications.GOLD_DATASET,
    ):
        assert dataset_key in pubs, dataset_key
        assert pubs[dataset_key]["status"] == publications.STATUS_BUILT, dataset_key


def test_morning_materialize_deferred_upstream_preserves_artifact_and_observes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 2 boundary: deferred upstream marks downstream deferred_upstream:<stage>,
    never overwrites on-disk good Gold artifact, and still runs identity-observe.
    """
    settings = _make_settings(tmp_path)
    gold_meta = settings.corpus_root / "gold" / "srct" / "match_features" / "_meta.json"
    gold_meta.parent.mkdir(parents=True, exist_ok=True)
    sentinel_body = json.dumps({"built_at": "2026-12-30T00:40:00+00:00", "rows": 42})
    gold_meta.write_text(sentinel_body, encoding="utf-8")

    invoked: list[str] = []

    def _deferred_remat(
        store: CorpusStore,
        *,
        full: bool = False,
        allow_full: bool = True,
        lock_held: bool = False,
        **_kwargs: object,
    ) -> srct_remat.RematReport:
        _ = (store, full, allow_full, lock_held)
        invoked.append("srct-remat")
        return srct_remat.RematReport(
            built_at="2026-12-31T00:05:01+00:00",
            mode="deferred",
            degraded=["full_deferred_low_disk: 1.2GiB"],
        )

    def _should_not_run(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise AssertionError("downstream builder must not run when upstream deferred")

    def _fake_observe(
        *, settings: Settings | None = None, now: datetime | None = None
    ) -> dict[str, object]:
        _ = (settings, now)
        invoked.append("identity-observe")
        return {"complete": True, "green": False, "reason": "upstream_deferred"}

    monkeypatch.setattr(srct_remat, "run_remat", _deferred_remat)
    monkeypatch.setattr(tasks, "srct_deep_silver_run", _should_not_run)
    monkeypatch.setattr(tasks, "player_impact_remat_run", _should_not_run)
    monkeypatch.setattr(tasks, "identity_reconcile_run", _should_not_run)
    monkeypatch.setattr(tasks, "gold_rebuild", _should_not_run)
    monkeypatch.setattr(tasks, "identity_observe_run", _fake_observe)

    result = tasks.morning_materialize_run(settings=settings)
    assert result["mode"] == "deferred"
    assert invoked == ["srct-remat", "identity-observe"]
    assert gold_meta.read_text(encoding="utf-8") == sentinel_body

    conn = db.connect(settings.db_path, readonly=True)
    try:
        pubs = publications.latest_publications(conn)
    finally:
        conn.close()

    def _deferred_status(ds: str) -> tuple[str, str]:
        row = pubs[ds]
        return str(row["status"]), str(row["note"])

    def_st = publications.STATUS_DEFERRED
    assert pubs[publications.SRCT_REMAT_DATASET]["status"] == def_st
    assert _deferred_status(publications.SRCT_DEEP_SILVER_DATASET) == (
        def_st,
        "deferred_upstream:srct-remat",
    )
    assert _deferred_status(publications.PLAYER_IMPACT_DATASET) == (
        def_st,
        "deferred_upstream:srct-deep-silver",
    )
    assert _deferred_status(publications.IDENTITY_DATASET) == (
        def_st,
        "deferred_upstream:srct-remat",
    )
    assert _deferred_status(publications.GOLD_DATASET) == (
        def_st,
        "deferred_upstream:srct-remat",
    )
    assert result["observe"] == {
        "complete": True,
        "green": False,
        "reason": "upstream_deferred",
    }


def test_segment_helper_skips_nested_pool_in_child_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spawned worker children must execute segment work directly in-process."""
    settings = _make_settings(tmp_path)
    monkeypatch.setattr(tasks, "_in_child_process", lambda: True)

    def _forbid_pool(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("nested ProcessPoolExecutor forbidden inside child")

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", _forbid_pool)
    out, deferred = tasks._segment_in_child_or_defer(
        lambda _s: {"direct": True},
        settings,
        "gold",
        {},
        spawn_segments=True,
    )
    assert deferred is None
    assert out == {"direct": True}


def test_sleep_wakeup_catchup_runs_upstream_before_observe(tmp_path: Path) -> None:
    """Seam 2: 07:50 -> 09:20 CST wakeup runs upstream builds before observe."""
    store = CorpusStore(tmp_path / "corpus")
    # 07:50 CST == 2026-12-30T23:50Z; 09:20 CST == 2026-12-31T01:20Z
    wall = [datetime(2026, 12, 30, 23, 50, tzinfo=UTC)]
    mono = [100.0]
    order: list[str] = []
    published: set[str] = set()
    observe_saw_green: list[bool] = []

    def _make_build(name: str):
        def _run() -> dict[str, object]:
            order.append(name)
            published.add(name)
            return {"ok": True}

        return _run

    def _run_observe() -> dict[str, object]:
        order.append("identity-observe")
        observe_saw_green.append(
            {
                "srct-remat",
                "srct-deep-silver",
                "player-impact-remat",
                "identity-reconcile",
                "gold-rebuild",
            }
            <= published
        )
        return {"ok": True}

    jobs = [
        ScheduledJob(
            key="identity-observe",
            name="protocol-v1",
            job_name="identity-observe",
            cron="50 8 * * *",
            timezone="Asia/Shanghai",
            func=_run_observe,
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
            catchup_after=(
                "srct-remat",
                "srct-deep-silver",
                "player-impact-remat",
                "identity-reconcile",
                "gold-rebuild",
            ),
        ),
        ScheduledJob(
            key="gold-rebuild",
            name="protocol-v1",
            job_name="gold-rebuild",
            cron="40 8 * * *",
            timezone="Asia/Shanghai",
            func=_make_build("gold-rebuild"),
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
            catchup_after=(
                "srct-remat",
                "srct-deep-silver",
                "player-impact-remat",
                "identity-reconcile",
            ),
        ),
        ScheduledJob(
            key="player-impact-remat",
            name="protocol-v1",
            job_name="player-impact-remat",
            cron="5 8 * * *",
            timezone="Asia/Shanghai",
            func=_make_build("player-impact-remat"),
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
            catchup_after=("srct-deep-silver",),
        ),
        ScheduledJob(
            key="identity-reconcile",
            name="protocol-v1",
            job_name="identity-reconcile",
            cron="15 8 * * *",
            timezone="Asia/Shanghai",
            func=_make_build("identity-reconcile"),
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
            catchup_after=("srct-remat", "srct-deep-silver"),
        ),
        ScheduledJob(
            key="srct-deep-silver",
            name="protocol-v1",
            job_name="srct-deep-silver",
            cron="55 8 * * *",
            timezone="Asia/Shanghai",
            func=_make_build("srct-deep-silver"),
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
            catchup_after=("srct-remat",),
        ),
        ScheduledJob(
            key="srct-remat",
            name="protocol-v1",
            job_name="srct-remat",
            cron="10 8 * * *",
            timezone="Asia/Shanghai",
            func=_make_build("srct-remat"),
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            catchup=True,
        ),
    ]

    async def _run() -> None:
        sched = schedules.EmbeddedScheduler(
            jobs,
            store,
            auto_catchup=False,
            run_heavy_in_subprocess=False,
            now_fn=lambda: wall[0],
            monotonic_fn=lambda: mono[0],
        )
        await sched.check_wakeup()
        wall[0] = wall[0] + timedelta(minutes=90)  # 07:50 -> 09:20 CST
        mono[0] = mono[0] + 5.0
        jump = await sched.check_wakeup()
        assert jump > 60.0

    try:
        asyncio.run(_run())
    finally:
        store.close()

    assert observe_saw_green == [True]
    assert order[-1] == "identity-observe"
    assert order.index("srct-remat") < order.index("srct-deep-silver")
    assert order.index("srct-deep-silver") < order.index("player-impact-remat")
    assert order.index("player-impact-remat") < order.index("gold-rebuild")
    assert order.index("identity-reconcile") < order.index("gold-rebuild")
    assert order.index("gold-rebuild") < order.index("identity-observe")


def test_player_impact_remat_cli_parses() -> None:
    """Standalone CLI subcommand ``goalx player-impact-remat`` parses cleanly."""
    parser = cli.build_parser()
    default_args = parser.parse_args(["player-impact-remat"])
    assert default_args.lookback_days == 90
    custom_args = parser.parse_args(["player-impact-remat", "--lookback-days", "60"])
    assert custom_args.lookback_days == 60


def test_morning_materialize_and_player_impact_write_catalog_in_v2_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v2 five-domain layout: player_impact_remat & morning DAG write catalog peer."""
    layout = StorageLayout(
        state_root=tmp_path / "state",
        lake_root=tmp_path / "lake",
    )
    storage_schemas.init_storage_v2(layout)
    settings = Settings(
        _env_file=None,
        state_root=layout.state_root,
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_root,
    )
    store = CorpusStore(settings.corpus_root)
    try:
        store.ensure_tree()
        _write_deep_silver_parquet(store, sid="9001")
    finally:
        store.close()

    standalone = tasks.player_impact_remat_run(settings=settings)
    assert standalone["mode"] == "built"
    assert int(str(standalone["rows_written"])) == 2

    call_order: list[str] = []
    saw_impact_in_gold: list[int] = []
    _install_morning_dag_fakes(monkeypatch, call_order, saw_impact_in_gold)

    result = tasks.morning_materialize_run(
        settings=settings,
        now=datetime(2026, 12, 31, 0, 5, tzinfo=UTC),
    )
    assert result["mode"] == "completed"
    assert saw_impact_in_gold == [2]

    cat = db.connect_catalog(layout.catalog_db_path, readonly=True)
    try:
        rows = cat.execute(
            "SELECT sid, player_id FROM srct_player_impact ORDER BY player_id"
        ).fetchall()
    finally:
        cat.close()
    assert [(str(r[0]), str(r[1])) for r in rows] == [
        ("9001", "p_away_1"),
        ("9001", "p_home_1"),
    ]


@pytest.mark.parametrize(
    ("fault", "expected_mode"),
    [
        ("gold_deferred", "deferred"),
        ("gold_failed", "failed"),
        ("observe_failed", "failed"),
        ("observe_deferred", "deferred"),
    ],
)
def test_morning_materialize_reports_honest_mode_on_terminal_stage_issues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    expected_mode: str,
) -> None:
    """Seam 2 honesty: mode is never 'completed' when gold or observe defers/fails."""
    settings = _make_settings(tmp_path)
    call_order: list[str] = []
    saw_impact_in_gold: list[int] = []
    _install_morning_dag_fakes(monkeypatch, call_order, saw_impact_in_gold)

    if fault == "gold_deferred":
        monkeypatch.setattr(
            tasks,
            "gold_rebuild",
            lambda **_kwargs: {"deferred": "deferred_low_headroom: 2.0GiB"},
        )
    elif fault == "gold_failed":

        def _boom_gold(**_kwargs: object) -> dict[str, object]:
            raise RuntimeError("gold boom")

        monkeypatch.setattr(tasks, "gold_rebuild", _boom_gold)
    elif fault == "observe_failed":

        def _boom_observe(**_kwargs: object) -> dict[str, object]:
            raise RuntimeError("observe boom")

        monkeypatch.setattr(tasks, "identity_observe_run", _boom_observe)
    elif fault == "observe_deferred":
        monkeypatch.setattr(
            tasks,
            "identity_observe_run",
            lambda **_kwargs: {"mode": "deferred", "reason": "upstream_busy"},
        )

    result = tasks.morning_materialize_run(
        settings=settings,
        now=datetime(2026, 12, 31, 0, 5, tzinfo=UTC),
    )
    assert result["mode"] == expected_mode
    assert result["mode"] != "completed"


def _seed_day_d_observe_env(settings: Settings) -> None:
    """Seed minimal Day D (2026-12-30) research face, Silver views & sync runs."""
    rconn = db.connect_research(settings.research_db_path)
    try:
        rconn.execute(
            "INSERT INTO jc_srct_catalog_state"
            " (id, input_fingerprint, last_run_at, last_build_at, stats)"
            " VALUES (1, 'fp', '2026-12-30T00:05:25+00:00',"
            " '2026-12-30T00:05:25+00:00', ?)",
            ('{"face_version": "jc_srct_catalog_v8"}',),
        )
        rconn.commit()
    finally:
        rconn.close()

    store = CorpusStore(settings.corpus_root)
    try:
        _write_deep_silver_parquet(store, sid="9001")
        dc_dir = store.silver_path("srct", "day_catalog")
        dc_dir.mkdir(parents=True, exist_ok=True)
        jc_dir = store.silver_path("jc", "jc_sp_change_event")
        jc_dir.mkdir(parents=True, exist_ok=True)
        dcon = duckdb.connect(":memory:")
        try:
            dcon.execute(
                f"COPY (SELECT '9001'::VARCHAR AS sid, '英超'::VARCHAR AS league)"
                f" TO '{dc_dir / 'part-0.parquet'}' (FORMAT PARQUET)"
            )
            dcon.execute(
                f"COPY (SELECT 'had'::VARCHAR AS playtype, '0'::VARCHAR AS match_id"
                f" WHERE FALSE) TO '{jc_dir / 'data.parquet'}' (FORMAT PARQUET)"
            )
        finally:
            dcon.close()
        store.record_night_summary(
            {
                "night_date": "2026-12-30",
                "started_at": "2026-12-29T17:00:02+00:00",
                "ended_at": "2026-12-29T17:20:00+00:00",
                "stop_reason": "caught_up",
                "dates_attempted": 1,
                "dates_done": 1,
                "dates_not_found": 0,
                "pending_before": 1,
                "pending_after": 0,
                "requests": 10,
                "raw_new": 2,
                "parsed_ok": 2,
                "bronze_repaired": 0,
                "xg_matches": 1,
                "parse_failed_count": 0,
                "failed_count": 0,
                "failed_json": "[]",
                "budget_cap": 3000,
            }
        )
    finally:
        store.close()

    conn = db.connect(settings.db_path)
    try:
        conn.execute(
            """
            INSERT INTO draw_sync_runs
                (source, observed_at, business_dates, pages, fetched, imported,
                 unchanged, unmatched, pending_manual, parse_version, created_at)
            VALUES ('sporttery', '2026-12-30T10:00:00+00:00', '["2026-12-30"]', 1,
                    5, 2, 3, 0, '[]', 'v1', '2026-12-30T10:00:00+00:00')
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_morning_materialize_0805_real_d_plus_1_identity_observe_green(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-R1 Seam 2: D 日 08:05 流建成落账后，次晨真实封账须 100% 绿灯归槽。"""
    from goalx_backend.data import identity_ledger

    settings = _make_settings(tmp_path)
    _seed_day_d_observe_env(settings)

    # Wire morning_materialize_run publishing at realistic 08:05:04 .. 08:13:20 CST
    call_order: list[str] = []
    saw_impact_in_gold: list[int] = []
    real_observe = tasks.identity_observe_run
    _install_morning_dag_fakes(monkeypatch, call_order, saw_impact_in_gold)
    monkeypatch.setattr(tasks, "identity_observe_run", real_observe)

    pub_timestamps = iter(
        [
            "2026-12-30T00:05:04+00:00",  # srct-remat @ 08:05:04 CST (< old 08:10!)
            "2026-12-30T00:05:10+00:00",  # srct-deep-silver @ 08:05:10 CST
            "2026-12-30T00:05:15+00:00",  # player-impact-remat @ 08:05:15 CST
            "2026-12-30T00:05:25+00:00",  # morning identity-reconcile @ 08:05:25 CST
            "2026-12-30T00:13:20+00:00",  # gold-rebuild @ 08:13:20 CST (< old 08:40!)
        ]
    )
    monkeypatch.setattr(
        publications,
        "utc_now_iso",
        lambda: next(pub_timestamps, "2026-12-30T05:15:12+00:00"),
    )

    day_d_result = tasks.morning_materialize_run(
        settings=settings,
        now=datetime(2026, 12, 30, 0, 14, tzinfo=UTC),
    )
    assert day_d_result["mode"] == "completed"

    # Afternoon 13:15 CST (05:15 UTC) scheduled identity-reconcile beat on Day D
    conn = db.connect(settings.db_path)
    try:
        publications.record_publication(
            conn,
            publications.IDENTITY_DATASET,
            status=publications.STATUS_BUILT,
            ran_at="2026-12-30T05:15:12+00:00",
            inputs={"reads": 10, "new": 0},
        )
    finally:
        conn.close()

    # D+1 (2026-12-31 08:18 CST): run REAL identity_observe_run sealing Day D
    d_plus_1_evidence = real_observe(
        settings=settings,
        now=datetime(2026, 12, 31, 0, 18, tzinfo=UTC),
    )
    assert d_plus_1_evidence["business_date"] == "2026-12-30"
    assert d_plus_1_evidence["complete"] is True, d_plus_1_evidence.get("errors")
    assert d_plus_1_evidence["gates"]["missed_required_runs"] == 0, d_plus_1_evidence[
        "runs"
    ]
    assert all(v == 0 for v in d_plus_1_evidence["gates"].values()), d_plus_1_evidence[
        "gates"
    ]
    assert identity_ledger.ledger_problems(d_plus_1_evidence) == []

    run_by_task = {r["task"]: r for r in d_plus_1_evidence["runs"]["runs"]}
    for task_name, expected_ran_at in (
        ("srct-remat", "2026-12-30T00:05:04+00:00"),
        ("gold-rebuild", "2026-12-30T00:13:20+00:00"),
    ):
        assert run_by_task[task_name]["outcome"] == "success"
        assert run_by_task[task_name]["ticks"][0]["at"] == "2026-12-30T00:05:00+00:00"
        assert run_by_task[task_name]["ticks"][0]["ran_at"] == expected_ran_at
