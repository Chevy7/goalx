"""Single-process GoalX watchdog tests (D-5: Granian --workers 1 + APScheduler)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from goalx_backend import flows
from goalx_backend import watchdog as wd

MARKER = "/Users/chevy/Desktop/code/goalx/.venv"
GOALX_API_CMD = (
    f"{MARKER}/bin/python3 -m goalx_backend.server"
    " goalx_backend.main:app --interface asgi --host 127.0.0.1 --port 8000 --workers 1"
)
DITTO_SERVER_CMD = (
    "/Users/chevy/Desktop/code/ditto/.venv/bin/python3"
    " /Users/chevy/Desktop/code/ditto/.venv/bin/prefect server start"
)
FOREIGN_API_CMD = (
    "/Users/chevy/Desktop/code/goalx-other/.venv/bin/python3"
    " -m goalx_backend.server goalx_backend.main:app"
)
WRAPPER_CMDS = (
    "uv run --no-sync python -m goalx_backend.server goalx_backend.main:app",
    "nohup task server",
)
NOISE_CMDS = ("/bin/zsh -c ps aux", "python3 -m http.server")
LAUNCH_WRAPPER_CMD = "task server"
NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)


class _FakeProc:
    def __init__(self, pid: int = 5150, rc: int | None = None) -> None:
        self.pid = pid
        self._rc = rc

    def poll(self) -> int | None:
        return self._rc


def _health(cmdlines: list[str]) -> wd.StackHealth:
    return wd.classify_stack(cmdlines, venv_marker=MARKER)


def _boom_spawn() -> wd.PullupResult:
    raise AssertionError("should not spawn")


def test_classify_healthy_dead_and_foreign() -> None:
    healthy = _health([GOALX_API_CMD, DITTO_SERVER_CMD, *WRAPPER_CMDS, *NOISE_CMDS])
    assert healthy.status == wd.HEALTHY
    assert healthy.alive == (wd.API,)
    assert healthy.missing == ()
    assert healthy.foreign == ()

    ditto_only = _health([DITTO_SERVER_CMD, *NOISE_CMDS])
    assert ditto_only.status == wd.DEAD
    assert ditto_only.missing == (wd.API,)
    assert ditto_only.foreign == ()

    foreign = _health([FOREIGN_API_CMD, DITTO_SERVER_CMD, *WRAPPER_CMDS])
    assert foreign.status == wd.DEAD
    assert len(foreign.foreign) == 1
    assert "goalx_backend.server" in foreign.foreign[0]

    assert _health(list(WRAPPER_CMDS)).status == wd.DEAD
    with pytest.raises(ValueError, match="venv_marker"):
        wd.classify_stack([GOALX_API_CMD], venv_marker="")


def test_classify_launch_wrapper_and_prefix_hardening() -> None:
    inflight = _health([LAUNCH_WRAPPER_CMD])
    assert inflight.launching is True
    noisy = f"/bin/zsh -c ps aux | grep {LAUNCH_WRAPPER_CMD}"
    assert _health([noisy]).launching is False

    prober = f'{MARKER}/bin/python3 -I -c import x; sig="{GOALX_API_CMD}"'
    sibling_venv = (
        "/Users/chevy/Desktop/code/goalx/.venv-x/bin/python3 -m goalx_backend.server"
    )
    health = _health([prober, sibling_venv])
    assert health.status == wd.DEAD
    assert health.missing == (wd.API,)


def test_list_process_cmdlines_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def ok_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(
            args[0], 0, stdout="123 /usr/bin/python\n456 cmd\n", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", ok_run)
    assert wd.list_process_cmdlines() == ["/usr/bin/python", "cmd"]

    def bad_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(args[0], 1, stdout="", stderr="err")

    monkeypatch.setattr(subprocess, "run", bad_run)
    with pytest.raises(wd.ProbeError):
        wd.list_process_cmdlines()


def test_cycle_healthy_noop_and_dead_pullup(tmp_path: Path) -> None:
    log_path = tmp_path / "watchdog.log"
    lock_path = tmp_path / "watchdog.lock"
    out_ok = wd.run_watchdog_cycle(
        probe=lambda: _health([GOALX_API_CMD]),
        readyz_probe=lambda: (200, {"status": "ready", "schema_version": "80"}),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_ok["state"] == wd.HEALTHY
    assert out_ok["verdict"] == wd.HEALTHY
    assert out_ok["action"] == "noop"

    spawned: list[str] = []

    def spawn() -> wd.PullupResult:
        spawned.append("called")
        return wd.PullupResult("up", 4242, wd.HEALTHY)

    out_dead = wd.run_watchdog_cycle(
        probe=lambda: _health([]),
        spawn=spawn,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert spawned == ["called"]
    assert out_dead == {
        "state": wd.DEAD,
        "verdict": wd.DEAD,
        "action": "pullup",
        "outcome": "up",
        "pid": 4242,
        "state_after": wd.HEALTHY,
    }
    assert "event=pullup reason=dead outcome=up pid=4242(pgid)" in log_path.read_text()


def test_cycle_hold_marker_foreign_and_inflight_abort(tmp_path: Path) -> None:
    log_path = tmp_path / "watchdog.log"
    lock_path = tmp_path / "watchdog.lock"
    hold_path = tmp_path / "watchdog.hold"
    hold_path.touch()
    out_hold = wd.run_watchdog_cycle(
        probe=lambda: _health([]),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        hold_path=hold_path,
        external=True,
        now=NOW,
    )
    assert out_hold["action"] == "hold"
    assert out_hold["reason"] == wd.MAINTENANCE_HOLD
    hold_path.unlink()

    out_foreign = wd.run_watchdog_cycle(
        probe=lambda: _health([FOREIGN_API_CMD]),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_foreign["action"] == "hold"
    assert "foreign" in out_foreign

    states: Iterator[wd.StackHealth] = iter(
        [_health([]), _health([LAUNCH_WRAPPER_CMD])]
    )
    out_inflight = wd.run_watchdog_cycle(
        probe=lambda: next(states),
        spawn=_boom_spawn,
        log_path=log_path,
        lock_path=lock_path,
        now=NOW,
    )
    assert out_inflight["action"] == "abort"


def test_pull_up_stack_uses_task_server_and_goalx_log(tmp_path: Path) -> None:
    captured: dict[str, Any] = {}
    captured_args: list[Any] = []

    def fake_popen(args: Any, **kwargs: Any) -> _FakeProc:
        captured_args.append(args)
        captured.update(kwargs)
        return _FakeProc()

    states: Iterator[wd.StackHealth] = iter([_health([]), _health([GOALX_API_CMD])])
    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=lambda: next(states),
        popen=fake_popen,
        sleep=lambda _seconds: None,
    )
    assert result == wd.PullupResult("up", 5150, wd.HEALTHY)
    assert captured_args == [["task", "server"]]
    assert captured["cwd"] == tmp_path
    assert captured["start_new_session"] is True
    assert Path(captured["stdout"].name).name == "goalx-server.log"


def test_pull_up_stack_timeout_exit_and_spawn_error(tmp_path: Path) -> None:
    timeout_res = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=lambda: _health([]),
        popen=lambda *args, **kwargs: _FakeProc(),
        sleep=lambda _seconds: None,
        confirm_seconds=0.4,
        poll_seconds=0.2,
    )
    assert timeout_res.outcome == "timeout"

    exit_res = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=lambda: _health([]),
        popen=lambda *args, **kwargs: _FakeProc(rc=2),
        sleep=lambda _seconds: None,
    )
    assert exit_res.outcome == "exit:2"

    def boom_popen(*args: Any, **kwargs: Any) -> _FakeProc:
        raise OSError(2, "missing")

    err_res = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=lambda: _health([]),
        popen=boom_popen,
        sleep=lambda _seconds: None,
    )
    assert err_res.outcome.startswith("spawn-error:FileNotFoundError")


def test_stack_watchdog_flow_and_cli_probe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: {"state": wd.HEALTHY, "action": "noop"},
    )
    assert flows.stack_watchdog_flow() == {"state": wd.HEALTHY, "action": "noop"}

    monkeypatch.setattr(wd, "probe_stack", lambda: _health([GOALX_API_CMD]))
    rc = wd.main(probe_only=True)
    assert rc == 0
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert payload["status"] == wd.HEALTHY


def test_probe_error_fails_closed_and_count_recent_pullups(tmp_path: Path) -> None:
    def boom_probe() -> wd.StackHealth:
        raise wd.ProbeError("pgrep failed")

    out = wd.run_watchdog_cycle(
        probe=boom_probe,
        spawn=_boom_spawn,
        log_path=tmp_path / "watchdog.log",
        now=NOW,
    )
    assert out["state"] == "probe-error"
    assert out["action"] == "none"

    log_path = tmp_path / "watchdog.log"
    log_path.write_text(
        "2026-12-25T09:00:00+00:00 event=pullup reason=dead outcome=up pid=1\n"
        "2026-12-20T09:00:00+00:00 event=pullup reason=dead outcome=up pid=2\n",
        encoding="utf-8",
    )
    assert wd.count_recent_pullups(log_path, now=NOW) == 1
