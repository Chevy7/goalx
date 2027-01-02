"""v4.0.1 Ticket 04 (Ex-H4): fast-lane gate, pool 98 9-way & FotMob bijection."""

from __future__ import annotations

import hashlib
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import polars as pl
import pytest

from goalx_backend import db, storage_schemas
from goalx_backend.betting import decision, saleable
from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    corpus_duckdb,
    decision_supply,
    mapping,
    ops_alerts,
    sale_clock,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import sporttery
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import CanonicalSelectionValuation
from goalx_backend.modelling import calibrated
from goalx_backend.storage_layout import StorageLayout
from goalx_backend.tasks import ingest as tasks_ingest


def _write_minimal_silver_parquet(lake_dir: Path) -> None:
    """Seed one minimal Silver Parquet shard so corpus_duckdb.reader opens cleanly."""
    hist_dir = CorpusStore.silver_dir(lake_dir, "fdhist", "hist_matches")
    hist_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "id": [1],
            "league": ["英超"],
            "season": ["2025-2026"],
            "kickoff": ["2026-05-01T15:00:00+00:00"],
            "home_team": ["阿森纳"],
            "away_team": ["切尔西"],
            "fthg": [2],
            "ftag": [1],
        }
    ).write_parquet(hist_dir / "compact.parquet")


def _sporttery_match_dict(
    *,
    match_id: int,
    match_num_str: str,
    home: str,
    away: str,
    match_date: str,
    match_time: str,
    had_h: str,
    had_d: str,
    had_a: str,
    update_date: str,
    update_time: str,
) -> dict[str, Any]:
    return {
        "matchId": match_id,
        "sellStatus": "1",
        "matchNumStr": match_num_str,
        "leagueAbbName": "英超",
        "leagueAllName": "英超",
        "homeTeamAllName": home,
        "awayTeamAllName": away,
        "matchDate": match_date,
        "matchTime": match_time,
        "bettingSingle": 1,
        "had": {
            "h": had_h,
            "d": had_d,
            "a": had_a,
            "updateDate": update_date,
            "updateTime": update_time,
        },
        "poolList": [
            {
                "poolCode": "HAD",
                "single": 1,
                "allUp": 1,
                "bettingAllup": 1,
                "poolStatus": "Selling",
            }
        ],
    }


def _publish_sharp_pages(
    conn: sqlite3.Connection,
    *,
    fid: int,
    sid: str,
    confirmed_at: datetime,
    kickoff: datetime,
    at: datetime,
    odds_1x2_pinnacle: tuple[float, float, float],
    odds_1x2_sbobet: tuple[float, float, float],
) -> None:
    stop_ms = sale_clock.sale_stop_ms(int(kickoff.timestamp() * 1000))
    cutoff = datetime.fromtimestamp(stop_ms / 1000.0, tz=UTC)
    teams = mapping.decision_teams(conn, fid)
    assert teams is not None
    target = decision_supply.Target(
        fid=fid,
        sid=sid,
        confirmed_at=confirmed_at,
        kickoff=kickoff,
        cutoff=cutoff,
        stopped=False,
        teams=teams,
    )
    pages = (
        decision_supply.Page(
            target=target,
            market="1x2",
            requested=at - timedelta(seconds=2),
            received=at - timedelta(seconds=1),
            published=at,
            digest=hashlib.sha256(f"{sid}:1x2:{at.isoformat()}".encode()).hexdigest(),
            ref=f"raw://srct/1x2/{sid}/{int(at.timestamp())}",
            prices=(
                decision_supply.Price(
                    bookmaker="177",
                    values=odds_1x2_pinnacle,
                    moved=at - timedelta(seconds=30),
                ),
                decision_supply.Price(
                    bookmaker="47",
                    values=odds_1x2_sbobet,
                    moved=at - timedelta(seconds=30),
                ),
            ),
        ),
        decision_supply.Page(
            target=target,
            market="ou",
            requested=at - timedelta(seconds=2),
            received=at - timedelta(seconds=1),
            published=at,
            digest=hashlib.sha256(f"{sid}:ou:{at.isoformat()}".encode()).hexdigest(),
            ref=f"raw://srct/ou/{sid}/{int(at.timestamp())}",
            prices=(
                decision_supply.Price(
                    bookmaker="177",
                    values=(2.5, 0.90, 0.96),
                    moved=at - timedelta(seconds=30),
                ),
                decision_supply.Price(
                    bookmaker="47",
                    values=(2.5, 0.91, 0.95),
                    moved=at - timedelta(seconds=30),
                ),
            ),
        ),
    )
    for page in pages:
        assert decision_supply.publish(conn, page, lambda: at) is True


