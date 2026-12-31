"""macOS LaunchAgent deployment helper for single-process GoalX (D-5)."""

from __future__ import annotations

import os
import plistlib
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

DEFAULT_LAUNCHAGENT_LABEL = "org.goalx.workstation"
DEFAULT_SOFT_NOFILE = 32768
DEFAULT_HARD_NOFILE = 61440
# Server _run_lifespan allows 12s shutdown; launchd default ExitTimeOut is 20s.
DEFAULT_BOOTOUT_TIMEOUT_SECONDS = 22.0
DEFAULT_LAUNCHAGENT_PLIST = Path(
    f"~/Library/LaunchAgents/{DEFAULT_LAUNCHAGENT_LABEL}.plist"
).expanduser()


@dataclass(frozen=True)
class MacOSDeployConfig:
    """Target paths and binding for the single-process macOS LaunchAgent."""

    repo_root: Path
    python_executable: Path
    plist_path: Path = DEFAULT_LAUNCHAGENT_PLIST
    log_dir: Path | None = None
    host: str = "127.0.0.1"
    port: int = 8000
    label: str = DEFAULT_LAUNCHAGENT_LABEL
    db_path: Path | None = None
    research_db_path: Path | None = None
    storage_mode: str | None = None
    corpus_root: Path | None = None
    scheduler_only: str | None = None
    web_dist_dir: Path | None = None

    @property
    def resolved_log_dir(self) -> Path:
        """Default log directory under `<repo_root>/.scratch`."""
        return self.log_dir if self.log_dir is not None else self.repo_root / ".scratch"


