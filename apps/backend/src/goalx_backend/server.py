"""
Fork-safe single-process GoalX API server entrypoint (D-5).

Delegates to the Granian CLI and enforces `--workers 1` so the embedded
APScheduler 3.11 instance and SQLite write posture never duplicate across workers.
"""

from __future__ import annotations

import resource
import sys

from granian.cli import entrypoint as granian_entrypoint

_SHORT_WORKERS_PREFIX_LEN = 2
DEFAULT_NOFILE_SOFT_LIMIT = 32768


def ensure_open_file_limit(target: int = DEFAULT_NOFILE_SOFT_LIMIT) -> tuple[int, int]:
    """Raise process RLIMIT_NOFILE soft limit up to `min(target, hard)` best-effort."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft >= target:
        return soft, hard
    desired = target if hard == resource.RLIM_INFINITY else min(target, hard)
    if desired <= soft:
        return soft, hard
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
    except (ValueError, OSError):
        return soft, hard
    return desired, hard


def enforce_single_worker(argv: list[str]) -> list[str]:
    """Validate/inject `--workers 1` for Granian CLI args (D-5 invariant)."""
    result = list(argv)
    found_workers = False
    idx = 0
    while idx < len(result):
        token = result[idx]
        value: str | None = None
        if token in {"--workers", "-w"}:
            found_workers = True
            if idx + 1 >= len(result):
                raise SystemExit("D-5 violation: --workers requires value 1")
            value = result[idx + 1]
            idx += 2
        elif token.startswith("--workers="):
            found_workers = True
            value = token.split("=", 1)[1]
            idx += 1
        elif token.startswith("-w") and len(token) > _SHORT_WORKERS_PREFIX_LEN:
            found_workers = True
            value = token[2:].lstrip("=")
            idx += 1
        else:
            idx += 1
            continue
        if value != "1":
            raise SystemExit(
                f"D-5 violation: GoalX requires single-process --workers 1 "
                f"(got {value!r}) for embedded APScheduler and SQLite safety"
            )
    if not found_workers:
        result.extend(["--workers", "1"])
    return result


def main(argv: list[str] | None = None) -> None:
    """Hand control to Granian's CLI entrypoint with `--workers 1` enforced."""
    ensure_open_file_limit()
    raw = list(sys.argv[1:] if argv is None else argv)
    checked = enforce_single_worker(raw)
    if argv is None:
        sys.argv = [sys.argv[0], *checked]
        granian_entrypoint()
    else:
        old_argv = sys.argv
        sys.argv = [old_argv[0], *checked]
        try:
            granian_entrypoint()
        finally:
            sys.argv = old_argv


if __name__ == "__main__":  # pragma: no cover - exercised by process smoke tests
    main()