def _write_certified_had_artifact(
    path: Path, *, now: datetime, policy_version: str
) -> None:
    parent_bucket = calibrated.Bucket(
        "had",
        calibrated.WILDCARD_BAND,
        calibrated.WILDCARD_TIER,
        calibrated.WILDCARD_HORIZON,
        (),
    )
    cell = calibrated.Cell(
        version="oof-v401-t04",
        model=calibrated.MODEL,
        policy=policy_version,
        bucket=parent_bucket,
        available=now - timedelta(days=3),
        expires=now + timedelta(days=30),
        floor=0.015,
        shocks=((0.0, 0.0, 0.0, 0.0),),
        validated=True,
        support_matches=600,
        support_weeks=20,
        baseline_micro_sigma=0.012,
    )
    art = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version=policy_version,
        train_window_bounds=(
            (now - timedelta(days=120)).isoformat(),
            (now - timedelta(days=4)).isoformat(),
        ),
        touch_registration_id="touch-v401-t04",
        available=now - timedelta(days=3),
        expires=now + timedelta(days=30),
        cells={parent_bucket: cell},
        insufficient_buckets=frozenset(),
        oof_audit={"source": "test_v401_t04"},
        version_prefix="oof",
    )
    calibrated.write_calibration_artifact(path, art)


