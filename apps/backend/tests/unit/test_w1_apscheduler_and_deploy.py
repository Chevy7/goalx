"""Wave 1 Ticket 05 tests: de-Prefect, APScheduler 3.11, spawn pool, token bucket."""

from __future__ import annotations

import asyncio
import json
import os
import plistlib
import sys
import threading
import time
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from goalx_backend import cli, rate_limit, schedules, server
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.datasets import ScheduledJob
from goalx_backend.ops_deploy import (
    MacOSDeployConfig,
    deploy_macos,
    render_launchagent_plist,
)
from goalx_backend.subprocess_pool import BoundedSubprocessExecutor

REPO_ROOT = Path(__file__).resolve().parents[4]


def _sample_pid_job() -> dict[str, object]:
    """Top-level importable target for spawn subprocess pool test."""
    return {"pid": os.getpid()}


def test_prefect_removed_and_versions_updated() -> None:
    cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    deps = "\n".join(cfg["project"]["dependencies"])
    assert "prefect" not in deps
    assert "apscheduler>=3.11" in deps
    assert "fastapi>=0.139" in deps
    lock_text = (REPO_ROOT / "uv.lock").read_text()
    assert 'name = "prefect"' not in lock_text
    taskfile = (REPO_ROOT / "Taskfile.yml").read_text()
    assert "PREFECT_HOME" not in taskfile
    assert "4201" not in taskfile
    assert "prefect server start" not in taskfile


def test_server_enforces_single_worker() -> None:
    base = ["goalx_backend.main:app", "--interface", "asgi", "--port", "8000"]
    assert server.enforce_single_worker(base) == [*base, "--workers", "1"]
    assert server.enforce_single_worker([*base, "--workers", "1"]) == [
        *base,
        "--workers",
        "1",
    ]
    for bad in (
        [*base, "--workers", "2"],
        [*base, "--workers=4"],
        [*base, "-w", "2"],
        [*base, "-w3"],
        [*base, "--workers"],
    ):
        with pytest.raises(SystemExit, match="D-5"):
            server.enforce_single_worker(bad)


