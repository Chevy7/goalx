"""GoalX v4.0.1 Ticket 02 Seam 1 regression tests (`Ex-H2`).

Covers five-domain v2 writable peer mounts (`R-02`), retired v1 table CLI guards
and `hist_matches` Parquet fingerprints (`R-09`), Polars Silver compaction lock
and crash-residue self-healing (`R-10`), `/today` reference DB cache signature &
EmbeddedScheduler shutdown race (`R-11`), and canonical PricingValuation
calibration artifact tag provenance (`R-16`).
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import sqlite3
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
from fastapi.testclient import TestClient

from goalx_backend import cli, db, schedules, storage_schemas, tasks
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    fingerprint,
    results,
    silver_compaction,
    tm_player_identity,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.datasets import ScheduledJob
from goalx_backend.main import create_app
from goalx_backend.modelling import calibrated
from goalx_backend.storage_layout import StorageLayout


def _init_v2_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[StorageLayout, Settings]:
    state_root = tmp_path / "v2state"
    lake_root = tmp_path / "v2lake"
    obs_dir = tmp_path / "observations"
    layout = StorageLayout(
        state_root=state_root,
        lake_root=lake_root,
        observations_dir=obs_dir,
    )
    storage_schemas.init_storage_v2(layout)
    monkeypatch.delenv("GOALX_STATE_ROOT", raising=False)
    monkeypatch.delenv("GOALX_STORAGE_MODE", raising=False)
    monkeypatch.setenv("GOALX_DB_PATH", str(layout.workstation_db_path))
    monkeypatch.setenv("GOALX_RESEARCH_DB_PATH", str(layout.catalog_db_path))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(lake_root))
    monkeypatch.setenv("GOALX_OBSERVATIONS_DIR", str(obs_dir))
    settings = get_settings()
    assert settings.state_root == Path("data")
    return layout, settings


def _mock_lottery_gov_client() -> httpx.Client:
    index_html = (
        "<html><body><ul class='list-unstyled'><li class='clearfix'>"
        "<div class='float-left'><a href='/xxgk/tzggz/20261111/10056554.html'>"
        "即开型体育彩票公告</a></div>"
        "<div class='float-right color-999'>(2026-11-11)</div>"
        "</li></ul></body></html>"
    )
    zctz_html = (
        "<html><body><ul><li class='clearfix'><p>"
        "<a href='/xxgk/tzgg/zctz/20261110/10056529.html'>竞猜场次安排通知</a></p>"
        "<span class='news-date fs-12'>(2026-11-10)</span></li></ul></body></html>"
    )
    pages = {
        "https://www.lottery.gov.cn/xxgk/tzgg/index.html": index_html,
        "https://www.lottery.gov.cn/xxgk/tzgg/zctz/": zctz_html,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=pages[str(request.url)].encode("utf-8"), request=request
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ex_h2_v2_weekly_monitors_and_edge_scan_write_catalog_observations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ex-H2.1a: h8_drift_weekly, lottery_ann_weekly, and edge-scan write to catalog."""
    layout, settings = _init_v2_settings(tmp_path, monkeypatch)

    # Seed minimal reference fixture + finding row in workstation for --mark test.
    wp = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp_id = fx_store.upsert_competition(wp, "英超")
        home_id = fx_store.upsert_team(wp, "阿森纳")
        away_id = fx_store.upsert_team(wp, "切尔西")
        fid = fx_store.upsert_fixture(
            wp, comp_id, "2026-11-14T15:00:00+00:00", home_id, away_id
        )
        wp.execute(
            "INSERT INTO match_codes (fixture_id, kind, business_date, code) "
            "VALUES (?, 'jingcai', '2026-11-14', '周六001')",
            (fid,),
        )
        wp.execute(
            "INSERT INTO edge_findings "
            "(scanner, segment_key, metric_value, n, se, window, status, found_at) "
            "VALUES ('s1', 'p10-20:d', 0.05, 120, 0.02, '2026-11-14', 'new', "
            "'2026-11-15T00:00:00+00:00')"
        )
        wp.commit()
    finally:
        wp.close()

    def _empty_jc_face() -> tuple[
        list[Any], list[tuple[float, float, float]], list[Any], dict[str, int]
    ]:
        return [], [], [], {"n_win": 0, "n_base": 0}

    h8_res = tasks.h8_drift_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=datetime(2026, 11, 16, 1, 10, tzinfo=UTC),
        close_rows=lambda: [],
        jc_face=_empty_jc_face,
    )
    assert h8_res["window_key"] == "2026-W46"

    lot_res = tasks.lottery_ann_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=datetime(2026, 11, 17, 1, 30, tzinfo=UTC),
        client=_mock_lottery_gov_client(),
        payloads=[],
    )
    assert lot_res["window_key"] == "2026-W46"

    rc = cli.main(["edge-scan", "--no-corpus", "--window-end", "2026-11-14"])
    assert rc == 0
    scan_out = json.loads(capsys.readouterr().out)
    assert scan_out["business_date"] == "2026-11-14"

    rc_mark = cli.main(["edge-scan", "--mark", "s1,p10-20:d,dead"])
    assert rc_mark == 0
    mark_out = json.loads(capsys.readouterr().out)
    assert mark_out["updated"] == 1

    # Verify rows actually landed in catalog.sqlite's edge_observations.
    cat_ro = db.connect_domain("catalog", layout.catalog_db_path, readonly=True)
    try:
        scanners = {
            str(r[0])
            for r in cat_ro.execute(
                "SELECT DISTINCT scanner FROM edge_observations"
            ).fetchall()
        }
        assert {"h8", "jc-overround", "league-mix", "s1"} <= scanners
    finally:
        cat_ro.close()

    # Invariant: ReadOnlyDbDep / readonly v2 workstation connection keeps all 3 DBs RO.
    ro_conn = db.connect(layout.workstation_db_path, readonly=True)
    try:
        for bad_sql in (
            "DELETE FROM edge_findings",
            "DELETE FROM teams",
            "DELETE FROM edge_observations",
        ):
            with pytest.raises(sqlite3.OperationalError):
                ro_conn.execute(bad_sql)
    finally:
        ro_conn.close()