def test_ex_h4_1_fastlane_blocks_adverse_trap_and_notifies_cross_midnight_clean(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Ex-H4.1 Seam 1:
    - Five-domain init_storage_v2 + real Sporttery menu + Source T decision pages.
    - Fixture X (tonight 22:00 CST SaleStop): single_eligible=True, ev_lower >= +0.05,
      but reasons contains 'adverse_selection_stale_trap' -> 0 notifications.
    - Fixture Y (cross-midnight 03:45 CST kickoff on next business_date, tonight
      22:00 CST SaleStop): single_eligible=True, ev_lower >= +0.035, reasons=()
      -> 1 notification with exact walk_away_floor and TTL=2400s (40m).
    - Fixture Z (tomorrow evening SaleStop, TTL > 3600s): 0 notifications.
    - Cooldown dedupe invariant: repeated sweep 5m later emits 0 duplicate alerts.
    """
    corpus_duckdb.reset_reader_pool()
    layout = StorageLayout(
        state_root=tmp_path / "v2state",
        lake_root=tmp_path / "v2state" / "lake",
        observations_dir=tmp_path / "v2state" / "lake" / "raw" / "observations",
        calibration_artifact_path=tmp_path / "v2state" / "cal.json",
    )
    storage_schemas.init_storage_v2(layout)
    _write_minimal_silver_parquet(layout.lake_dir)

    monkeypatch.delenv("GOALX_STATE_ROOT", raising=False)
    monkeypatch.delenv("GOALX_STORAGE_MODE", raising=False)
    monkeypatch.setenv("GOALX_DB_PATH", str(layout.workstation_db_path))
    monkeypatch.setenv("GOALX_RESEARCH_DB_PATH", str(layout.catalog_db_path))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(layout.lake_dir))
    monkeypatch.setenv("GOALX_OBSERVATIONS_DIR", str(layout.observations_dir))
    assert layout.calibration_artifact_path is not None
    monkeypatch.setenv(
        "GOALX_CALIBRATION_ARTIFACT_PATH", str(layout.calibration_artifact_path)
    )
    monkeypatch.setenv("GOALX_ALERT_MACOS_ENABLED", "1")
    monkeypatch.setenv("GOALX_ALERT_COOLDOWN_SECONDS", "1800")
    monkeypatch.setenv("GOALX_ENABLE_EMBEDDED_SCHEDULER", "0")
    settings = get_settings()
    assert settings.state_root == Path("data")

    # 2027-01-02 21:20 CST == 2027-01-02T13:20:00Z (40m before 22:00 CST SaleStop)
    now = datetime(2027, 1, 2, 13, 20, tzinfo=UTC)
    prior_cut = now - timedelta(minutes=15)  # 21:05 CST

    conn = db.connect(settings.db_path, writable_peers=True)
    try:
        # Capture Sporttery menu at prior_cut (21:05 CST) and now - 1m (21:19 CST).
        # Fixture X keeps stale HAD h=2.50 across both cuts while sharp 1x2 drops;
        # Fixture Y (2027-01-03 03:45 CST) and Z (20:00 CST) stay clean.
        for menu_at, y_upd_time in (
            (prior_cut - timedelta(minutes=1), "21:02:00"),
            (now - timedelta(minutes=1), "21:18:00"),
        ):
            payload = {
                "errorCode": "0",
                "value": {
                    "matchInfoList": [
                        {
                            "businessDate": "2027-01-02",
                            "subMatchList": [
                                _sporttery_match_dict(
                                    match_id=91001,
                                    match_num_str="周六001",
                                    home="阿森纳",
                                    away="切尔西",
                                    match_date="2027-01-02",
                                    match_time="23:30:00",
                                    had_h="2.50",
                                    had_d="3.35",
                                    had_a="2.65",
                                    update_date="2027-01-02",
                                    update_time=y_upd_time,
                                )
                            ],
                        },
                        {
                            "businessDate": "2027-01-03",
                            "subMatchList": [
                                _sporttery_match_dict(
                                    match_id=91002,
                                    match_num_str="周六002",
                                    home="皇家马德里",
                                    away="巴塞罗那",
                                    match_date="2027-01-03",
                                    match_time="03:45:00",
                                    had_h="2.24",
                                    had_d="3.40",
                                    had_a="3.10",
                                    update_date="2027-01-02",
                                    update_time=y_upd_time,
                                ),
                                _sporttery_match_dict(
                                    match_id=91003,
                                    match_num_str="周日003",
                                    home="拜仁慕尼黑",
                                    away="多特蒙德",
                                    match_date="2027-01-03",
                                    match_time="20:00:00",
                                    had_h="2.24",
                                    had_d="3.40",
                                    had_a="3.10",
                                    update_date="2027-01-02",
                                    update_time=y_upd_time,
                                ),
                            ],
                        },
                    ]
                },
            }
            with httpx.Client(
                transport=httpx.MockTransport(
                    lambda _req, p=payload: httpx.Response(200, json=p)
                )
            ) as client:
                sporttery.capture_jingcai(
                    conn,
                    settings,
                    client,
                    raw_root=layout.observations_dir,
                    now=menu_at,
                )

        by_code = {
            str(r["code"]): (int(r["fixture_id"]), str(r["kickoff_utc"]))
            for r in conn.execute(
                "SELECT mc.code, mc.fixture_id, f.kickoff_utc "
                "FROM match_codes mc JOIN fixtures f ON f.id = mc.fixture_id "
                "WHERE mc.kind = 'jingcai'"
            ).fetchall()
        }
        fid_x, ko_x_raw = by_code["周六001"]
        fid_y, ko_y_raw = by_code["周六002"]
        fid_z, ko_z_raw = by_code["周日003"]
        ko_x = datetime.fromisoformat(ko_x_raw)
        ko_y = datetime.fromisoformat(ko_y_raw)
        ko_z = datetime.fromisoformat(ko_z_raw)

        confirmed_at = now - timedelta(hours=4)
        for fid, sid, home, away, bj_ko in (
            (fid_x, "7001001", "阿森纳", "切尔西", "2027-01-02T23:30:00"),
            (fid_y, "7001002", "皇家马德里", "巴塞罗那", "2027-01-03T03:45:00"),
            (fid_z, "7001003", "拜仁慕尼黑", "多特蒙德", "2027-01-03T20:00:00"),
        ):
            mapping.link_fixture_sid(
                conn,
                fid,
                sid,
                method="primary_key",
                meta={
                    mapping.CONFIRMED_FACTS: [
                        home,
                        away,
                        bj_ko,
                        home,
                        away,
                        "英超",
                        "英超",
                    ]
                },
                now=confirmed_at.isoformat(),
            )
        conn.commit()

        # Publish prior sharp pages (21:03 CST) and current sharp pages (21:18 CST).
        # Fixture X suffers a sharp home-win drop (1.70 -> 2.08) while JC stays @2.42!
        _publish_sharp_pages(
            conn,
            fid=fid_x,
            sid="7001001",
            confirmed_at=confirmed_at,
            kickoff=ko_x,
            at=prior_cut - timedelta(minutes=2),
            odds_1x2_pinnacle=(1.70, 3.65, 4.95),
            odds_1x2_sbobet=(1.72, 3.60, 4.85),
        )
        _publish_sharp_pages(
            conn,
            fid=fid_x,
            sid="7001001",
            confirmed_at=confirmed_at,
            kickoff=ko_x,
            at=now - timedelta(minutes=2),
            odds_1x2_pinnacle=(2.08, 3.40, 3.35),
            odds_1x2_sbobet=(2.10, 3.38, 3.32),
        )
        for fid, sid, ko in (
            (fid_y, "7001002", ko_y),
            (fid_z, "7001003", ko_z),
        ):
            for page_at in (
                prior_cut - timedelta(minutes=2),
                now - timedelta(minutes=2),
            ):
                _publish_sharp_pages(
                    conn,
                    fid=fid,
                    sid=sid,
                    confirmed_at=confirmed_at,
                    kickoff=ko,
                    at=page_at,
                    odds_1x2_pinnacle=(1.90, 3.50, 4.00),
                    odds_1x2_sbobet=(1.91, 3.48, 3.98),
                )
        conn.commit()

        # Resolve exact policy_version from probe kernel and write signed artifact.
        probe = decision.read_book(conn, now, [fid_y])[(fid_y, "had", "h")]
        assert probe.reference is not None
        assert probe.reference.kernel is not None
        policy_ver = probe.reference.kernel.verdict("had", "h", None).policy_version
        assert layout.calibration_artifact_path is not None
        _write_certified_had_artifact(
            layout.calibration_artifact_path, now=now, policy_version=policy_ver
        )

        loaded = calibrated.load_calibration_artifact(
            layout.calibration_artifact_path, expected_model=calibrated.MODEL
        )
        book = decision.read_book(
            conn, now, [fid_x, fid_y, fid_z], loaded_calibration=loaded
        )
        val_x = book[(fid_x, "had", "h")].value
        val_y = book[(fid_y, "had", "h")].value
        val_z = book[(fid_z, "had", "h")].value
        assert isinstance(val_x, CanonicalSelectionValuation)
        assert val_x.single_eligible is True
        assert val_x.ev_lower >= 0.05
        assert "adverse_selection_stale_trap" in val_x.reasons

        assert isinstance(val_y, CanonicalSelectionValuation)
        assert val_y.single_eligible is True
        assert val_y.ev_lower >= 0.035
        assert val_y.reasons == ()

        assert isinstance(val_z, CanonicalSelectionValuation)
        assert val_z.single_eligible is True
        assert val_z.ev_lower >= 0.035
        assert val_z.reasons == ()
        assert (val_z.effective_salestop_utc - now).total_seconds() > 3600

        # Run public srct_pre_salestop_fastlane entrypoint (GOALX_STATE_ROOT unset).
        calls: list[list[str]] = []

        def _fake_runner(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        expected_floor = math.ceil((1.0 / val_y.p_lower) * 100.0 - 1e-12) / 100.0
    finally:
        conn.close()

    try:
        monkeypatch.setattr(
            tasks_ingest.srct_shift,
            "run_pre_salestop_fastlane",
            lambda *_a, **_kw: {"raw_new": 1, "candidates": 1},
        )
        monkeypatch.setattr(ops_alerts.sys, "platform", "linux")
        monkeypatch.setattr(ops_alerts.subprocess, "run", _fake_runner)

        res1 = tasks_ingest.srct_pre_salestop_fastlane(
            now_fn=lambda: now,
            jitter=None,
        )
        assert res1["raw_new"] == 1
        assert len(calls) == 1

        ro = db.connect(settings.db_path, readonly=True)
        try:
            alert_rows = ro.execute(
                "SELECT title, body FROM ops_alert_events ORDER BY id"
            ).fetchall()
            assert len(alert_rows) == 1
            assert "皇家马德里 vs 巴塞罗那" in str(alert_rows[0]["title"])
            assert "阿森纳" not in str(alert_rows[0]["title"])
            assert f"低于 @{expected_floor:.2f} 停打" in str(alert_rows[0]["body"])
            assert "TTL 40m" in str(alert_rows[0]["body"])
        finally:
            ro.close()

        # Cooldown dedupe invariant via public entrypoint 5m later: 0 duplicate alerts.
        res2 = tasks_ingest.srct_pre_salestop_fastlane(
            now_fn=lambda: now + timedelta(minutes=5),
            jitter=None,
        )
        assert res2["raw_new"] == 1
        assert len(calls) == 1
        ro2 = db.connect(settings.db_path, readonly=True)
        try:
            assert (
                ro2.execute("SELECT COUNT(*) FROM ops_alert_events").fetchone()[0] == 1
            )
        finally:
            ro2.close()
    finally:
        corpus_duckdb.reset_reader_pool()


@pytest.mark.parametrize(
    "blocking_reason",
    [
        "adverse_selection_stale_trap",
        "stale_confirmation",
        "reference_stale",
        "decision_past_salestop",
        "stopped",
    ],
)
def test_ex_h4_1_invariant_any_non_empty_reason_or_out_of_window_ttl_never_notifies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blocking_reason: str,
) -> None:
    """Invariant: ANY non-empty reasons or TTL outside (0, 3600] emits 0 alerts."""
    from goalx_backend.betting import live_pricing
    from goalx_backend.data import today

    corpus_duckdb.reset_reader_pool()
    layout = StorageLayout(
        state_root=tmp_path / "state",
        lake_root=tmp_path / "state" / "lake",
        calibration_artifact_path=tmp_path / "state" / "cal.json",
    )
    storage_schemas.init_storage_v2(layout)
    _write_minimal_silver_parquet(layout.lake_dir)
    now = datetime(2027, 1, 2, 13, 20, tzinfo=UTC)
    assert layout.calibration_artifact_path is not None
    _write_certified_had_artifact(
        layout.calibration_artifact_path,
        now=now,
        policy_version=saleable.STRICT.version,
    )
    settings = Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        state_root=layout.state_root,
        corpus_root=layout.lake_dir,
        calibration_artifact_path=layout.calibration_artifact_path,
        alert_macos_enabled=True,
        enable_embedded_scheduler=False,
    )

    def _make_val(
        fid: int, *, reasons: tuple[str, ...], stop: datetime
    ) -> CanonicalSelectionValuation:
        return CanonicalSelectionValuation(
            status="priced",
            fixture_id=fid,
            market_code="had",
            selection_code="h",
            goal_line=None,
            valuation_id=f"val-{fid}",
            quote_version="q1",
            calibration_version="oof-v401",
            policy_version=saleable.STRICT.version,
            evidence_grade=EvidenceGrade.STRICT,
            model_version=calibrated.MODEL,
            data_version="d1",
            decision_cutoff_utc=now,
            quote_published_at_utc=now,
            local_received_at_utc=now,
            quote_confirmed_at_utc=now,
            reference_anchor_at_utc=now,
            effective_salestop_utc=stop,
            reasons=reasons,
            quoted_odds=2.30,
            p_hat=0.50,
            sigma_p=0.02,
            p_feasible_min=0.45,
            p_lower=0.47,
            ev_point=0.15,
            ev_lower=0.081,
            ev_upper=0.219,
            single_eligible=True,
            parlay_eligible=True,
        )

    fake_rows = [
        today.TodayFixtureView(
            fixture_id=101,
            match_code="周六101",
            business_date="2027-01-02",
            competition="英超",
            tier="tier1",
            home_team="毒单主",
            away_team="毒单客",
            kickoff_utc="2027-01-02T15:00:00+00:00",
            is_single=True,
            joined=True,
            jc_odds=today.SelectionTriple(h=2.30, d=3.30, a=2.80),
            valuations=[
                _make_val(
                    101,
                    reasons=(blocking_reason,),
                    stop=now + timedelta(minutes=30),
                )
            ],
        ),
        today.TodayFixtureView(
            fixture_id=102,
            match_code="周六102",
            business_date="2027-01-02",
            competition="英超",
            tier="tier1",
            home_team="停售主",
            away_team="停售客",
            kickoff_utc="2027-01-02T15:00:00+00:00",
            is_single=True,
            joined=True,
            jc_odds=today.SelectionTriple(h=2.30, d=3.30, a=2.80),
            valuations=[
                _make_val(102, reasons=(), stop=now),  # rem_s == 0 -> excluded
                _make_val(
                    102, reasons=(), stop=now + timedelta(seconds=3601)
                ),  # >3600 -> excluded
            ],
        ),
        today.TodayFixtureView(
            fixture_id=103,
            match_code="周六103",
            business_date="2027-01-03",
            competition="英超",
            tier="tier1",
            home_team="边界主",
            away_team="边界客",
            kickoff_utc="2027-01-02T19:00:00+00:00",
            is_single=True,
            joined=True,
            jc_odds=today.SelectionTriple(h=2.30, d=3.30, a=2.80),
            valuations=[
                _make_val(
                    103, reasons=(), stop=now + timedelta(seconds=3600)
                ),  # exact 3600s boundary -> included
            ],
        ),
    ]
    fake_rows.append(
        today.TodayFixtureView(
            fixture_id=104,
            match_code="周六104",
            business_date="2027-01-03",
            competition="英超",
            tier="tier1",
            home_team="浮点边界主",
            away_team="浮点边界客",
            kickoff_utc="2027-01-02T19:00:00+00:00",
            is_single=True,
            joined=True,
            jc_odds=today.SelectionTriple(h=2.60, d=3.30, a=2.80),
            valuations=[
                _make_val(
                    104,
                    reasons=(),
                    stop=now + timedelta(seconds=1800),
                ).model_copy(update={"p_lower": 0.40 - 1e-16}),
            ],
        )
    )
    monkeypatch.setattr(today, "build_today_view", lambda *_a, **_kw: fake_rows)
    monkeypatch.setattr(
        live_pricing, "enrich_today_fixtures_with_kernel", lambda *_a, **_kw: None
    )

    conn = db.connect(settings.db_path, writable_peers=True)
    try:
        admitted = tasks_ingest._collect_fastlane_admitted_candidates(
            conn, settings, now=now
        )
        assert [c.fixture_id for c in admitted] == [103, 104]
        assert admitted[0].ttl_seconds == 3600
        # walk_away_odds_floor with _EPS avoids spurious 2.51 float-drift rounding:
        assert admitted[1].walk_away_floor == 2.50
    finally:
        conn.close()
        corpus_duckdb.reset_reader_pool()


def test_ex_h4_2_pool_htft6_9_selections_state_import_and_last_draw_sync(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """
    Ex-H4.2 Seam 1:
    - sync_current with sfcMatch, jqcMatch, bqcMatch (all carrying lastPoolDraw)
      persists prior drawn periods for 90 (ttt14), 94 (goals4), and 98 (htft6).
    - GET /api/v1/pool/periods/{period_no}?market_code=htft6 returns 9 HAFU
      selections (hh..aa) per match whose model probabilities sum to 1.0.
    - POST /api/v1/pool/states (200) and POST /api/v1/pool-states (201) accept
      market_code="htft6", update rollover_in, and enforce max_match_seq == 6.
    """
    import json

    from fastapi.testclient import TestClient

    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import pool as pool_store
    from goalx_backend.data.ingest import zucai_official
    from goalx_backend.main import create_app
    from goalx_backend.modelling import forecast as forecast_mod
    from goalx_backend.modelling.score_matrix import matrix_from_lambdas
    from goalx_backend.models import MatchCodeInput, Tier

    layout = StorageLayout(
        state_root=tmp_path / "v2pool",
        lake_root=tmp_path / "v2pool" / "lake",
    )
    storage_schemas.init_storage_v2(layout)
    settings = Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        state_root=layout.state_root,
        corpus_root=layout.lake_dir,
        enable_embedded_scheduler=False,
    )

    sfc_resp = {
        "success": True,
        "value": {
            "sfcMatch": {
                "lotteryDrawNum": "27002",
                "lotterySaleEndtime": "2027-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": 1,
                        "infohubMatchId": "5001",
                        "matchName": "英超",
                        "startTime": "2027-01-09 23:00:00",
                        "masterTeamAllName": "阿森纳",
                        "guestTeamAllName": "切尔西",
                    }
                ],
                "lastPoolDraw": {
                    "lotteryDrawNum": "27001",
                    "lotteryDrawTime": "2027-01-05",
                    "totalSaleAmount": "32,000,000",
                    "poolBalanceAfterDraw": "12,000,000",
                    "prizeLevelList": [
                        {
                            "prizeLevel": "一等奖",
                            "stakeCount": "3",
                            "stakeAmount": "2,500,000",
                            "totalPrizeamount": "7,500,000",
                        }
                    ],
                },
            }
        },
    }
    jqc_resp = {
        "success": True,
        "value": {
            "jqcMatch": {
                "lotteryDrawNum": "27202",
                "lotterySaleEndtime": "2027-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": i,
                        "infohubMatchId": str(5100 + i),
                        "matchName": "德甲",
                        "startTime": "2027-01-09 23:00:00",
                        "masterTeamAllName": f"四主{i}",
                        "guestTeamAllName": f"四客{i}",
                    }
                    for i in range(1, 5)
                ],
                "lastPoolDraw": {
                    "lotteryDrawNum": "27201",
                    "lotteryDrawTime": "2027-01-05",
                    "totalSaleAmount": "4,200,000",
                    "poolBalanceAfterDraw": "480,000",
                    "prizeLevelList": [
                        {
                            "prizeLevel": "一等奖",
                            "stakeCount": "12",
                            "stakeAmount": "185,000",
                            "totalPrizeamount": "2,220,000",
                        }
                    ],
                },
            }
        },
    }
    bqc_resp = {
        "success": True,
        "value": {
            "bqcMatch": {
                "lotteryDrawNum": "27302",
                "lotterySaleEndtime": "2099-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": i,
                        "infohubMatchId": str(6000 + i),
                        "matchName": "英超",
                        "startTime": "2099-01-09 23:00:00",
                        "masterTeamAllName": "阿森纳" if i == 1 else f"六主{i}",
                        "guestTeamAllName": "切尔西" if i == 1 else f"六客{i}",
                    }
                    for i in range(1, 7)
                ],
                "lastPoolDraw": {
                    "lotteryDrawNum": "27301",
                    "lotteryDrawTime": "2027-01-05",
                    "totalSaleAmount": "3,100,000",
                    "poolBalanceAfterDraw": "1,250,000",
                    "prizeLevelList": [
                        {
                            "prizeLevel": "一等奖",
                            "stakeCount": "4",
                            "stakeAmount": "390,000",
                            "totalPrizeamount": "1,560,000",
                        }
                    ],
                },
            }
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        param = request.url.params.get("param", "")
        if param.startswith("90,"):
            return httpx.Response(200, json=sfc_resp)
        if param.startswith("94,"):
            return httpx.Response(200, json=jqc_resp)
        if param.startswith("98,"):
            return httpx.Response(200, json=bqc_resp)
        return httpx.Response(404)

    conn = db.connect(settings.db_path, writable_peers=True)
    try:
        with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
            stats = zucai_official.sync_current(conn, settings, client)

        # Prior drawn periods for 94 (27201) and 98 (27301) must both be persisted!
        assert {"27002", "27001", "27202", "27201", "27302", "27301"}.issubset(
            set(stats.period_nos)
        )
        pid_jqc_last = pool_store.pool_period_id(conn, "goals4", "27201")
        pid_bqc_last = pool_store.pool_period_id(conn, "htft6", "27301")
        pid_bqc_cur = pool_store.pool_period_id(conn, "htft6", "27302")
        assert pid_jqc_last is not None
        assert pid_bqc_last is not None
        assert pid_bqc_cur is not None

        st_jqc_last = pool_store.pool_state_for_period(conn, pid_jqc_last)
        st_bqc_last = pool_store.pool_state_for_period(conn, pid_bqc_last)
        st_bqc_cur = pool_store.pool_state_for_period(conn, pid_bqc_cur)
        assert st_jqc_last is not None
        assert json.loads(str(st_jqc_last["prize_tiers"]))["jqc"]["tiers"][0][
            "stake_amount"
        ] == pytest.approx(185_000.0)
        assert st_bqc_last is not None
        assert json.loads(str(st_bqc_last["prize_tiers"]))["bqc"]["tiers"][0][
            "stake_amount"
        ] == pytest.approx(390_000.0)
        assert st_bqc_cur is not None
        assert st_bqc_cur["rollover_in"] == pytest.approx(1_250_000.0)

        # Link match 1 (infohubMatchId="6001") to a Fixture with a pre-sale Forecast.
        comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        hid = fx_store.upsert_team(conn, "阿森纳")
        aid = fx_store.upsert_team(conn, "切尔西")
        fid_1 = fx_store.upsert_fixture(
            conn, comp_id, "2099-01-09T15:00:00+00:00", hid, aid
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid_1,
                kind="jingcai",
                business_date="2099-01-09",
                code="周六001",
                source_match_id="6001",
                is_single=True,
            ),
        )
        grid = matrix_from_lambdas(1.65, 1.10, rho=-0.05)
        forecast_mod.insert_forecast(
            conn,
            fixture_id=fid_1,
            track="ml",
            model_version="dc-v1",
            content_hash="hash-htft6-m1",
            payload={
                "matrix": [list(r) for r in grid],
                "lambda_home": 1.65,
                "lambda_away": 1.10,
            },
            issued_at="2026-01-02T10:00:00+00:00",
        )
        measured_shares = {
            "hh": 0.24,
            "hd": 0.06,
            "ha": 0.03,
            "dh": 0.20,
            "dd": 0.17,
            "da": 0.10,
            "ah": 0.04,
            "ad": 0.05,
            "aa": 0.11,
        }
        inserted_shares = pool_store.ingest_measured_public_shares(
            conn,
            pid_bqc_cur,
            [pool_store.PoolShareInput(match_seq=1, shares=measured_shares)],
            source="public_feed_bqc",
            captured_at="2026-01-02T11:00:00+00:00",
            raw_payload_sha256="bqc-sha256-m1",
        )
        assert inserted_shares == 9
        conn.commit()
    finally:
        conn.close()

    expected_codes = ["hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa"]
    expected_labels = [
        "胜胜",
        "胜平",
        "胜负",
        "平胜",
        "平平",
        "平负",
        "负胜",
        "负平",
        "负负",
    ]
    with TestClient(create_app(settings)) as api_client:
        detail = api_client.get("/api/v1/pool/periods/27302?market_code=htft6")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert "半全场" in body["caliber"]
        assert len(body["matches"]) == 6
        for match in body["matches"]:
            assert [s["code"] for s in match["selections"]] == expected_codes
            assert [s["label"] for s in match["selections"]] == expected_labels

        m1 = body["matches"][0]
        assert m1["fixture_id"] == fid_1
        probs_m1 = [s["prob"] for s in m1["selections"]]
        assert all(isinstance(p, float) and p > 0.0 for p in probs_m1)
        assert all(s["prob_source"] == "model" for s in m1["selections"])
        assert sum(probs_m1) == pytest.approx(1.0, abs=1e-9)
        assert all(s["share_source"] == "measured" for s in m1["selections"])
        assert all(s["implied_odds"] is not None for s in m1["selections"])
        assert all(s["ev"] is not None for s in m1["selections"])

        m2 = body["matches"][1]
        assert m2["fixture_id"] is None
        assert all(s["prob"] is None for s in m2["selections"])
        assert all(s["prob_source"] == "none" for s in m2["selections"])

        # POST /api/v1/pool/states (200) updates htft6 rollover_in cleanly.
        upd = api_client.post(
            "/api/v1/pool/states",
            json={
                "period_no": "27302",
                "market_code": "htft6",
                "rollover_in": 3_600_000.0,
                "source": "manual",
            },
        )
        assert upd.status_code == 200, upd.text
        assert upd.json()["imported"] is True
        assert upd.json()["market_code"] == "htft6"

        # Canonical OpenAPI route POST /api/v1/pool-states (201) also accepts htft6
        # and enforces max_match_seq == 6 on void_match_seqs.
        bad_void = api_client.post(
            "/api/v1/pool-states",
            json={
                "period_no": "27302",
                "market_code": "htft6",
                "void_match_seqs": [7],
                "source": "manual",
            },
        )
        assert bad_void.status_code == 422

        ok_canon = api_client.post(
            "/api/v1/pool-states",
            json={
                "period_no": "27302",
                "market_code": "htft6",
                "rollover_in": 3_800_000.0,
                "first_prize": 210_000.0,
                "void_match_seqs": [6],
                "source": "manual",
            },
        )
        assert ok_canon.status_code == 201, ok_canon.text

        detail_after = api_client.get("/api/v1/pool/periods/27302?market_code=htft6")
        assert detail_after.status_code == 200
        state_after = detail_after.json()["state"]
        assert state_after["rollover_in"] == pytest.approx(3_800_000.0)
        assert state_after["prize_tiers"]["bqc"]["void_match_seqs"] == [6]


def test_ex_h4_3_fotmob_bijection_reverse_collision_and_adjacent_10m_link(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """
    Ex-H4.3 Seam 1:
    - Reverse 1-to-many collision: two local Fixtures with same home/away IDs
      scheduled 5m apart matching 1 FotMob schedule entry -> BOTH become
      status='ambiguous' (linked == 0, ambiguous == 2).
    - Pre-existing DB occupancy: if another Fixture already holds status='linked'
      on external match_id, a second colliding local Fixture becomes 'ambiguous'.
    - Adjacent boundary: 1-to-1 match at exact <= 10m difference links normally
      and tasks.fotmob_sync fetches predicted lineups into Silver.
    """
    import json

    from goalx_backend import tasks
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.models import Tier

    layout = StorageLayout(
        state_root=tmp_path / "v2fotmob",
        lake_root=tmp_path / "v2fotmob" / "lake",
    )
    storage_schemas.init_storage_v2(layout)
    settings = Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        state_root=layout.state_root,
        corpus_root=layout.lake_dir,
        enable_embedded_scheduler=False,
    )

    conn = db.connect(settings.db_path, writable_peers=True)
    try:
        comp_epl = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        comp_cup = fx_store.upsert_competition(conn, "英联杯", tier=Tier.TIER2)
        hid = fx_store.upsert_team(conn, "阿森纳")
        aid = fx_store.upsert_team(conn, "切尔西")
        alias_sql = (
            "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'srct_en', ?)"
        )
        conn.execute(alias_sql, (hid, "Arsenal"))
        conn.execute(alias_sql, (aid, "Chelsea"))

        # Two local Fixtures with identical (home_team_id, away_team_id) 5m apart.
        fid_a = fx_store.upsert_fixture(
            conn, comp_epl, "2027-01-10T15:00:00+00:00", hid, aid
        )
        fid_b = fx_store.upsert_fixture(
            conn, comp_cup, "2027-01-10T15:05:00+00:00", hid, aid
        )
        conn.commit()

        stats_col = mapping.auto_link_fotmob_schedule(
            conn,
            [
                {
                    "id": "fm-shared-1",
                    "home_name": "Arsenal",
                    "away_name": "Chelsea",
                    "kickoff_utc": "2027-01-10T15:02:00Z",
                }
            ],
            tolerance_minutes=10,
        )
        assert stats_col["linked"] == 0
        assert stats_col["ambiguous"] == 2
        for fid in (fid_a, fid_b):
            row = conn.execute(
                "SELECT source_match_id, status, meta FROM source_match_links "
                "WHERE fixture_id = ? AND source = 'fotmob'",
                (fid,),
            ).fetchone()
            assert row is not None
            assert row["source_match_id"] is None
            assert row["status"] == "ambiguous"
            meta_obj = json.loads(str(row["meta"]))
            assert "fm-shared-1" in meta_obj["candidates"]
            assert sorted(meta_obj["collision_fixtures"]) == sorted([fid_a, fid_b])

        # Pre-existing DB occupancy guard: fid_existing already owns 'fm-taken-9'
        # (e.g. kickoff shifted by 25m so only fid_dup is inside ±10m today).
        hid2 = fx_store.upsert_team(conn, "利物浦")
        aid2 = fx_store.upsert_team(conn, "曼城")
        conn.execute(alias_sql, (hid2, "Liverpool"))
        conn.execute(alias_sql, (aid2, "Man City"))
        fid_existing = fx_store.upsert_fixture(
            conn, comp_epl, "2027-01-10T16:30:00+00:00", hid2, aid2
        )
        conn.execute(
            """
            INSERT INTO source_match_links (
                fixture_id, source, source_match_id, method, status,
                meta, mapped_at, confirmed_at, evidence
            ) VALUES (
                ?, 'fotmob', 'fm-taken-9', 'manual', 'linked', '{}',
                '2027-01-09T00:00:00+00:00', '2027-01-09T00:00:00+00:00', 'manual'
            )
            """,
            (fid_existing,),
        )
        fid_dup = fx_store.upsert_fixture(
            conn, comp_cup, "2027-01-10T17:00:00+00:00", hid2, aid2
        )
        conn.commit()

        stats_occ = mapping.auto_link_fotmob_schedule(
            conn,
            [
                {
                    "id": "fm-taken-9",
                    "home_name": "Liverpool",
                    "away_name": "Man City",
                    "kickoff_utc": "2027-01-10T17:02:00Z",
                }
            ],
            tolerance_minutes=10,
        )
        assert stats_occ["linked"] == 0
        assert stats_occ["ambiguous"] == 1
        dup_row = conn.execute(
            "SELECT source_match_id, status FROM source_match_links "
            "WHERE fixture_id = ? AND source = 'fotmob'",
            (fid_dup,),
        ).fetchone()
        assert tuple(dup_row) == (None, "ambiguous")

        # Adjacent boundary: 1-to-1 match at exact 10m boundary links & syncs lineups.
        hid3 = fx_store.upsert_team(conn, "热刺")
        aid3 = fx_store.upsert_team(conn, "纽卡斯尔")
        conn.execute(alias_sql, (hid3, "Tottenham"))
        conn.execute(alias_sql, (aid3, "Newcastle"))
        fid_ok = fx_store.upsert_fixture(
            conn, comp_epl, "2027-01-10T18:00:00+00:00", hid3, aid3
        )
        conn.commit()
    finally:
        conn.close()

    fetched_detail_ids: list[str] = []

    def _fm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/matches"):
            return httpx.Response(
                200,
                json={
                    "leagues": [
                        {
                            "matches": [
                                {
                                    "id": "fm-clean-10m",
                                    "home": {"name": "Tottenham"},
                                    "away": {"name": "Newcastle"},
                                    "status": {"utcTime": "2027-01-10T18:10:00Z"},
                                }
                            ]
                        }
                    ]
                },
            )
        if request.url.path.endswith("/matchDetails"):
            mid_param = str(request.url.params.get("matchId") or "")
            fetched_detail_ids.append(mid_param)
            starters = (
                [{"id": 7, "name": "Son", "position": "LW"}]
                if mid_param == "fm-clean-10m"
                else []
            )
            return httpx.Response(
                200,
                json={
                    "general": {"matchTimeUTC": "2027-01-10T18:10:00Z"},
                    "content": {
                        "lineup": {
                            "confirmed": False,
                            "homeTeam": {
                                "id": 8586,
                                "isPredicted": True,
                                "starters": starters,
                            },
                            "awayTeam": {"id": 10261, "isPredicted": True},
                        }
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_fm_handler)) as fm_client:
        sync_out = tasks.fotmob_sync(
            settings=settings,
            client=fm_client,
            now=datetime(2027, 1, 10, 12, 0, tzinfo=UTC),
        )
    assert sync_out["auto_link"]["linked"] == 1
    assert sync_out["silver"]["lineup_rows"] == 1
    assert set(fetched_detail_ids) == {"fm-clean-10m", "fm-taken-9"}
    assert "fm-shared-1" not in fetched_detail_ids

    verify_conn = db.connect(settings.db_path)
    try:
        ok_row = verify_conn.execute(
            "SELECT source_match_id, status, method FROM source_match_links "
            "WHERE fixture_id = ? AND source = 'fotmob'",
            (fid_ok,),
        ).fetchone()
        assert tuple(ok_row) == ("fm-clean-10m", "linked", "kickoff_exact")
    finally:
        verify_conn.close()
