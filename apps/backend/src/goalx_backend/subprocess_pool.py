"""Bounded `spawn`-context subprocess pool isolating heavy jobs from FastAPI."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import multiprocessing
import os
import resource
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Final, cast

from loguru import logger

__all__ = [
    "DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD",
    "DEFAULT_SUBPROCESS_MAX_WORKERS",
    "MAX_SUBPROCESS_WORKERS",
    "BoundedSubprocessExecutor",
    "run_entrypoint",
]

DEFAULT_SUBPROCESS_MAX_WORKERS: Final[int] = 2
MAX_SUBPROCESS_WORKERS: Final[int] = 4
DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD: Final[int] = 10
DEFAULT_NOFILE_SOFT_LIMIT: Final[int] = 32768


def ensure_open_file_limit(target: int = DEFAULT_NOFILE_SOFT_LIMIT) -> tuple[int, int]:
    """Raise child process RLIMIT_NOFILE soft limit up to `min(target, hard)`."""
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


def _configured_max_workers() -> int:
    raw = os.getenv("GOALX_SUBPROCESS_MAX_WORKERS", "").strip()
    if not raw:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    return max(1, min(parsed, MAX_SUBPROCESS_WORKERS))


def _configured_max_tasks_per_child() -> int:
    raw = os.getenv("GOALX_SUBPROCESS_MAX_TASKS_PER_CHILD", "").strip()
    if not raw:
        return DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    return max(1, parsed)


def run_entrypoint(entrypoint: str) -> dict[str, object]:
    """Import `module:attr` in a child process and call it with zero arguments."""
    ensure_open_file_limit()
    module_name, sep, attr_name = entrypoint.partition(":")
    if not sep or not module_name or not attr_name:
        raise ValueError(f"invalid entrypoint {entrypoint!r}: expected 'module:attr'")
    module = importlib.import_module(module_name)
    target = getattr(module, attr_name)
    if not callable(target):
        raise TypeError(f"entrypoint {entrypoint!r} is not callable")
    fn = cast("Callable[[], object]", target)
    result = fn()
    if isinstance(result, dict):
        return cast("dict[str, object]", result)
    return {"result": result}


def _snapshot_pool_processes(pool: object) -> list[Any]:
    raw = getattr(pool, "_processes", None)
    if not raw:
        return []
    for _ in range(3):
        try:
            return list(raw.values())
        except RuntimeError:
            continue
    return []


def _terminate_pool_processes(pool: object) -> None:
    processes = _snapshot_pool_processes(pool)
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            if proc.is_alive():
                proc.terminate()
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            proc.join(timeout=0.5)
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=0.5)


class BoundedSubprocessExecutor:
    """Lazy, bounded `spawn` process pool for heavy materialization/training jobs."""

    def __init__(
        self,
        *,
        max_workers: int | None = None,
        max_tasks_per_child: int | None = None,
    ) -> None:
        resolved = _configured_max_workers() if max_workers is None else max_workers
        if not 1 <= resolved <= MAX_SUBPROCESS_WORKERS:
            msg = f"max_workers must be between 1 and {MAX_SUBPROCESS_WORKERS}"
            raise ValueError(msg)
        resolved_tasks = (
            _configured_max_tasks_per_child()
            if max_tasks_per_child is None
            else max_tasks_per_child
        )
        if resolved_tasks < 1:
            msg = f"max_tasks_per_child must be >= 1, got {resolved_tasks}"
            raise ValueError(msg)
        self._max_workers = resolved
        self._max_tasks_per_child = resolved_tasks
        self._lock = threading.Lock()
        self._pool: ProcessPoolExecutor | None = None

    @property
    def max_workers(self) -> int:
        """Maximum concurrent `spawn` worker processes."""
        return self._max_workers

    @property
    def max_tasks_per_child(self) -> int:
        """Worker recycle threshold to release Polars/Arrow/DuckDB memory arenas."""
        return self._max_tasks_per_child

    @property
    def active(self) -> bool:
        """Whether the underlying process pool is alive and not broken."""
        with self._lock:
            return self._pool is not None and not getattr(self._pool, "_broken", False)

    def _discard_pool(self, pool: ProcessPoolExecutor) -> None:
        with self._lock:
            if self._pool is not pool:
                return
            self._pool = None
        with contextlib.suppress(Exception):
            pool.shutdown(wait=False, cancel_futures=True)
        logger.warning(
            "recycled broken subprocess pool (max_workers={})", self._max_workers
        )

    def _ensure_pool(self) -> ProcessPoolExecutor:
        broken_pool: ProcessPoolExecutor | None = None
        with self._lock:
            if self._pool is not None and getattr(self._pool, "_broken", False):
                broken_pool = self._pool
                self._pool = None
            if self._pool is None:
                ctx = multiprocessing.get_context("spawn")
                self._pool = ProcessPoolExecutor(
                    max_workers=self._max_workers,
                    mp_context=ctx,
                    max_tasks_per_child=self._max_tasks_per_child,
                )
            pool = self._pool
        if broken_pool is not None:
            with contextlib.suppress(Exception):
                broken_pool.shutdown(wait=False, cancel_futures=True)
        return pool

    def submit_entrypoint(self, entrypoint: str) -> Future[dict[str, object]]:
        """Submit an importable `module:attr` callable to the bounded `spawn` pool."""
        pool = self._ensure_pool()
        try:
            return pool.submit(run_entrypoint, entrypoint)
        except BrokenProcessPool:
            self._discard_pool(pool)
            retry_pool = self._ensure_pool()
            return retry_pool.submit(run_entrypoint, entrypoint)

    async def run_entrypoint_async(self, entrypoint: str) -> dict[str, object]:
        """Await execution of `module:attr` inside a `spawn` worker process."""
        future = self.submit_entrypoint(entrypoint)
        return await asyncio.wrap_future(future)

    def shutdown(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        """Stop the pool and terminate/kill straggling child workers after timeout."""
        with self._lock:
            pool = self._pool
            self._pool = None
        if pool is None:
            return
        pool.shutdown(wait=False, cancel_futures=True)
        if not wait:
            _terminate_pool_processes(pool)
            return
        deadline = time.monotonic() + timeout
        deadline_procs = _snapshot_pool_processes(pool)
        for proc in deadline_procs:
            remaining = max(0.0, deadline - time.monotonic())
            with contextlib.suppress(ValueError, OSError):
                proc.join(timeout=remaining)
        _terminate_pool_processes(pool)