def render_launchagent_plist(cfg: MacOSDeployConfig) -> bytes:
    """Render standard macOS LaunchAgent XML plist (zero Prefect env vars)."""
    log_dir = cfg.resolved_log_dir
    env: dict[str, str] = {
        "GOALX_ENABLE_EMBEDDED_SCHEDULER": "1",
        "TZ": "Asia/Shanghai",
    }
    if cfg.db_path is not None:
        env["GOALX_DB_PATH"] = str(cfg.db_path)
    if cfg.research_db_path is not None:
        env["GOALX_RESEARCH_DB_PATH"] = str(cfg.research_db_path)
    if cfg.storage_mode:
        env["GOALX_STORAGE_MODE"] = cfg.storage_mode
    if cfg.corpus_root is not None:
        env["GOALX_CORPUS_ROOT"] = str(cfg.corpus_root)
    if cfg.scheduler_only:
        env["GOALX_SCHEDULER_ONLY"] = cfg.scheduler_only
    if cfg.web_dist_dir is not None:
        env["GOALX_WEB_DIST_DIR"] = str(cfg.web_dist_dir)
    payload: dict[str, object] = {
        "Label": cfg.label,
        "ProgramArguments": [
            str(cfg.python_executable),
            "-m",
            "goalx_backend.server",
            "goalx_backend.main:app",
            "--interface",
            "asgi",
            "--host",
            cfg.host,
            "--port",
            str(cfg.port),
            "--workers",
            "1",
        ],
        "WorkingDirectory": str(cfg.repo_root),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": True,
        "SoftResourceLimits": {"NumberOfFiles": DEFAULT_SOFT_NOFILE},
        "HardResourceLimits": {"NumberOfFiles": DEFAULT_HARD_NOFILE},
        "StandardOutPath": str(log_dir / "goalx-server.log"),
        "StandardErrorPath": str(log_dir / "goalx-server.err.log"),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def run_precheck(cfg: MacOSDeployConfig) -> dict[str, object]:
    """Read-only preflight checks prior to LaunchAgent install."""
    resolved_db = (
        None
        if cfg.db_path is None
        else (cfg.db_path if cfg.db_path.is_absolute() else cfg.repo_root / cfg.db_path)
    )
    db_readable = resolved_db is None or (
        resolved_db.is_file() and os.access(resolved_db, os.R_OK)
    )
    resolved_research_db = (
        None
        if cfg.research_db_path is None
        else (
            cfg.research_db_path
            if cfg.research_db_path.is_absolute()
            else cfg.repo_root / cfg.research_db_path
        )
    )
    research_db_readable = resolved_research_db is None or (
        resolved_research_db.is_file() and os.access(resolved_research_db, os.R_OK)
    )
    resolved_web_dist = (
        None
        if cfg.web_dist_dir is None
        else (
            cfg.web_dist_dir
            if cfg.web_dist_dir.is_absolute()
            else cfg.repo_root / cfg.web_dist_dir
        )
    )
    web_dist_ready = (
        resolved_web_dist is None or (resolved_web_dist / "index.html").is_file()
    )
    checks: dict[str, bool] = {
        "repo_pyproject_exists": (cfg.repo_root / "pyproject.toml").is_file(),
        "python_executable_exists": cfg.python_executable.exists(),
        "plist_parent_ready": cfg.plist_path.parent.exists()
        or cfg.plist_path.parent.parent.exists(),
        "db_readable": db_readable,
        "research_db_readable": research_db_readable,
        "web_dist_ready": web_dist_ready,
        "legacy_prefect_4201_stopped": not _port_open("127.0.0.1", 4201),
    }
    ok = all(checks.values())
    return {
        "ok": ok,
        "mode": "precheck",
        "label": cfg.label,
        "plist_path": str(cfg.plist_path),
        "checks": checks,
    }


def _launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def _run_launchctl(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603
        ["/bin/launchctl", *args],
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    return proc.returncode, (proc.stderr or proc.stdout).strip()


def _is_service_absent(rc: int, msg: str) -> bool:
    return rc in {3, 113} or (rc != 0 and "could not find service" in msg.lower())


def _wait_for_service_unloaded(
    service_target: str,
    *,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
    sleeper: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    timeout: float = DEFAULT_BOOTOUT_TIMEOUT_SECONDS,
    poll_interval: float = 0.1,
) -> bool:
    """Poll ``launchctl print`` until a booted-out service disappears from launchd."""
    run_fn = _run_launchctl if runner is None else runner
    sleep_fn = time.sleep if sleeper is None else sleeper
    now_fn = time.monotonic if clock is None else clock
    max_polls = max(1, int(timeout / poll_interval)) if poll_interval > 0 else 1
    deadline = now_fn() + timeout
    for attempt in range(max_polls):
        rc, msg = run_fn(["print", service_target])
        if _is_service_absent(rc, msg):
            return True
        if attempt + 1 >= max_polls or now_fn() >= deadline:
            return False
        sleep_fn(poll_interval)
    return False


def _reload_launchagent(domain: str, label: str, plist_path: Path) -> tuple[int, str]:
    """Boot out any existing service, wait for teardown, then bootstrap plist."""
    service_target = f"{domain}/{label}"
    bootout_rc, bootout_msg = _run_launchctl(["bootout", service_target])
    if not _is_service_absent(bootout_rc, bootout_msg) and (
        not _wait_for_service_unloaded(service_target)
    ):
        return (
            1,
            f"timed out waiting for launchd service {service_target} to unload",
        )
    rc, msg = _run_launchctl(["bootstrap", domain, str(plist_path)])
    if rc == 5 or "input/output error" in msg.lower():  # noqa: PLR2004
        time.sleep(0.5)
        if not _wait_for_service_unloaded(service_target, timeout=5.0):
            return (
                1,
                f"timed out waiting for launchd service {service_target} to unload",
            )
        rc, msg = _run_launchctl(["bootstrap", domain, str(plist_path)])
    return rc, msg


def deploy_macos(
    cfg: MacOSDeployConfig,
    *,
    mode: Literal["precheck", "install", "uninstall"] = "precheck",
    load: bool = False,
) -> dict[str, object]:
    """Run precheck, atomic plist install, or uninstall for macOS LaunchAgent."""
    if mode == "precheck":
        return run_precheck(cfg)
    if mode == "install":
        xml = render_launchagent_plist(cfg)
        cfg.plist_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.resolved_log_dir.mkdir(parents=True, exist_ok=True)
        tmp = cfg.plist_path.with_suffix(f".plist.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(xml)
            tmp.replace(cfg.plist_path)
        except BaseException:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        result: dict[str, object] = {
            "ok": True,
            "mode": "install",
            "label": cfg.label,
            "plist_path": str(cfg.plist_path),
            "log_dir": str(cfg.resolved_log_dir),
            "loaded": False,
        }
        if load:
            rc, msg = _reload_launchagent(
                _launchctl_domain(), cfg.label, cfg.plist_path
            )
            result["ok"] = rc == 0
            result["loaded"] = rc == 0
            if msg:
                result["launchctl"] = msg
        return result
    # uninstall
    removed = False
    unloaded = False
    launchctl_msg = ""
    ok = True
    if load:
        domain = _launchctl_domain()
        rc, launchctl_msg = _run_launchctl(["bootout", f"{domain}/{cfg.label}"])
        absent = _is_service_absent(rc, launchctl_msg)
        unloaded = rc == 0
        ok = rc == 0 or absent
    if cfg.plist_path.exists():
        cfg.plist_path.unlink()
        removed = True
    out: dict[str, object] = {
        "ok": ok,
        "mode": "uninstall",
        "label": cfg.label,
        "plist_path": str(cfg.plist_path),
        "removed": removed,
        "unloaded": unloaded,
    }
    if launchctl_msg:
        out["launchctl"] = launchctl_msg
    return out