def test_embedded_scheduler_catchup_and_wakeup_drift(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    runs: list[str] = []
    # 2026-12-25 10:05 Asia/Shanghai == 02:05 UTC
    wall = [datetime(2026, 12, 25, 2, 5, tzinfo=UTC)]
    mono = [100.0]

    job = ScheduledJob(
        key="sample-daily",
        name="protocol-v1",
        job_name="sample-daily",
        cron="0 10 * * *",
        timezone="Asia/Shanghai",
        func=lambda: runs.append("ran") or {"ok": True},
        entrypoint="tests.unit.test_w1_apscheduler_and_deploy:_sample_pid_job",
        heavy=False,
        catchup=True,
    )

    async def _run() -> None:
        sched = schedules.EmbeddedScheduler(
            [job],
            store,
            auto_catchup=False,
            run_heavy_in_subprocess=False,
            now_fn=lambda: wall[0],
            monotonic_fn=lambda: mono[0],
        )
        # Missing watermark → catch-up runs job once
        ran_first = await sched.run_catchup()
        assert ran_first == ["sample-daily"]
        assert runs == ["ran"]
        # Watermark fresh → second catch-up is a no-op
        ran_second = await sched.run_catchup()
        assert ran_second == []
        assert runs == ["ran"]
        # Seed baseline wakeup tick, then simulate macOS sleep jump (wall +1d, mono +5s)
        await sched.check_wakeup()
        wall[0] = wall[0] + timedelta(days=1)
        mono[0] = mono[0] + 5.0
        jump = await sched.check_wakeup()
        assert jump > 60.0
        assert runs == ["ran", "ran"]
        snap = sched.snapshot()
        assert snap["last_catchup_jobs"] == ["sample-daily"]
        assert isinstance(snap["last_wakeup_jump_seconds"], float)

    try:
        asyncio.run(_run())
    finally:
        store.close()


def test_bounded_subprocess_executor_uses_spawn_child() -> None:
    with pytest.raises(ValueError, match="max_workers"):
        BoundedSubprocessExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_workers"):
        BoundedSubprocessExecutor(max_workers=5)

    executor = BoundedSubprocessExecutor(max_workers=1, max_tasks_per_child=2)
    try:
        result = asyncio.run(
            executor.run_entrypoint_async(f"{__name__}:_sample_pid_job")
        )
        assert isinstance(result["pid"], int)
        assert result["pid"] != os.getpid()
    finally:
        executor.shutdown(wait=True, timeout=5.0)


def test_priority_token_bucket_prefers_live_over_backfill() -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    # Fast real-clock bucket (10 tokens/sec -> 100ms refill) to avoid flakiness
    bucket = rate_limit.PriorityTokenBucket(rate_per_minute=600.0, capacity=1.0)
    assert bucket.try_acquire(rate_limit.PRIORITY_LIVE) is True
    assert bucket.try_acquire(rate_limit.PRIORITY_BACKFILL) is False

    order: list[str] = []
    ready_backfill = threading.Event()
    ready_live = threading.Event()

    def worker(label: str, priority: int, started: threading.Event) -> None:
        started.set()
        assert bucket.acquire(priority, timeout=5.0) is True
        order.append(label)

    # First enqueue backfill waiter while bucket is empty
    t_backfill = threading.Thread(
        target=worker, args=("backfill", rate_limit.PRIORITY_BACKFILL, ready_backfill)
    )
    t_backfill.start()
    ready_backfill.wait(timeout=2.0)
    time.sleep(0.01)

    # Then enqueue live waiter BEFORE the next token refills
    t_live = threading.Thread(
        target=worker, args=("live", rate_limit.PRIORITY_LIVE, ready_live)
    )
    t_live.start()
    ready_live.wait(timeout=2.0)

    t_backfill.join(timeout=5.0)
    t_live.join(timeout=5.0)
    assert order == ["live", "backfill"]
    stats = bucket.stats()
    assert stats["granted"] == {
        rate_limit.PRIORITY_LIVE: 2,
        rate_limit.PRIORITY_BACKFILL: 1,
    }
    _ = clock()


def test_deploy_macos_plist_and_cli_lifecycle(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plist_path = tmp_path / "LaunchAgents" / "org.goalx.workstation.plist"
    log_dir = tmp_path / "logs"
    cfg = MacOSDeployConfig(
        repo_root=REPO_ROOT,
        python_executable=tmp_path / "python3",
        plist_path=plist_path,
        log_dir=log_dir,
        port=8000,
    )
    cfg.python_executable.write_text("#!/bin/sh\n")
    raw = render_launchagent_plist(cfg)
    parsed = plistlib.loads(raw)
    assert parsed["Label"] == "org.goalx.workstation"
    assert "--workers" in parsed["ProgramArguments"]
    assert parsed["ProgramArguments"][-2:] == ["--workers", "1"]
    assert parsed["KeepAlive"] is True
    assert parsed["RunAtLoad"] is True
    env = parsed["EnvironmentVariables"]
    assert env["GOALX_ENABLE_EMBEDDED_SCHEDULER"] == "1"
    assert all("PREFECT" not in key for key in env)
    assert parsed["SoftResourceLimits"] == {"NumberOfFiles": 32768}
    assert parsed["HardResourceLimits"] == {"NumberOfFiles": 61440}

    pre = deploy_macos(cfg, mode="precheck")
    assert pre["mode"] == "precheck"

    rc = cli.main(
        [
            "ops",
            "deploy-macos",
            "--mode",
            "install",
            "--plist-path",
            str(plist_path),
            "--log-dir",
            str(log_dir),
        ]
    )
    assert rc == 0
    installed = json.loads(capsys.readouterr().out)
    assert installed["ok"] is True
    assert plist_path.is_file()

    rc_rm = cli.main(
        [
            "ops",
            "deploy-macos",
            "--mode",
            "uninstall",
            "--plist-path",
            str(plist_path),
        ]
    )
    assert rc_rm == 0
    removed = json.loads(capsys.readouterr().out)
    assert removed["removed"] is True
    assert not plist_path.exists()

    # --load without --yes must refuse with exit code 2
    with pytest.raises(SystemExit) as exc_info:
        cli.main(
            [
                "ops",
                "deploy-macos",
                "--mode",
                "install",
                "--plist-path",
                str(plist_path),
                "--load",
            ]
        )
    assert exc_info.value.code == 2


def test_deploy_macos_cli_preserves_venv_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_py = tmp_path / "base" / "python3.13"
    base_py.parent.mkdir(parents=True)
    base_py.write_text("#!/bin/sh\n")
    base_py.chmod(0o755)
    venv_py = tmp_path / ".venv" / "bin" / "python3"
    venv_py.parent.mkdir(parents=True)
    venv_py.symlink_to(base_py)
    monkeypatch.setattr(sys, "executable", str(venv_py))

    plist_path = tmp_path / "LaunchAgents" / "org.goalx.workstation.plist"
    log_dir = tmp_path / "logs"
    rc = cli.main(
        [
            "ops",
            "deploy-macos",
            "--mode",
            "install",
            "--plist-path",
            str(plist_path),
            "--log-dir",
            str(log_dir),
        ]
    )
    assert rc == 0
    _ = capsys.readouterr()
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["ProgramArguments"][0] == str(venv_py)
    assert parsed["ProgramArguments"][0] != str(base_py)


def test_deploy_macos_waits_for_bootout_teardown_and_retries_transient_io_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goalx_backend import ops_deploy

    plist_path = tmp_path / "LaunchAgents" / "org.goalx.workstation.plist"
    log_dir = tmp_path / "logs"
    cfg = MacOSDeployConfig(
        repo_root=REPO_ROOT,
        python_executable=tmp_path / "python3",
        plist_path=plist_path,
        log_dir=log_dir,
        port=8000,
    )
    cfg.python_executable.write_text("#!/bin/sh\n")

    calls: list[list[str]] = []
    sleeps: list[float] = []
    print_count = 0
    bootstrap_count = 0

    def fake_launchctl(args: list[str]) -> tuple[int, str]:
        nonlocal print_count, bootstrap_count
        calls.append(args)
        cmd = args[0]
        if cmd == "bootout":
            return 0, ""
        if cmd == "print":
            print_count += 1
            if print_count == 1:
                return 0, "state = running"
            return 113, "Could not find service in domain"
        if cmd == "bootstrap":
            bootstrap_count += 1
            if bootstrap_count == 1:
                return 5, "Bootstrap failed: 5: Input/output error"
            return 0, ""
        raise AssertionError(f"unexpected launchctl call: {args}")

    monkeypatch.setattr(ops_deploy, "_run_launchctl", fake_launchctl)
    monkeypatch.setattr(ops_deploy.time, "sleep", sleeps.append)

    res = deploy_macos(cfg, mode="install", load=True)
    assert res["ok"] is True
    assert res["loaded"] is True
    assert "launchctl" not in res
    assert [c[0] for c in calls] == [
        "bootout",
        "print",
        "print",
        "bootstrap",
        "print",
        "bootstrap",
    ]
    assert sleeps == [0.1, 0.5]

    # When bootout reports service already absent, skip polling print.
    calls.clear()
    sleeps.clear()
    bootstrap_count = 0

    def fake_launchctl_absent(args: list[str]) -> tuple[int, str]:
        calls.append(args)
        if args[0] == "bootout":
            return 113, "Could not find service"
        if args[0] == "bootstrap":
            return 0, ""
        raise AssertionError(f"unexpected launchctl call: {args}")

    monkeypatch.setattr(ops_deploy, "_run_launchctl", fake_launchctl_absent)
    res_absent = deploy_macos(cfg, mode="install", load=True)
    assert res_absent["ok"] is True
    assert res_absent["loaded"] is True
    assert [c[0] for c in calls] == ["bootout", "bootstrap"]
    assert sleeps == []


def test_deploy_macos_bootout_timeout_and_slow_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goalx_backend import ops_deploy

    plist_path = tmp_path / "LaunchAgents" / "org.goalx.workstation.plist"
    cfg = MacOSDeployConfig(
        repo_root=REPO_ROOT,
        python_executable=tmp_path / "python3",
        plist_path=plist_path,
        log_dir=tmp_path / "logs",
        port=8000,
    )
    cfg.python_executable.write_text("#!/bin/sh\n")

    calls: list[list[str]] = []
    clock_now = [0.0]

    def fake_sleep_advancing(seconds: float) -> None:
        clock_now[0] += seconds

    # Graceful shutdown taking ~9s (within server's 12s budget) still loads cleanly.
    def fake_launchctl_slow_shutdown(args: list[str]) -> tuple[int, str]:
        calls.append(args)
        if args[0] == "bootout":
            return 0, ""
        if args[0] == "print":
            if clock_now[0] < 9.0:
                return 0, "state = running"
            return 113, "Could not find service in domain"
        if args[0] == "bootstrap":
            return 0, ""
        raise AssertionError(f"unexpected launchctl call: {args}")

    monkeypatch.setattr(ops_deploy, "_run_launchctl", fake_launchctl_slow_shutdown)
    monkeypatch.setattr(ops_deploy.time, "sleep", fake_sleep_advancing)
    monkeypatch.setattr(ops_deploy.time, "monotonic", lambda: clock_now[0])
    res_slow = deploy_macos(cfg, mode="install", load=True)
    assert res_slow["ok"] is True
    assert res_slow["loaded"] is True
    assert calls[-1][0] == "bootstrap"
    assert 9.0 <= clock_now[0] <= 9.2

    # If service never unloads within bootout timeout, fail clearly without bootstrap.
    calls.clear()
    clock_now[0] = 0.0

    def fake_launchctl_stuck(args: list[str]) -> tuple[int, str]:
        calls.append(args)
        if args[0] == "bootout":
            return 0, ""
        if args[0] == "print":
            return 0, "state = running"
        raise AssertionError(f"unexpected launchctl call: {args}")

    monkeypatch.setattr(ops_deploy, "_run_launchctl", fake_launchctl_stuck)
    res_stuck = deploy_macos(cfg, mode="install", load=True)
    assert res_stuck["ok"] is False
    assert res_stuck["loaded"] is False
    assert "timed out waiting for launchd service" in str(res_stuck["launchctl"])
    assert all(c[0] != "bootstrap" for c in calls)


async def _asgi_get(app: object, raw_path: str) -> tuple[int, bytes]:
    from collections.abc import Awaitable, Callable
    from typing import cast

    asgi = cast(
        Callable[
            [
                dict[str, object],
                Callable[[], Awaitable[dict[str, object]]],
                Callable[[dict[str, object]], Awaitable[None]],
            ],
            Awaitable[None],
        ],
        app,
    )
    scope: dict[str, object] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": raw_path,
        "raw_path": raw_path.encode("latin-1"),
        "query_string": b"",
        "headers": [],
    }
    status_code = 0
    body = bytearray()

    async def _receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(message: dict[str, object]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(str(message["status"]))
        elif message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if isinstance(chunk, (bytes, bytearray)):
                body.extend(chunk)

    await asgi(scope, _receive, _send)
    return status_code, bytes(body)


def test_web_dist_static_spa_serving_and_api_404_firewall(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend import main as main_mod
    from goalx_backend.config import Settings
    from goalx_backend.export_openapi import CONTRACT_PATH

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / ".vite").mkdir(parents=True)
    (dist / "index.html").write_text("<html><title>GoalX-SPA</title></html>")
    (dist / "assets" / "app.js").write_text("console.log('ok');")
    (dist / "favicon.ico").write_bytes(b"icon-bytes")
    (dist / ".vite" / "manifest.json").write_text('{"secret_manifest": true}')
    (dist / "hidden_link").symlink_to(dist / ".vite" / "manifest.json")

    app = main_mod.create_app(
        Settings(
            db_path=tmp_path / "g.db",
            corpus_root=tmp_path / "c",
            web_dist_dir=dist,
        )
    )
    client = TestClient(app)

    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "GoalX-SPA" in root_res.text
    assert root_res.headers.get("cache-control") == "no-cache"
    assert client.head("/").status_code == 200
    assert client.head("/desk").status_code == 200

    for spa_route in ("/desk", "/fixtures/123"):
        r = client.get(spa_route)
        assert r.status_code == 200
        assert "GoalX-SPA" in r.text

    js_res = client.get("/assets/app.js")
    assert js_res.status_code == 200
    assert "console.log('ok');" in js_res.text

    missing_asset = client.get("/assets/missing.js")
    assert missing_asset.status_code == 404
    assert "GoalX-SPA" not in missing_asset.text

    ico_res = client.get("/favicon.ico")
    assert ico_res.status_code == 200
    assert ico_res.content == b"icon-bytes"

    for blocked in (
        "/.vite/manifest.json",
        "/%2e%2e/secret.txt",
        "/foo/%00/bar",
        "/%2fapi/v1/does-not-exist",
        "/%2fassets/missing.js",
        "/%2f.vite/manifest.json",
    ):
        r = client.get(blocked)
        assert r.status_code == 404, f"expected 404 for {blocked}, got {r.status_code}"
        assert "GoalX-SPA" not in r.text
        assert "secret_manifest" not in r.text

    # Test unnormalized paths directly against ASGI (httpx rewrites `//` and `/../`).
    for raw_blocked in (
        "//api/v1/does-not-exist",
        "//assets/missing.js",
        "/../secret.txt",
        "/foo/\x00/bar",
    ):
        code, raw_body = asyncio.run(_asgi_get(app, raw_blocked))
        assert code == 404, f"expected 404 for {raw_blocked!r}, got {code}"
        assert b"GoalX-SPA" not in raw_body
        assert b"secret_manifest" not in raw_body

    hidden_link_res = client.get("/hidden_link")
    assert "secret_manifest" not in hidden_link_res.text

    missing_api = client.get("/api/v1/does-not-exist")
    assert missing_api.status_code == 404
    assert missing_api.json() == {"detail": "Not Found"}

    status_res = client.get("/api/v1/status")
    assert status_res.status_code == 200

    # Zero OpenAPI contract drift from SPA catch-all route.
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert client.get("/openapi.json").json() == contract


def test_deploy_macos_web_dist_plist_and_precheck(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_dist = tmp_path / "empty-dist"
    empty_dist.mkdir()
    py = tmp_path / "python3"
    py.write_text("#!/bin/sh\n")
    cfg_bad = MacOSDeployConfig(
        repo_root=REPO_ROOT,
        python_executable=py,
        plist_path=tmp_path / "LaunchAgents" / "org.goalx.workstation.plist",
        log_dir=tmp_path / "logs",
        web_dist_dir=empty_dist,
    )
    pre_bad = deploy_macos(cfg_bad, mode="precheck")
    assert pre_bad["ok"] is False
    checks_bad = pre_bad["checks"]
    assert isinstance(checks_bad, dict)
    assert checks_bad["web_dist_ready"] is False

    ready_dist = tmp_path / "ready-dist"
    ready_dist.mkdir()
    (ready_dist / "index.html").write_text("<html></html>")
    plist_path = tmp_path / "LaunchAgents" / "org.goalx.workstation.plist"
    rc = cli.main(
        [
            "ops",
            "deploy-macos",
            "--mode",
            "install",
            "--plist-path",
            str(plist_path),
            "--log-dir",
            str(tmp_path / "logs"),
            "--web-dist",
            str(ready_dist),
        ]
    )
    assert rc == 0
    _ = capsys.readouterr()
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["EnvironmentVariables"]["GOALX_WEB_DIST_DIR"] == str(ready_dist)


def test_plist_env_activates_settings_and_lifespan_starts_resume_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    from fastapi.testclient import TestClient

    from goalx_backend import datasets
    from goalx_backend import main as main_mod
    from goalx_backend.config import Settings

    cfg = MacOSDeployConfig(
        repo_root=REPO_ROOT,
        python_executable=tmp_path / "python3",
        plist_path=tmp_path / "org.goalx.workstation.plist",
        log_dir=tmp_path / "logs",
    )
    env = plistlib.loads(render_launchagent_plist(cfg))["EnvironmentVariables"]
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    loaded = Settings(
        db_path=tmp_path / "g.db",
        corpus_root=tmp_path / "corpus",
    )
    assert loaded.enable_embedded_scheduler is True

    # srct-night shares parent PriorityTokenBucket (not spawned in child)
    jobs = datasets.build_scheduled_jobs()
    assert jobs["srct-night"].heavy is False
    assert jobs["srct-remat"].heavy is True
    assert jobs["fotmob-sync"].heavy is True
    assert jobs["polymarket-shadow"].heavy is False
    assert jobs["weather-sync"].heavy is False

    all_jobs = schedules.build_jobs()
    assert all_jobs["daily-wrap"].heavy is True
    assert all_jobs["draw-results-sync"].heavy is True
    assert all_jobs["draw-results-sweep"].heavy is True

    # select_jobs(None) must ONLY return RESUME_DEPLOYMENTS (no DEAD jobs!)
    default_keys = {j.key for j in schedules.select_jobs(None)}
    assert default_keys == set(schedules.RESUME_DEPLOYMENTS)
    assert default_keys.isdisjoint(schedules.DEAD_DEPLOYMENTS)
    assert len(schedules.select_jobs("all")) == len(schedules.build_jobs())

    # Double TestClient lifespan proves release_serve_lock() cleans up on exit
    real_scheduler_cls = schedules.EmbeddedScheduler
    app = main_mod.create_app(loaded)
    monkeypatch.setattr(schedules, "EmbeddedScheduler", _NoopScheduler)
    monkeypatch.setattr(main_mod, "EmbeddedScheduler", _NoopScheduler)
    monkeypatch.setattr(
        main_mod, "serve_lock_path", lambda: tmp_path / "serve.lock", raising=False
    )
    monkeypatch.setattr(schedules, "serve_lock_path", lambda: tmp_path / "serve.lock")
    with TestClient(app):
        assert app.state.scheduler is not None
    with TestClient(app):
        assert app.state.scheduler is not None

    # execute_job must NOT leak job.key in _active_jobs when record_job_start locks
    store = CorpusStore(tmp_path / "lock_corpus")
    try:

        def _locked(*_args: object, **_kwargs: object) -> None:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(store, "record_job_start", _locked)
        job = ScheduledJob(
            key="locked-job",
            name="protocol-v1",
            job_name="locked-job",
            cron="0 10 * * *",
            timezone="Asia/Shanghai",
            func=lambda: {"ok": True},
            entrypoint=f"{__name__}:_sample_pid_job",
        )
        sched = real_scheduler_cls([job], store, auto_catchup=False)
        assert asyncio.run(sched.execute_job(job)) is True
        assert "locked-job" not in sched._active_jobs
    finally:
        store.close()


class _NoopScheduler:
    """Minimal stand-in verifying lifespan start/stop & lock cleanup."""

    def __init__(self, jobs: object, store: object) -> None:
        self.jobs = jobs
        self.store = store
        self.started = False
        self.stopped = False
        self.post_job_hook: object = None

    def set_post_job_hook(self, hook: object) -> None:
        self.post_job_hook = hook

    def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


def test_ensure_open_file_limit_and_post_job_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import resource

    from goalx_backend import subprocess_pool

    applied: list[tuple[int, int]] = []
    monkeypatch.setattr(resource, "getrlimit", lambda _res: (256, 61440))
    monkeypatch.setattr(
        resource, "setrlimit", lambda _res, limits: applied.append(limits)
    )
    assert server.ensure_open_file_limit(32768) == (32768, 61440)
    assert subprocess_pool.ensure_open_file_limit(32768) == (32768, 61440)
    assert applied == [(32768, 61440), (32768, 61440)]

    # Hard cap smaller than target clamps cleanly.
    applied.clear()
    monkeypatch.setattr(resource, "getrlimit", lambda _res: (256, 4096))
    assert server.ensure_open_file_limit(32768) == (4096, 4096)
    assert applied == [(4096, 4096)]

    # Post-job hook fires on success and swallows hook exceptions.
    store = CorpusStore(tmp_path / "hook_corpus")
    seen: list[str] = []
    try:
        job = ScheduledJob(
            key="hook-job",
            name="protocol-v1",
            job_name="hook-job",
            cron="0 10 * * *",
            timezone="Asia/Shanghai",
            func=lambda: {"ok": True},
            entrypoint=f"{__name__}:_sample_pid_job",
        )
        sched = schedules.EmbeddedScheduler([job], store, auto_catchup=False)

        def _hook(key: str) -> None:
            seen.append(key)
            raise RuntimeError("boom")

        sched.set_post_job_hook(_hook)
        assert asyncio.run(sched.execute_job(job)) is True
        assert seen == ["hook-job"]
    finally:
        store.close()


def test_background_prewarmer_coalesces_skips_watchdog_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goalx_backend import main as main_mod
    from goalx_backend.config import Settings

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "p.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def _fake_prewarm(_cfg: Settings) -> None:
        nonlocal calls
        calls += 1
        entered.set()
        release.wait(timeout=5.0)

    monkeypatch.setattr(main_mod, "_startup_prewarm", _fake_prewarm)
    pw = main_mod._BackgroundPrewarmer(settings)
    pw.trigger("stack-watchdog")
    assert calls == 0

    pw.trigger("srct-shift")
    assert entered.wait(timeout=5.0)
    pw.trigger("polymarket-shadow")
    pw.trigger("fotmob-sync")
    release.set()
    pw.stop(timeout=5.0)
    # stop() suppresses queued pending run after active call finishes.
    assert calls == 1

    # Thread.start() failure rolls back _active so subsequent trigger works.
    pw2 = main_mod._BackgroundPrewarmer(settings)
    orig_start = threading.Thread.start
    fail_once = [True]

    def _flaky_start(self: threading.Thread) -> None:
        if fail_once[0]:
            fail_once[0] = False
            raise RuntimeError("can't start new thread")
        orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", _flaky_start)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        pw2.trigger("srct-shift")
    assert pw2._active is False
    monkeypatch.setattr(threading.Thread, "start", orig_start)
    pw2.trigger("srct-shift")
    pw2.stop(timeout=5.0)
    assert calls == 2