def test_ex_h2_parquet_hist_matches_fingerprint_and_retired_v1_cli_guards(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ex-H2.1b: hist_matches Parquet fingerprint & retired v1 CLI guards."""
    layout, _settings = _init_v2_settings(tmp_path, monkeypatch)

    def _hist_row(
        match_date: str, home: str, away: str, fthg: int, ftag: int, ftr: str
    ) -> dict[str, Any]:
        return {
            "competition": "E0",
            "season": "2025-26",
            "match_date": match_date,
            "home_team": home,
            "away_team": away,
            "fthg": fthg,
            "ftag": ftag,
            "ftr": ftr,
            "psc_home": 1.85,
            "psc_draw": 3.60,
            "psc_away": 4.20,
            "avgc_home": 1.82,
            "avgc_draw": 3.55,
            "avgc_away": 4.10,
        }

    conn = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        assert db.table_exists(conn, "hist_matches") is False
        inserted = results.upsert_hist_matches(
            conn,
            [
                _hist_row("2026-01-10", "Arsenal", "Chelsea", 2, 1, "H"),
                _hist_row("2026-01-17", "Liverpool", "Everton", 1, 1, "D"),
            ],
        )
        assert inserted == 2
        pq_path = results.hist_matches_parquet_path(conn)
        assert pq_path is not None
        assert pq_path.is_file()

        fp1 = fingerprint.table_fingerprints(conn)
        fp2 = fingerprint.table_fingerprints(conn)
        assert "hist_matches" in fp1
        assert fp1["hist_matches"]["rows"] == 2
        sha1 = str(fp1["hist_matches"]["content_sha256"])
        assert len(sha1) == 64
        assert fp2["hist_matches"] == fp1["hist_matches"]

        # Mutating a historical row updates content_sha256 deterministically.
        results.upsert_hist_matches(
            conn,
            [_hist_row("2026-01-10", "Arsenal", "Chelsea", 3, 1, "H")],
        )
        fp3 = fingerprint.table_fingerprints(conn)
        assert fp3["hist_matches"]["rows"] == 2
        assert fp3["hist_matches"]["content_sha256"] != sha1

        # Active shift helper returns {} quietly when tm_player_links is retired.
        assert (
            tm_player_identity.verified_starters(
                conn, ["10001", "10002"], "2027-01-02T00:00:00+00:00"
            )
            == {}
        )
    finally:
        conn.close()

    # Retired v1 CLI commands emit clear retirement messages (never OperationalError).
    monkeypatch.setenv("GOALX_UNDERSTAT_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("GOALX_CLUBELO_BASE_URL", "http://127.0.0.1:9")
    retired_invocations = (
        ["book-close-align", "--db", str(layout.catalog_db_path)],
        ["jc-srct-identity", "--db", str(layout.catalog_db_path)],
        [
            "srct-freeze-baseline",
            "--bridge-db",
            str(layout.catalog_db_path),
            "--out",
            str(tmp_path / "freeze-out"),
        ],
        [
            "tm-snapshot-sync",
            "--db",
            str(layout.catalog_db_path),
            "--downloads-dir",
            str(tmp_path / "tm-dl"),
        ],
        ["tm-player-bridge", "--db", str(layout.catalog_db_path)],
        ["understat-sync"],
        ["clubelo-sync"],
    )
    for argv in retired_invocations:
        with pytest.raises(SystemExit) as exc_info:
            cli.main(argv)
        msg = str(exc_info.value)
        assert "no such table" not in msg.lower()
        assert "v2" in msg or "退役" in msg

    # Direct task entrypoints short-circuit cleanly on v2 without network/SQL crash.
    assert tasks.understat_sync()["status"] == "retired_v2"
    assert tasks.clubelo_sync()["status"] == "retired_v2"

    # srct-gate runs cleanly on v2 five-domain DB (without dropped understat_matches).
    fu_dir = layout.lake_dir / "silver" / "srct" / "fixture_universe"
    xg_dir = layout.lake_dir / "silver" / "srct" / "xg_observation"
    fu_dir.mkdir(parents=True, exist_ok=True)
    xg_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        [
            {
                "sid": "s-1001",
                "league": "英超",
                "kickoff": datetime(2026, 1, 10, 15, 0, tzinfo=UTC),
                "home_goals": 3,
                "away_goals": 1,
                "home": "阿森纳",
                "away": "切尔西",
                "season": "2025-26",
            }
        ]
    ).write_parquet(fu_dir / "data.parquet")
    pl.DataFrame(
        [
            {
                "sid": "s-1001",
                "has_xg": True,
                "xg_home": 2.1,
                "xg_away": 0.8,
            }
        ]
    ).write_parquet(xg_dir / "data.parquet")
    rc_gate = cli.main(["srct-gate"])
    assert rc_gate == 0
    gate_out = json.loads(capsys.readouterr().out)
    assert gate_out["gates"]["3_xg_understat"]["verdict"] == "insufficient"

    # srct-stoploss-report --bridge-db degrades cleanly on v2 catalog.sqlite.
    rc = cli.main(["srct-stoploss-report", "--bridge-db", str(layout.catalog_db_path)])
    assert rc == 0
    stoploss_out = json.loads(capsys.readouterr().out)
    assert stoploss_out["bridge_account"]["status"] == "retired_v2"
    assert stoploss_out["bridge_account"]["rows"] == 0


def _seed_ex_h2_compaction_shards(
    store: CorpusStore,
) -> tuple[Path, Path, Path, Path, Path]:
    """Seed crash-residue trades, active today trades, and fotmob shards."""
    trades_root = store.silver_path("polymarket", "polymarket_trades")
    y_trades = trades_root / "obs_date=2027-01-01"
    t_trades = trades_root / "obs_date=2027-01-02"
    y_trades.mkdir(parents=True, exist_ok=True)
    t_trades.mkdir(parents=True, exist_ok=True)

    pl.DataFrame(
        [
            {
                "market_id": "m1",
                "trade_id": "t1",
                "traded_at": "2027-01-01T10:00:00+00:00",
                "price": 0.50,
            },
            {
                "market_id": "m1",
                "trade_id": "t2",
                "traded_at": "2027-01-01T10:05:00+00:00",
                "price": 0.52,
            },
        ]
    ).write_parquet(y_trades / "compact.parquet", compression="zstd")
    pl.DataFrame(
        [
            {
                "market_id": "m1",
                "trade_id": "t2",
                "traded_at": "2027-01-01T10:05:00+00:00",
                "price": 0.55,
            },
            {
                "market_id": "m1",
                "trade_id": "t3",
                "traded_at": "2027-01-01T10:10:00+00:00",
                "price": 0.60,
            },
        ]
    ).write_parquet(y_trades / "part-0001.parquet", compression="zstd")
    pl.DataFrame(
        [
            {
                "market_id": "m1",
                "trade_id": "t1",
                "traded_at": "2027-01-01T10:00:00+00:00",
                "price": 0.51,
            }
        ]
    ).write_parquet(y_trades / "part-0002.parquet", compression="zstd")

    for idx in (1, 2):
        pl.DataFrame(
            [
                {
                    "market_id": "m1",
                    "trade_id": f"today-{idx}",
                    "traded_at": f"2027-01-02T0{idx}:00:00+00:00",
                    "price": 0.65,
                }
            ]
        ).write_parquet(t_trades / f"part-000{idx}.parquet", compression="zstd")

    lineups_dir = (
        store.silver_path("fotmob", "fotmob_expected_lineups") / "obs_date=2027-01-01"
    )
    lineups_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        [
            {
                "match_id": "fm-1",
                "side": "home",
                "player_id": None,
                "player_name": "Alice",
                "observed_at": "2027-01-01T12:00:00+00:00",
                "starter": True,
            },
            {
                "match_id": "fm-1",
                "side": "home",
                "player_id": None,
                "player_name": "Silva",
                "observed_at": "2027-01-01T12:00:00+00:00",
                "starter": True,
            },
            {
                "match_id": "fm-1",
                "side": "away",
                "player_id": None,
                "player_name": "Silva",
                "observed_at": "2027-01-01T12:00:00+00:00",
                "starter": True,
            },
        ]
    ).write_parquet(lineups_dir / "part-0000.parquet", compression="zstd")
    pl.DataFrame(
        [
            {
                "match_id": "fm-1",
                "side": "home",
                "player_id": None,
                "player_name": "Alice",
                "observed_at": "2027-01-01T12:00:00+00:00",
                "starter": False,
            }
        ]
    ).write_parquet(lineups_dir / "part-0001.parquet", compression="zstd")

    # Adjacent boundary: synthetic shard without optional side/player_name.
    inj_dir = store.silver_path("fotmob", "fotmob_injuries") / "obs_date=2027-01-01"
    inj_dir.mkdir(parents=True, exist_ok=True)
    for idx in (0, 1):
        pl.DataFrame(
            [
                {
                    "match_id": "fm-1",
                    "player_id": "p-9",
                    "observed_at": "2027-01-01T12:00:00+00:00",
                }
            ]
        ).write_parquet(inj_dir / f"part-000{idx}.parquet", compression="zstd")
    return trades_root, y_trades, t_trades, lineups_dir, inj_dir


def _run_compaction_against_held_writer_lock(
    store: CorpusStore, lock_path: Path
) -> tuple[silver_compaction.CompactionReport, list[str]]:
    """Hold ``.write.lock`` in a background thread to prove compaction blocks on it."""
    events: list[str] = []
    lock_acquired = threading.Event()

    def _hold_writer_lock() -> None:
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            lock_acquired.set()
            time.sleep(0.08)
            events.append("writer_unlock")
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    holder = threading.Thread(target=_hold_writer_lock)
    holder.start()
    assert lock_acquired.wait(timeout=2.0)

    report = silver_compaction.compact_silver_partitions(
        store, today_utc=date(2027, 1, 2)
    )
    events.append("compaction_done")
    holder.join(timeout=2.0)
    return report, events


def test_ex_h2_silver_compaction_lock_crash_heal_null_player_dedupe_and_view_gen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H2.2: .write.lock mutex, crash residue heal, null player_id dedupe."""
    _layout, settings = _init_v2_settings(tmp_path, monkeypatch)
    corpus_duckdb.reset_reader_pool()
    store = CorpusStore(settings.corpus_root)
    store.ensure_tree()
    try:
        trades_root, y_trades, t_trades, lineups_dir, inj_dir = (
            _seed_ex_h2_compaction_shards(store)
        )

        gen_before = corpus_duckdb.corpus_fs_generation(store.root)
        with corpus_duckdb.reader(settings) as duck_con:
            assert duck_con is not None
            pre_cnt = duck_con.execute(
                "SELECT COUNT(*) FROM polymarket_trades"
            ).fetchone()[0]
            assert pre_cnt == 7

        # Also leave stale atomic temp residue from an interrupted prior run.
        (y_trades / ".compact.tmp.parquet").write_bytes(b"corrupt-legacy-tmp")
        (y_trades / ".compact.parquet.tmp").write_bytes(b"corrupt-atomic-tmp")

        lock_path = trades_root / ".write.lock"
        report, events = _run_compaction_against_held_writer_lock(store, lock_path)

        assert events == ["writer_unlock", "compaction_done"]
        assert lock_path.is_file()
        assert report.errors == []
        assert report.partitions_compacted == 3
        assert report.partitions_skipped_active == 1

        # Yesterday has ONLY compact.parquet (stale temps & parts removed).
        assert sorted(p.name for p in y_trades.iterdir()) == ["compact.parquet"]
        # Today partition untouched.
        assert sorted(p.name for p in t_trades.iterdir()) == [
            "part-0001.parquet",
            "part-0002.parquet",
        ]

        # DuckDB view generation advanced and pooled reader returns 5 unique trade rows.
        gen_after = corpus_duckdb.corpus_fs_generation(store.root)
        assert gen_after != gen_before
        with corpus_duckdb.reader(settings) as duck_con:
            assert duck_con is not None
            rows = duck_con.execute(
                "SELECT trade_id, price FROM polymarket_trades ORDER BY trade_id"
            ).fetchall()
            assert rows == [
                ("t1", 0.51),
                ("t2", 0.55),
                ("t3", 0.60),
                ("today-1", 0.65),
                ("today-2", 0.65),
            ]

        # All 3 distinct player_id=None players preserved; Alice deduped (keep='last').
        compacted_lineups = pl.read_parquet(lineups_dir / "compact.parquet")
        assert compacted_lineups.height == 3
        by_key = {
            (r["side"], r["player_name"]): r["starter"]
            for r in compacted_lineups.to_dicts()
        }
        assert by_key == {
            ("home", "Alice"): False,
            ("home", "Silva"): True,
            ("away", "Silva"): True,
        }

        # Synthetic injuries shard without optional side/player_name compacted to 1 row.
        compacted_inj = pl.read_parquet(inj_dir / "compact.parquet")
        assert compacted_inj.height == 1

        # Manual bump_view_generation advances digest even with zero fs edits.
        gen_pre_manual = corpus_duckdb.corpus_fs_generation(store.root)
        corpus_duckdb.bump_view_generation()
        assert corpus_duckdb.corpus_fs_generation(store.root) != gen_pre_manual
    finally:
        corpus_duckdb.reset_reader_pool()
        store.close()


def test_ex_h2_today_reference_watermark_invalidation_and_bounded_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H2.3a: /today reflects reference.sqlite draw_results & rulings in <100ms."""
    layout, settings = _init_v2_settings(tmp_path, monkeypatch)
    today.reset_live_today_cache()
    today.invalidate_today_watermarks()

    wp = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp_id = fx_store.upsert_competition(wp, "英超")
        home_id = fx_store.upsert_team(wp, "阿森纳")
        away_id = fx_store.upsert_team(wp, "切尔西")
        fid = fx_store.upsert_fixture(
            wp, comp_id, "2027-01-01T15:00:00+00:00", home_id, away_id
        )
        wp.execute(
            "INSERT INTO match_codes "
            "(fixture_id, kind, business_date, code, source_match_id, is_single) "
            "VALUES (?, 'jingcai', '2027-01-01', '周五001', '900101', 1)",
            (fid,),
        )
        wp.execute(
            "INSERT INTO jc_srct_catalog "
            "(jc_match_id, sid, league_jc, league_srct, season, home_jc, away_jc, "
            "home_srct, away_srct, last_change_date, kickoff_date, method, tier, "
            "status, cause, score_check, strict, meta, built_at) "
            "VALUES ('900101', '555101', '英超', 'EPL', '2026-27', '阿森纳', '切尔西', "
            "'阿森纳', '切尔西', '2026-12-31', '2027-01-01', 'exact', 'tier1', "
            "'linked', 'exact', 'match', 1, '{}', '2026-12-31T00:00:00+00:00')"
        )
        wp.commit()
    finally:
        wp.close()

    app = create_app(settings)
    with TestClient(app) as client:
        first = client.get("/api/v1/fixtures/today?date=2027-01-01")
        assert first.status_code == 200
        rows_1 = first.json()
        assert len(rows_1) == 1
        assert rows_1[0]["home_goals"] is None
        assert rows_1[0]["away_goals"] is None

        # Within <100ms, import official draw result into reference.sqlite via API.
        post_res = client.post(
            "/api/v1/draw-results",
            json={
                "source": "official",
                "results": [
                    {
                        "fixture_id": fid,
                        "home_goals": 2,
                        "away_goals": 1,
                        "half_home_goals": 1,
                        "half_away_goals": 0,
                    }
                ],
            },
        )
        assert post_res.status_code == 201

        # Immediate /today read MUST see 2-1 with zero 5s watermark staleness.
        second = client.get("/api/v1/fixtures/today?date=2027-01-01")
        assert second.status_code == 200
        rows_2 = second.json()
        assert rows_2[0]["home_goals"] == 2
        assert rows_2[0]["away_goals"] == 1

        # External out-of-band write directly to reference.sqlite (no in-proc reset)
        # MUST also bust the 5s watermark micro-cache via rf= file signature.
        ext_ref = db.connect_domain("reference", layout.reference_db_path)
        try:
            results.upsert_draw_result(
                ext_ref,
                results.DrawResultInput(
                    fixture_id=fid,
                    home_goals=3,
                    away_goals=1,
                    half_home_goals=1,
                    half_away_goals=0,
                    source="official",
                    correction_reason="official recount",
                ),
            )
            ext_ref.commit()
        finally:
            ext_ref.close()

        third = client.get("/api/v1/fixtures/today?date=2027-01-01")
        assert third.status_code == 200
        rows_3 = third.json()
        assert rows_3[0]["home_goals"] == 3
        assert rows_3[0]["away_goals"] == 1

        # Adjudication write into reference.sqlite via /api/v1/ops/adjudications
        # immediately invalidates the watermark micro-cache.
        adj_res = client.post(
            "/api/v1/ops/adjudications",
            json={
                "subject": "900101",
                "kind": "catalog_link",
                "decision": "confirm",
                "sid": "555101",
                "reason": "verified match",
                "evidence_ref": "audit:v401-t02",
            },
        )
        assert adj_res.status_code == 201
        assert len(today._WM_CACHE) == 0

    # Bounded capacity on watermark micro-cache.
    for i in range(300):
        today.cached_today_watermarks(f"ns-{i}", lambda: ("a", "b", "c", "d", "e"))
    assert len(today._WM_CACHE) <= 128
    today.invalidate_today_watermarks()
    today.reset_live_today_cache()


def test_ex_h2_embedded_scheduler_stop_does_not_wake_waiting_downstream_job(
    tmp_path: Path,
) -> None:
    """Ex-H2.3b: scheduler.stop() cancels waiting catchup_after jobs with 0 runs."""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    downstream_runs: list[str] = []
    upstream_gate = threading.Event()
    upstream_entered = threading.Event()

    def _slow_upstream() -> dict[str, object]:
        upstream_entered.set()
        upstream_gate.wait(timeout=0.5)
        return {"ok": True}

    job_up = ScheduledJob(
        key="job-up",
        name="protocol-v1",
        job_name="job-up",
        cron="0 9 * * *",
        timezone="Asia/Shanghai",
        func=_slow_upstream,
        entrypoint="tests.unit.test_w1_apscheduler_and_deploy:_sample_pid_job",
        heavy=False,
        catchup=True,
    )
    job_down = ScheduledJob(
        key="job-down",
        name="protocol-v1",
        job_name="job-down",
        cron="5 9 * * *",
        timezone="Asia/Shanghai",
        func=lambda: downstream_runs.append("ran") or {"ok": True},
        entrypoint="tests.unit.test_w1_apscheduler_and_deploy:_sample_pid_job",
        heavy=False,
        catchup=True,
        catchup_after=("job-up",),
    )

    async def _exercise() -> None:
        sched = schedules.EmbeddedScheduler(
            [job_up, job_down],
            store,
            auto_catchup=False,
            run_heavy_in_subprocess=False,
        )
        sched.start()
        t_up = asyncio.create_task(sched.execute_job(job_up))
        while "job-up" not in sched._active_jobs:
            await asyncio.sleep(0.005)
        t_down = asyncio.create_task(sched.execute_job(job_down))
        await asyncio.sleep(0.03)

        # Trigger graceful stop while job-up is active and job-down is waiting on cond.
        stop_task = asyncio.create_task(sched.stop())
        await asyncio.sleep(0.02)
        upstream_gate.set()
        await stop_task
        _ = await asyncio.gather(t_up, t_down, return_exceptions=True)

    try:
        asyncio.run(_exercise())
        assert downstream_runs == []
    finally:
        store.close()


def test_ex_h2_canonical_valuation_freeze_encodes_calibration_version_tag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H2.3c: frozen track='canonical' forecasts encode <model>@<calibration_tag>."""
    from apps.backend.tests.fixtures import decision_pages

    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.tasks import evaluation as eval_tasks

    layout, _settings = _init_v2_settings(tmp_path, monkeypatch)
    at = datetime(2027, 1, 2, 11, 0, tzinfo=UTC)
    kickoff = (at + timedelta(days=1)).replace(hour=12)

    bucket = calibrated.Bucket(
        "had",
        calibrated.WILDCARD_BAND,
        calibrated.WILDCARD_TIER,
        calibrated.WILDCARD_HORIZON,
        (),
    )
    cell = calibrated.Cell(
        version="oof-v401-t02",
        model=calibrated.MODEL,
        policy="strict_change_5m",
        bucket=bucket,
        available=at - timedelta(days=5),
        expires=at + timedelta(days=30),
        floor=0.015,
        shocks=((0.02, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0)),
        validated=True,
        shrinkage_level=0,
        source_bucket=bucket,
        support_matches=150,
        support_weeks=35,
    )
    artifact = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version="strict_change_5m",
        train_window_bounds=(
            (at - timedelta(days=180)).isoformat(),
            (at - timedelta(days=5)).isoformat(),
        ),
        touch_registration_id="touch-v401-t02",
        available=at - timedelta(days=5),
        expires=at + timedelta(days=30),
        cells={bucket: cell},
        insufficient_buckets=frozenset(),
        oof_audit={"source": "v401-t02"},
        version_prefix="oof",
    )
    cal_path = tmp_path / "signed_calibration.json"
    calibrated.write_calibration_artifact(cal_path, artifact)
    monkeypatch.setenv("GOALX_CALIBRATION_ARTIFACT_PATH", str(cal_path))

    wp = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp_id = fx_store.upsert_competition(wp, "英超")
        home_id = fx_store.upsert_team(wp, "h1")
        away_id = fx_store.upsert_team(wp, "a1")
        fid = fx_store.upsert_fixture(
            wp, comp_id, kickoff.isoformat(), home_id, away_id
        )
        wp.execute(
            "INSERT INTO match_codes "
            "(fixture_id, kind, business_date, code, source_match_id, is_single) "
            "VALUES (?, 'jingcai', ?, '周六001', '99901', 1)",
            (fid, at.date().isoformat()),
        )
        wp.commit()

        target = supply.Target(
            fid=fid,
            sid="88001",
            confirmed_at=at - timedelta(hours=2),
            kickoff=kickoff,
            cutoff=at,
            teams=("h1", "a1", "EPL"),
        )
        common: dict[str, Any] = {
            "requested": at - timedelta(seconds=10),
            "received": at - timedelta(seconds=5),
            "published": at - timedelta(seconds=10),
            "digest": "b" * 64,
            "ref": "raw://test-v401-t02",
        }
        pages = {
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

        def _receipt_with_listing(
            c: sqlite3.Connection, clock: datetime
        ) -> supply.Official:
            base = decision_pages.receipt(c, clock)
            f = decision_pages.face(c, base, fid, clock)
            return supply.Official(
                oid=base.oid,
                seen=base.seen,
                ready=base.ready,
                digest=base.digest,
                listings={"99901": f.listing},
            )

        monkeypatch.setattr(supply, "menu_receipt", _receipt_with_listing)
        monkeypatch.setattr(decision, "official_face", decision_pages.face)
        monkeypatch.setattr(supply, "latest", lambda _c, ids: dict.fromkeys(ids, pages))
        monkeypatch.setattr(eval_tasks, "anchor_label_at", lambda: "21:00")
        monkeypatch.setattr(
            eval_tasks.fx_store,
            "beijing_business_date",
            lambda *_a, **_kw: at.date().isoformat(),
        )
        monkeypatch.setattr(
            eval_tasks,
            "effective_cutoff",
            lambda _lbl, _bd: at.isoformat(timespec="seconds"),
        )
    finally:
        wp.close()

    # Exercise public tasks.baseline_freeze() entrypoint with GOALX_STATE_ROOT unset:
    stats = tasks.baseline_freeze()
    assert stats["canonical_frozen"] == 1

    ro = db.connect(layout.workstation_db_path, readonly=True)
    try:
        row = ro.execute(
            "SELECT model_version FROM forecasts "
            "WHERE fixture_id = ? AND track = 'canonical'",
            (fid,),
        ).fetchone()
        assert row is not None
        assert str(row["model_version"]) == (
            f"{calibrated.MODEL}@{artifact.artifact_version}"
        )
    finally:
        ro.close()
