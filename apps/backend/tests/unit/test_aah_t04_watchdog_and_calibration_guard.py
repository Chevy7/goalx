"""Tests for Ticket 04: external triad heartbeat watchdog & calibration guard."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from goalx_backend import schedules
from goalx_backend import watchdog as wd
from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app

MARKER = "/Users/chevy/Desktop/code/goalx/.venv"
GOALX_API_CMD = (
    f"{MARKER}/bin/python3 -m goalx_backend.server"
    " goalx_backend.main:app --interface asgi --host 127.0.0.1 --port 8000 --workers 1"
)
FOREIGN_API_CMD = (
    "/Users/chevy/Desktop/code/goalx-other/.venv/bin/python3"
    " -m goalx_backend.server goalx_backend.main:app"
)
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def _health(cmdlines: list[str]) -> wd.StackHealth:
    return wd.classify_stack(cmdlines, venv_marker=MARKER)


def _boom_spawn() -> wd.PullupResult:
    raise AssertionError("MUST NOT spawn a second server process")


def test_stack_watchdog_moved_to_dead_deployments() -> None:
    assert "stack-watchdog" not in schedules.RESUME_DEPLOYMENTS
    assert "stack-watchdog" in schedules.DEAD_DEPLOYMENTS


def test_scheduler_persists_heartbeat_json_atomically(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    clock = [NOW]

    async def _exercise() -> dict[str, Any]:
        sched = schedules.EmbeddedScheduler(
            [],
            store,
            auto_catchup=False,
            now_fn=lambda: clock[0],
        )
        sched.start()
        try:
            hb_path = store.root / "runtime" / "scheduler_heartbeat.json"
            assert hb_path.is_file()
            first = json.loads(hb_path.read_text(encoding="utf-8"))
            assert first["running"] is True
            assert first["heartbeat_at"] == NOW.isoformat()

            clock[0] = NOW + timedelta(minutes=2)
            await sched.check_wakeup()
            second = json.loads(hb_path.read_text(encoding="utf-8"))
            assert second["heartbeat_at"] == (NOW + timedelta(minutes=2)).isoformat()
            return second
        finally:
            await sched.stop()

    try:
        data = asyncio.run(_exercise())
        assert data["active_jobs"] == []
    finally:
        store.close()


def test_readyz_exact_two_keys_without_scheduler_and_adds_heartbeat_with_scheduler(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "goalx.db"
    conn = connect(db_path)
    version = migrate(conn)
    conn.close()
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        r_none = client.get("/readyz")
        assert r_none.status_code == 200
        assert r_none.json() == {
            "status": "ready",
            "schema_version": str(version),
        }

        class _StubScheduler:
            def snapshot(self) -> dict[str, object]:
                return {
                    "running": True,
                    "heartbeat_at": NOW.isoformat(),
                }

        app.state.scheduler = _StubScheduler()
        r_sched = client.get("/readyz")
        assert r_sched.status_code == 200
        body = r_sched.json()
        assert body["status"] == "ready"
        assert body["schema_version"] == str(version)
        assert body["heartbeat_at"] == NOW.isoformat()
        assert body["scheduler_running"] == "true"


def test_watchdog_all_four_verdicts(tmp_path: Path) -> None:
    log_path = tmp_path / "watchdog.log"
    lock_path = tmp_path / "watchdog.lock"
    hold_path = tmp_path / "watchdog.hold"
    alerts: list[tuple[str, str]] = []

    # 1. healthy: PID alive + /readyz 200 + fresh heartbeat_at
    out_healthy = wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=lambda: (
            200,
            {
                "status": "ready",
                "schema_version": "80",
                "heartbeat_at": (NOW - timedelta(minutes=2)).isoformat(),
                "scheduler_running": "true",
            },
        ),
        spawn=_boom_spawn,
        alert_fn=lambda t, b: alerts.append((t, b)),
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_healthy["verdict"] == "healthy"
    assert out_healthy["action"] == "noop"
    assert alerts == []

    # 2. dead -> pullup
    spawned: list[str] = []
    out_dead = wd.run_watchdog_cycle(
        probe=lambda: _health([]),
        spawn=lambda: (spawned.append("yes"), wd.PullupResult("up", 9001, wd.HEALTHY))[
            1
        ],
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert spawned == ["yes"]
    assert out_dead["verdict"] == "dead"
    assert out_dead["action"] == "pullup"

    # 3a. unresponsive_hang: PID alive + /readyz timeout -> alert_only, ZERO spawn
    def _timeout() -> tuple[int, dict[str, Any]]:
        raise TimeoutError("event loop hung")

    out_hang_timeout = wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=_timeout,
        spawn=_boom_spawn,
        alert_fn=lambda t, b: alerts.append((t, b)),
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_hang_timeout["verdict"] == "unresponsive_hang"
    assert out_hang_timeout["action"] == "alert_only"
    assert len(alerts) == 1
    assert "event=unresponsive-hang" in log_path.read_text(encoding="utf-8")

    # 3b. unresponsive_hang: PID alive + /readyz 200 but heartbeat stale 15m
    out_hang_stale = wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=lambda: (
            200,
            {
                "status": "ready",
                "schema_version": "80",
                "heartbeat_at": (NOW - timedelta(minutes=15)).isoformat(),
                "scheduler_running": "true",
            },
        ),
        spawn=_boom_spawn,
        alert_fn=lambda t, b: alerts.append((t, b)),
        max_heartbeat_staleness_seconds=600.0,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_hang_stale["verdict"] == "unresponsive_hang"
    assert out_hang_stale["action"] == "alert_only"
    assert len(alerts) == 2

    # 4a. foreign_or_held: watchdog.hold blocks BOTH dead and unresponsive_hang
    hold_path.touch()
    out_held_dead = wd.run_watchdog_cycle(
        probe=lambda: _health([]),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        hold_path=hold_path,
        external=True,
        now=NOW,
    )
    assert out_held_dead["verdict"] == "foreign_or_held"
    assert out_held_dead["action"] == "hold"

    out_held_hang = wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=_timeout,
        spawn=_boom_spawn,
        alert_fn=lambda t, b: alerts.append((t, b)),
        log_path=log_path,
        lock_path=lock_path,
        hold_path=hold_path,
        external=True,
        now=NOW,
    )
    assert out_held_hang["verdict"] == "foreign_or_held"
    assert out_held_hang["action"] == "hold"
    assert len(alerts) == 2  # no alert emitted while held

    # 4b. foreign_or_held: foreign worktree process present
    hold_path.unlink()
    out_foreign = wd.run_watchdog_cycle(
        probe=lambda: _health([FOREIGN_API_CMD]),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_foreign["verdict"] == "foreign_or_held"
    assert out_foreign["action"] == "hold"


def _write_fresh_scheduler_heartbeat(corpus_root: Path, hb_path: Path) -> None:
    store = CorpusStore(corpus_root)
    try:

        async def _start_and_stop() -> None:
            sched = schedules.EmbeddedScheduler(
                [], store, auto_catchup=False, now_fn=lambda: NOW
            )
            sched.start()
            await sched.stop()

        asyncio.run(_start_and_stop())
        hb_path.write_text(
            json.dumps(
                {
                    "running": True,
                    "heartbeat_at": (NOW - timedelta(minutes=1)).isoformat(),
                }
            ),
            encoding="utf-8",
        )
    finally:
        store.close()


def _run_ext_cycle(
    client: TestClient,
    hb_path: Path,
    log_path: Path,
    lock_path: Path,
    hold_path: Path,
    alerts: list[tuple[str, str]],
) -> dict[str, object]:
    return wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=lambda: (200, client.get("/readyz").json()),
        heartbeat_probe=lambda: wd.default_heartbeat_file_probe(hb_path),
        spawn=_boom_spawn,
        alert_fn=lambda t, b: alerts.append((t, b)),
        log_path=log_path,
        lock_path=lock_path,
        external=True,
        hold_path=hold_path,
        now=NOW,
    )


def test_external_watchdog_dual_heartbeat_file_and_morning_check(
    tmp_path: Path,
) -> None:
    from goalx_backend import morning_check as mc

    db_path = tmp_path / "goalx.db"
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    corpus_root = tmp_path / "corpus"
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=tmp_path / "research.db",
        corpus_root=corpus_root,
        enable_embedded_scheduler=False,
    )
    log_path = tmp_path / "watchdog.log"
    lock_path = tmp_path / "watchdog.lock"
    hold_path = tmp_path / "watchdog.hold"
    hb_path = wd.scheduler_heartbeat_path(corpus_root)
    alerts: list[tuple[str, str]] = []

    app = create_app(settings)
    with TestClient(app) as client:
        # Case 1: /readyz 200 {"status": "ready"} without heartbeat_at -> hang!
        out_missing_http = _run_ext_cycle(
            client, hb_path, log_path, lock_path, hold_path, alerts
        )
        assert out_missing_http["verdict"] == "unresponsive_hang"
        assert out_missing_http["action"] == "alert_only"
        assert out_missing_http["reason"] == "heartbeat_missing"

        # Case 2: active HTTP scheduler snapshot, but on-disk file missing -> hang!
        class _StubScheduler:
            def snapshot(self) -> dict[str, object]:
                return {
                    "running": True,
                    "heartbeat_at": (NOW - timedelta(minutes=1)).isoformat(),
                }

        app.state.scheduler = _StubScheduler()
        out_missing_file = _run_ext_cycle(
            client, hb_path, log_path, lock_path, hold_path, alerts
        )
        assert out_missing_file["verdict"] == "unresponsive_hang"
        assert out_missing_file["reason"] == "heartbeat_missing"

        # Case 3: on-disk file reports running=False -> hang!
        hb_path.parent.mkdir(parents=True, exist_ok=True)
        hb_path.write_text(
            json.dumps({"running": False, "heartbeat_at": NOW.isoformat()}),
            encoding="utf-8",
        )
        out_stopped_file = _run_ext_cycle(
            client, hb_path, log_path, lock_path, hold_path, alerts
        )
        assert out_stopped_file["verdict"] == "unresponsive_hang"
        assert out_stopped_file["reason"] == "scheduler_not_running"

        # Case 4: on-disk file stale by 15m (> 600s) -> hang!
        hb_path.write_text(
            json.dumps(
                {
                    "running": True,
                    "heartbeat_at": (NOW - timedelta(minutes=15)).isoformat(),
                }
            ),
            encoding="utf-8",
        )
        out_stale_file = _run_ext_cycle(
            client, hb_path, log_path, lock_path, hold_path, alerts
        )
        assert out_stale_file["verdict"] == "unresponsive_hang"
        assert str(out_stale_file["reason"]).startswith("heartbeat_stale:")
        assert len(alerts) == 4

        # Case 5: real EmbeddedScheduler writes fresh heartbeat file -> healthy!
        _write_fresh_scheduler_heartbeat(corpus_root, hb_path)
        out_ok = _run_ext_cycle(client, hb_path, log_path, lock_path, hold_path, alerts)
        assert out_ok["verdict"] == "healthy"
        assert out_ok["action"] == "noop"
        assert len(alerts) == 4

    # Morning check detects the 4 recent unresponsive-hang events in watchdog.log.
    mc_item = mc.check_watchdog(
        log_path,
        now=NOW,
        probe=lambda: _health([GOALX_API_CMD]),
        hold_path=hold_path,
    )
    assert mc_item.status == mc.DEGRADED
    assert "假死 4 次" in mc_item.detail


# --- Slice 2: CalibrationArtifact expiry sentinel & morning check ---


def _build_signed_artifact(
    path: Path,
    *,
    available: datetime,
    expires: datetime,
    policy_version: str = "strict_change_5m",
) -> Any:
    from goalx_backend.modelling import calibrated

    bucket = calibrated.Bucket("had", 1, "tier1", 1, ())
    cell = calibrated.Cell(
        version="tmp",
        model=calibrated.MODEL,
        policy=policy_version,
        bucket=bucket,
        available=available,
        expires=expires,
        floor=0.015,
        shocks=((0.02, -0.01, 0.0, 0.0),),
        validated=True,
        support_matches=120,
        support_weeks=32,
    )
    art = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version=policy_version,
        train_window_bounds=(
            (available - timedelta(days=90)).isoformat(),
            (available - timedelta(days=1)).isoformat(),
        ),
        touch_registration_id="touch-dev-01",
        available=available,
        expires=expires,
        cells={bucket: cell},
    )
    calibrated.write_calibration_artifact(path, art)
    return art


def test_calibration_artifact_inspect_thresholds(tmp_path: Path) -> None:
    from goalx_backend.modelling import calibrated

    missing = calibrated.inspect_calibration_artifact(None, now=NOW)
    assert missing.status == "missing"
    assert missing.diagnostic_only is True

    art_path = tmp_path / "cal.json"
    art = _build_signed_artifact(
        art_path,
        available=NOW - timedelta(days=30),
        expires=NOW + timedelta(days=10),
    )
    healthy = calibrated.inspect_calibration_artifact(art_path, now=NOW)
    assert healthy.status == "healthy"
    assert healthy.diagnostic_only is False
    assert healthy.sha256 == art.sha256
    assert healthy.remaining_hours is not None
    assert healthy.remaining_hours > 168.0

    mismatch = calibrated.inspect_calibration_artifact(
        art_path, now=NOW, expected_policy="other_policy"
    )
    assert mismatch.status == "version_mismatch"
    assert mismatch.diagnostic_only is True

    expiring = calibrated.inspect_calibration_artifact(
        art_path, now=art.expires - timedelta(days=5)
    )
    assert expiring.status == "expiring_soon"
    assert expiring.diagnostic_only is False
    assert expiring.remaining_hours == pytest.approx(120.0, abs=0.1)

    one_sec_past = art.expires + timedelta(seconds=1)
    expired = calibrated.inspect_calibration_artifact(art_path, now=one_sec_past)
    assert expired.status == "expired_fail_closed"
    assert expired.diagnostic_only is True

    bucket = calibrated.Bucket("had", 1, "tier1", 1, ())
    resolved_cell, err = art.resolve(bucket, "strict_change_5m", one_sec_past)
    assert resolved_cell is None
    assert err is not None


def test_calibration_artifact_sentinel_api_and_morning_check(tmp_path: Path) -> None:
    from goalx_backend import morning_check as mc
    from goalx_backend.data import ops_sentinel
    from goalx_backend.db import connect_research

    art_path = tmp_path / "cal.json"
    art = _build_signed_artifact(
        art_path,
        available=NOW - timedelta(days=30),
        expires=NOW + timedelta(days=10),
    )
    db_path = tmp_path / "ops.db"
    res_path = tmp_path / "res.db"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    conn = connect(db_path)
    migrate(conn)
    rconn = connect_research(res_path)
    store = CorpusStore(corpus_root)
    settings = Settings(
        _env_file=None,
        db_path=db_path,
        research_db_path=res_path,
        corpus_root=corpus_root,
        calibration_artifact_path=art_path,
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_min_free_disk_gib=0.1,
    )
    try:
        five_days_before = art.expires - timedelta(days=5)
        snap_warn = ops_sentinel.ops_sentinel_snapshot(
            conn, rconn, store, settings, now=five_days_before
        )
        assert snap_warn["calibration"]["status"] == "expiring_soon"
        assert snap_warn["calibration"]["diagnostic_only"] is False
        assert any(
            f["fingerprint"] == "calibration_artifact_expiring_soon"
            and f["severity"] == "warning"
            for f in snap_warn["findings"]
        )
        mc_warn = mc.check_calibration_artifact(settings, now=five_days_before)
        assert mc_warn.status == mc.DEGRADED
        assert "120.0" in mc_warn.detail

        one_sec_past = art.expires + timedelta(seconds=1)
        snap_red = ops_sentinel.ops_sentinel_snapshot(
            conn, rconn, store, settings, now=one_sec_past
        )
        assert snap_red["overall_status"] == "alert"
        assert snap_red["calibration"]["status"] == "expired_fail_closed"
        assert snap_red["calibration"]["diagnostic_only"] is True
        mc_red = mc.check_calibration_artifact(settings, now=one_sec_past)
        assert mc_red.status == mc.FAIL
        assert "diagnostic_only" in mc_red.detail

        with TestClient(create_app(settings)) as client:
            resp = client.get("/api/v1/ops/sentinel")
            assert resp.status_code == 200
            body = resp.json()
            assert "calibration" in body
            assert set(body["calibration"]) == {
                "status",
                "diagnostic_only",
                "artifact_version",
                "sha256",
                "expires_at",
                "remaining_hours",
                "reason",
            }
    finally:
        store.close()
        rconn.close()
        conn.close()


# --- Slice 3: calibration-refresh CLI subcommand ---


def _write_calibration_samples_json(
    path: Path,
    *,
    base: datetime,
    n_samples: int = 24,
    include_sealed: bool = False,
) -> tuple[datetime, datetime]:
    """Write valid dev-window samples bundle matching challenge.Design & Access."""
    edges = [
        base,
        base + timedelta(days=90),
        base + timedelta(days=180),
        base + timedelta(days=270),
        base + timedelta(days=360),  # SEALED start
        base + timedelta(days=420),
        base + timedelta(days=480),
    ]
    sealed_start = edges[4]
    touched_sids: list[str] = []
    samples: list[dict[str, Any]] = []
    for i in range(n_samples):
        sid = f"dev-{i:04d}"
        touched_sids.append(sid)
        cut = base + timedelta(days=10 + i * 10)
        if include_sealed and i == n_samples - 1:
            cut = sealed_start + timedelta(days=5)
        samples.append(
            {
                "sid": sid,
                "version": "v1",
                "cut": cut.isoformat(),
                "features_at": (cut - timedelta(minutes=10)).isoformat(),
                "ready": (cut + timedelta(hours=3)).isoformat(),
                "market": "had",
                "line": None,
                "benchmark": "srct:1x2:177",
                "quote": "sporttery:had:h",
                "grade": "strict",
                "bucket": {
                    "market": "had",
                    "price_band": 1,
                    "tier": "tier1",
                    "horizon": 1,
                    "dimensions": [],
                },
                "policy": "strict_change_5m",
                "model": "m1-joint-v1",
                "probability": 0.55 if i % 2 == 0 else 0.45,
                "hit": i % 2 == 0,
                "outcome_code": "h",
                "outcome_class": 0 if i % 2 == 0 else 2,
                "odds": 1.9 if i % 2 == 0 else 2.2,
                "market_group": "had",
                "delta_log": [0.02, -0.01, 0.0, 0.0],
                "overdispersed_probability": 0.54 if i % 2 == 0 else 0.46,
            }
        )
    payload = {
        "origin": "manifest-dev-v1",
        "design_edges": [e.isoformat() for e in edges],
        "touched_sids": touched_sids,
        "reserved_sids": [],
        "contaminated_sids": [],
        "samples": samples,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return base + timedelta(days=350), sealed_start


def test_cli_calibration_refresh_success_and_rejections(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from goalx_backend import cli
    from goalx_backend.modelling import calibrated

    base = datetime(2025, 1, 1, tzinfo=UTC)
    samples_path = tmp_path / "samples.json"
    train_until, sealed_start = _write_calibration_samples_json(samples_path, base=base)
    out_path = tmp_path / "candidate_cal.json"
    report_path = tmp_path / "candidate_report.json"

    # 1. Valid clean dev refresh writes SHA-256 signed artifact + report
    rc = cli.main(
        [
            "calibration-refresh",
            "--samples",
            str(samples_path),
            "--output",
            str(out_path),
            "--touch-id",
            "touch-dev-refresh-1",
            "--train-until",
            train_until.isoformat(),
            "--policy-version",
            "strict_change_5m",
            "--valid-days",
            "60",
            "--sealed-start",
            sealed_start.isoformat(),
            "--report-output",
            str(report_path),
        ]
    )
    assert rc == 0
    assert out_path.is_file()
    assert report_path.is_file()

    loaded = calibrated.load_calibration_artifact(
        out_path, expected_policy="strict_change_5m"
    )
    assert loaded.status == "ok"
    assert loaded.artifact is not None
    assert loaded.artifact.touch_registration_id == "touch-dev-refresh-1"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["sha256"] == loaded.artifact.sha256
    assert "comparison" in report
    assert "classic" in report["comparison"]
    assert "ece" in report["comparison"]["classic"]
    assert "logloss" in report["comparison"]["classic"]
    capsys.readouterr()

    # 2. Empty --touch-id rejected BEFORE fitting
    bad_out = tmp_path / "bad_touch.json"
    with pytest.raises((SystemExit, ValueError)):
        cli.main(
            [
                "calibration-refresh",
                "--samples",
                str(samples_path),
                "--output",
                str(bad_out),
                "--touch-id",
                "   ",
                "--train-until",
                train_until.isoformat(),
                "--sealed-start",
                sealed_start.isoformat(),
            ]
        )
    assert not bad_out.exists()

    # 3. train_until >= sealed_start rejected BEFORE fitting
    with pytest.raises((SystemExit, ValueError, PermissionError)):
        cli.main(
            [
                "calibration-refresh",
                "--samples",
                str(samples_path),
                "--output",
                str(bad_out),
                "--touch-id",
                "touch-bad-window",
                "--train-until",
                sealed_start.isoformat(),
                "--sealed-start",
                sealed_start.isoformat(),
            ]
        )
    assert not bad_out.exists()

    # 4. Sample inside sealed window rejected BEFORE fitting
    sealed_samples_path = tmp_path / "samples_sealed.json"
    _write_calibration_samples_json(sealed_samples_path, base=base, include_sealed=True)
    with pytest.raises((SystemExit, PermissionError)):
        cli.main(
            [
                "calibration-refresh",
                "--samples",
                str(sealed_samples_path),
                "--output",
                str(bad_out),
                "--touch-id",
                "touch-sealed-sample",
                "--train-until",
                train_until.isoformat(),
                "--sealed-start",
                sealed_start.isoformat(),
            ]
        )
    assert not bad_out.exists()


def test_cli_watchdog_propagates_nonzero_exit_and_pullup_injects_launchd_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-4 regression: cli watchdog propagates rc=1 and pull_up_stack injects PATH."""
    from goalx_backend import cli

    monkeypatch.setattr(wd, "main", lambda *, probe_only=False: 1)
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["watchdog"])
    assert exc_info.value.code == 1

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    captured_env: dict[str, str] = {}

    class _DummyProc:
        pid = 4242

        def poll(self) -> int | None:
            return None

    def _fake_popen(_args: Any, **kwargs: Any) -> _DummyProc:
        captured_env.update(kwargs.get("env") or {})
        return _DummyProc()

    states = iter([_health([]), _health([GOALX_API_CMD])])
    res = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=lambda: next(states),
        popen=_fake_popen,
        sleep=lambda _s: None,
    )
    assert res.outcome == "up"
    path_parts = captured_env["PATH"].split(":")
    assert "/opt/homebrew/bin" in path_parts
    assert "/usr/local/bin" in path_parts
