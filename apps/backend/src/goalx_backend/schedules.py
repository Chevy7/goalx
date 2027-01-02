"""
Embedded APScheduler 3.11 scheduler (D-5; replaces Prefect 3.x dual-process stack).

Runs purely in-memory inside the single-process `Granian --workers 1` FastAPI
lifespan (zero extra scheduler database, zero port 4201, zero `PREFECT_HOME`).
Supports:
- Cron schedules in `Asia/Shanghai` with `coalesce=True`, `max_instances=1`
- Startup & macOS sleep-wakeup catch-up against `dataset_watermarks`
- Bounded `spawn` subprocess isolation for heavy materialization/training jobs
- Standalone CLI execution (`python -m goalx_backend.schedules`) with `flock`
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import heapq
import json
import os
import signal
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger

from goalx_backend import datasets
from goalx_backend.config import get_settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.datasets import ScheduledJob
from goalx_backend.db import connect as db_connect
from goalx_backend.flows import (
    auto_paper_flow,
    baseline_freeze_flow,
    daily_capture_flow,
    daily_wrap_flow,
    draw_results_sync_flow,
    morning_materialize_flow,
    stack_watchdog_flow,
    weekly_refresh_flow,
)
from goalx_backend.rate_limit import mark_serve_lock_held
from goalx_backend.run_fingerprint import process_face
from goalx_backend.subprocess_pool import BoundedSubprocessExecutor

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_WAKEUP_INTERVAL_SECONDS = 60.0
DEFAULT_CLOCK_DRIFT_SECONDS = 60.0
DEFAULT_MISFIRE_GRACE_SECONDS = 300


def build_jobs() -> dict[str, ScheduledJob]:
    """Assemble all 48 scheduled jobs (13 composed + 35 dataset registry)."""
    jobs: dict[str, ScheduledJob] = {
        "morning-materialize": ScheduledJob(
            key="morning-materialize",
            name="protocol-v1",
            job_name="morning-materialize",
            cron="5 8 * * *",
            timezone="Asia/Shanghai",
            func=morning_materialize_flow,
            entrypoint="goalx_backend.flows:morning_materialize_flow",
            heavy=False,
            catchup=True,
            catchup_after=("draw-results-sweep",),
        ),
        "daily-capture": ScheduledJob(
            key="daily-capture",
            name="protocol-v1",
            job_name="daily-capture",
            cron="0 10,19 * * *",
            timezone="Asia/Shanghai",
            func=daily_capture_flow,
            entrypoint="goalx_backend.flows:daily_capture_flow",
        ),
        "daily-capture-window": ScheduledJob(
            key="daily-capture-window",
            name="protocol-v1-window",
            job_name="daily-capture",
            cron="30 12,16 * * *",
            timezone="Asia/Shanghai",
            func=daily_capture_flow,
            entrypoint="goalx_backend.flows:daily_capture_flow",
            catchup=False,
        ),
        "daily-capture-window-evening": ScheduledJob(
            key="daily-capture-window-evening",
            name="protocol-v1-window-evening",
            job_name="daily-capture",
            cron="0 21 * * *",
            timezone="Asia/Shanghai",
            func=daily_capture_flow,
            entrypoint="goalx_backend.flows:daily_capture_flow",
            catchup=False,
        ),
        "draw-results-sync": ScheduledJob(
            key="draw-results-sync",
            name="protocol-v1",
            job_name="draw-results-sync",
            cron="*/30 0-5,18-23 * * *",
            timezone="Asia/Shanghai",
            func=draw_results_sync_flow,
            entrypoint="goalx_backend.flows:draw_results_sync_flow",
            heavy=True,
            catchup=False,
        ),
        "draw-results-sweep": ScheduledJob(
            key="draw-results-sweep",
            name="protocol-v1-sweep",
            job_name="draw-results-sync",
            cron="0 8 * * *",
            timezone="Asia/Shanghai",
            func=draw_results_sync_flow,
            entrypoint="goalx_backend.flows:draw_results_sync_flow",
            heavy=True,
        ),
        "weekly-refresh": ScheduledJob(
            key="weekly-refresh",
            name="protocol-v1",
            job_name="weekly-refresh",
            cron="10 6 * * 1",
            timezone="Asia/Shanghai",
            func=weekly_refresh_flow,
            entrypoint="goalx_backend.flows:weekly_refresh_flow",
            heavy=True,
        ),
        "daily-wrap": ScheduledJob(
            key="daily-wrap",
            name="protocol-v1",
            job_name="daily-wrap",
            cron="30 23 * * *",
            timezone="Asia/Shanghai",
            func=daily_wrap_flow,
            entrypoint="goalx_backend.flows:daily_wrap_flow",
            heavy=True,
        ),
        "baseline-freeze": ScheduledJob(
            key="baseline-freeze",
            name="protocol-v1",
            job_name="baseline-freeze",
            cron="33 12,16 * * *",
            timezone="Asia/Shanghai",
            func=baseline_freeze_flow,
            entrypoint="goalx_backend.flows:baseline_freeze_flow",
            catchup=False,
        ),
        "baseline-freeze-evening": ScheduledJob(
            key="baseline-freeze-evening",
            name="protocol-v1-evening",
            job_name="baseline-freeze",
            cron="3 21 * * *",
            timezone="Asia/Shanghai",
            func=baseline_freeze_flow,
            entrypoint="goalx_backend.flows:baseline_freeze_flow",
            catchup=False,
        ),
        "auto-paper-day": ScheduledJob(
            key="auto-paper-day",
            name="protocol-v1-day",
            job_name="auto-paper",
            cron="31 12,16 * * *",
            timezone="Asia/Shanghai",
            func=auto_paper_flow,
            entrypoint="goalx_backend.flows:auto_paper_flow",
        ),
        "auto-paper-evening": ScheduledJob(
            key="auto-paper-evening",
            name="protocol-v1-evening",
            job_name="auto-paper",
            cron="1 21 * * *",
            timezone="Asia/Shanghai",
            func=auto_paper_flow,
            entrypoint="goalx_backend.flows:auto_paper_flow",
        ),
        "stack-watchdog": ScheduledJob(
            key="stack-watchdog",
            name="protocol-v1",
            job_name="stack-watchdog",
            cron="*/30 * * * *",
            timezone="Asia/Shanghai",
            func=stack_watchdog_flow,
            entrypoint="goalx_backend.flows:stack_watchdog_flow",
            catchup=False,
        ),
    }
    jobs.update(datasets.build_scheduled_jobs())
    return jobs


# Backward-compatible alias for tests/tooling
build_deployments = build_jobs


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _last_expected_fire(
    trigger: CronTrigger,
    now_local: datetime,
    *,
    lookback_hours: int,
) -> datetime | None:
    cursor = now_local - timedelta(hours=lookback_hours)
    last_fire: datetime | None = None
    # Guard against runaway loops on malformed triggers
    for _ in range(2048):
        next_fire = trigger.get_next_fire_time(last_fire, cursor)
        if next_fire is None or next_fire > now_local:
            break
        last_fire = next_fire
        cursor = next_fire + timedelta(seconds=1)
    return last_fire


def _build_catchup_graph(
    indexed: Sequence[ScheduledJob],
) -> tuple[dict[str, int], dict[str, int], dict[str, list[str]]]:
    """Validate keys/self-loops and build Kahn in-degree + adjacency tables."""
    pos_by_key: dict[str, int] = {}
    for idx, job in enumerate(indexed):
        if job.key in pos_by_key:
            msg = f"duplicate job key in catchup topological sort: {job.key}"
            raise ValueError(msg)
        pos_by_key[job.key] = idx

    in_degree: dict[str, int] = {job.key: 0 for job in indexed}
    dependents: dict[str, list[str]] = {job.key: [] for job in indexed}
    for job in indexed:
        seen_deps: set[str] = set()
        for dep in job.catchup_after:
            if dep == job.key:
                msg = f"catchup self-loop detected on job: {job.key}"
                raise ValueError(msg)
            if dep in seen_deps or dep not in pos_by_key:
                continue
            seen_deps.add(dep)
            dependents[dep].append(job.key)
            in_degree[job.key] += 1
    return pos_by_key, in_degree, dependents


def topological_sort_catchup_jobs(jobs: Sequence[ScheduledJob]) -> list[ScheduledJob]:
    """
    Deterministic Kahn topological sort over ``ScheduledJob.catchup_after``.

    - Dependencies not present in ``jobs`` are ignored cleanly.
    - Ties at the same topological depth preserve original declaration order.
    - Self-loops and cycles raise ``ValueError``.
    """
    indexed: list[ScheduledJob] = list(jobs)
    pos_by_key, in_degree, dependents = _build_catchup_graph(indexed)
    ready: list[tuple[int, str]] = [
        (pos_by_key[key], key) for key, deg in in_degree.items() if deg == 0
    ]
    heapq.heapify(ready)

    ordered: list[ScheduledJob] = []
    while ready:
        idx, key = heapq.heappop(ready)
        ordered.append(indexed[idx])
        for child in dependents[key]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                heapq.heappush(ready, (pos_by_key[child], child))

    if len(ordered) != len(indexed):
        cyclic = sorted(key for key, deg in in_degree.items() if deg > 0)
        msg = f"catchup dependency cycle detected among jobs: {cyclic}"
        raise ValueError(msg)
    return ordered


def detect_missed_jobs(
    now: datetime,
    jobs: Sequence[ScheduledJob],
    watermarks: Mapping[str, Mapping[str, object]],
    *,
    lookback_hours: int = 24,
) -> list[ScheduledJob]:
    """Identify catchup-enabled jobs whose latest scheduled fire missed watermark."""
    aware_now = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    missed: list[ScheduledJob] = []
    for job in jobs:
        if not job.catchup:
            continue
        tz = ZoneInfo(job.timezone)
        trigger = CronTrigger.from_crontab(job.cron, timezone=tz)
        last_expected = _last_expected_fire(
            trigger, aware_now.astimezone(tz), lookback_hours=lookback_hours
        )
        if last_expected is None:
            continue
        wm = watermarks.get(job.key)
        last_ok = _parse_iso_utc(wm.get("last_succeeded_at")) if wm else None
        if last_ok is None or last_ok < last_expected.astimezone(UTC):
            missed.append(job)
    return topological_sort_catchup_jobs(missed)


class EmbeddedScheduler:
    """In-memory APScheduler 3.11 runner with sleep-wakeup catch-up & spawn pool."""

    def __init__(  # noqa: PLR0913
        self,
        jobs: Sequence[ScheduledJob],
        store: CorpusStore,
        *,
        executor: BoundedSubprocessExecutor | None = None,
        auto_catchup: bool = True,
        wakeup_interval_seconds: float = DEFAULT_WAKEUP_INTERVAL_SECONDS,
        clock_drift_threshold_seconds: float = DEFAULT_CLOCK_DRIFT_SECONDS,
        run_heavy_in_subprocess: bool = True,
        now_fn: Callable[[], datetime] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
    ) -> None:
        self._jobs = list(jobs)
        self._jobs_by_key = {job.key: job for job in self._jobs}
        self._store = store
        self._store_lock = threading.Lock()
        self._owns_executor = executor is None
        self._executor = (
            executor if executor is not None else BoundedSubprocessExecutor()
        )
        self._auto_catchup = auto_catchup
        self._wakeup_interval_seconds = wakeup_interval_seconds
        self._clock_drift_threshold_seconds = clock_drift_threshold_seconds
        self._run_heavy_in_subprocess = run_heavy_in_subprocess
        self._now_fn = now_fn if now_fn is not None else lambda: datetime.now(UTC)
        self._monotonic_fn = (
            monotonic_fn if monotonic_fn is not None else time.monotonic
        )

        self._scheduler = AsyncIOScheduler(timezone=SHANGHAI_TZ)
        self._active_jobs: set[str] = set()
        self._job_cond: asyncio.Condition | None = None
        self._running_tasks: set[asyncio.Task[Any]] = set()
        self._catchup_lock = asyncio.Lock()
        self._catchup_task: asyncio.Task[list[str]] | None = None
        self._started_at: str | None = None
        self._heartbeat_at: str | None = None
        self._last_wall: datetime | None = None
        self._last_mono: float | None = None
        self._last_catchup_at: str | None = None
        self._last_catchup_jobs: tuple[str, ...] = ()
        self._last_wakeup_jump_seconds: float | None = None
        self._running = False
        self._stopping = False
        self._post_job_hook: Callable[[str], None] | None = None

    def set_post_job_hook(self, hook: Callable[[str], None] | None) -> None:
        """Register an optional best-effort callback invoked after a job succeeds."""
        self._post_job_hook = hook

    def _close_store(self) -> None:
        close_fn = getattr(self._store, "close", None)
        if callable(close_fn):
            close_fn()

    def _safe_record_start(self, job_key: str, *, started_at: str) -> None:
        with self._store_lock:
            try:
                self._store.record_job_start(job_key, started_at=started_at)
            except sqlite3.Error as exc:
                logger.warning("watermark start write failed for {}: {}", job_key, exc)
            finally:
                self._close_store()

    def _safe_record_finish(
        self,
        job_key: str,
        *,
        status: str,
        finished_at: str,
        error: str | None = None,
        missed_runs_delta: int = 0,
    ) -> None:
        with self._store_lock:
            try:
                self._store.record_job_finish(
                    job_key,
                    status=status,
                    finished_at=finished_at,
                    error=error,
                    missed_runs_delta=missed_runs_delta,
                )
            except sqlite3.Error as exc:
                logger.warning("watermark finish write failed for {}: {}", job_key, exc)
            finally:
                self._close_store()

    def _get_job_cond(self) -> asyncio.Condition:
        if self._job_cond is None:
            self._job_cond = asyncio.Condition()
        return self._job_cond

    async def _wait_for_deps(self, job: ScheduledJob) -> bool:
        if self._stopping:
            return False
        if not job.catchup_after:
            return True
        cond = self._get_job_cond()
        async with cond:
            while any(dep in self._active_jobs for dep in job.catchup_after):
                if self._stopping:
                    return False
                logger.debug(
                    "scheduler deferring {} until deps finish: {}",
                    job.key,
                    sorted(set(job.catchup_after) & self._active_jobs),
                )
                await cond.wait()
                if self._stopping:
                    return False
        return not self._stopping

    async def _run_active_job(
        self, job: ScheduledJob, *, missed_runs_delta: int
    ) -> bool:
        """Record start/finish watermarks around executing ``job``."""
        started_at = self._now_fn().isoformat()
        self._safe_record_start(job.key, started_at=started_at)
        try:
            if job.heavy and self._run_heavy_in_subprocess:
                await self._executor.run_entrypoint_async(job.entrypoint)
            else:
                await asyncio.to_thread(job.func)
        except asyncio.CancelledError:
            self._safe_record_finish(
                job.key,
                status="cancelled",
                finished_at=self._now_fn().isoformat(),
                error="scheduler shutdown",
                missed_runs_delta=missed_runs_delta,
            )
            raise
        except Exception as exc:
            finished_at = self._now_fn().isoformat()
            logger.warning("scheduled job {} failed: {}", job.key, exc)
            self._safe_record_finish(
                job.key,
                status="failed",
                finished_at=finished_at,
                error=f"{type(exc).__name__}: {exc}"[:400],
                missed_runs_delta=missed_runs_delta,
            )
            return False
        finished_at = self._now_fn().isoformat()
        self._safe_record_finish(
            job.key,
            status="ok",
            finished_at=finished_at,
            error=None,
            missed_runs_delta=missed_runs_delta,
        )
        if self._post_job_hook is not None:
            try:
                self._post_job_hook(job.key)
            except Exception as exc:
                logger.warning("post-job hook failed for {}: {}", job.key, exc)
        return True

    async def execute_job(
        self,
        job: ScheduledJob,
        *,
        missed_runs_delta: int = 0,
    ) -> bool:
        """Execute one job safely with DAG wait, overlap guard, and watermark."""
        if self._stopping:
            return False
        cond = self._get_job_cond()
        task = asyncio.current_task()
        if task is not None:
            self._running_tasks.add(task)
        added_active = False
        try:
            try:
                deps_ready = await self._wait_for_deps(job)
            except asyncio.CancelledError:
                return False
            if not deps_ready or self._stopping:
                return False
            if job.key in self._active_jobs:
                logger.debug("scheduler skipping overlapping job: {}", job.key)
                return False
            self._active_jobs.add(job.key)
            added_active = True
            return await self._run_active_job(job, missed_runs_delta=missed_runs_delta)
        finally:
            if task is not None:
                self._running_tasks.discard(task)
            if added_active:
                self._active_jobs.discard(job.key)
                async with cond:
                    cond.notify_all()

    async def run_catchup(self, *, lookback_hours: int = 24) -> list[str]:
        """Compare watermarks against recent cron fire times and run missed jobs."""
        async with self._catchup_lock:
            now = self._now_fn()
            with self._store_lock:
                try:
                    watermarks = self._store.list_watermarks()
                except sqlite3.Error as exc:
                    logger.warning(
                        "scheduler catchup skipped (watermark read): {}", exc
                    )
                    return []
                finally:
                    self._close_store()
            missed = detect_missed_jobs(
                now, self._jobs, watermarks, lookback_hours=lookback_hours
            )
            ran: list[str] = []
            for job in missed:
                ok = await self.execute_job(job, missed_runs_delta=1)
                if ok:
                    ran.append(job.key)
            self._last_catchup_at = self._now_fn().isoformat()
            self._last_catchup_jobs = tuple(ran)
            return ran

    def _persist_heartbeat(self) -> None:
        """Atomically persist scheduler heartbeat under ``<store.root>/runtime/``."""
        root = getattr(self._store, "root", None)
        if not isinstance(root, Path):
            return
        target = root / "runtime" / "scheduler_heartbeat.json"
        payload = {
            "heartbeat_at": self._heartbeat_at,
            "started_at": self._started_at,
            "running": self._running,
            "active_jobs": sorted(self._active_jobs),
            "pid": os.getpid(),
        }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            tmp.replace(target)
        except OSError as exc:
            logger.warning("scheduler heartbeat write failed: {}", exc)

    async def check_wakeup(self) -> float:
        """Heartbeat tick that detects forward macOS sleep-wakeup clock jumps."""
        now = self._now_fn()
        mono = self._monotonic_fn()
        self._heartbeat_at = now.isoformat()
        self._persist_heartbeat()
        jump = 0.0
        if self._last_wall is not None and self._last_mono is not None:
            wall_delta = (now - self._last_wall).total_seconds()
            mono_delta = mono - self._last_mono
            jump = max(0.0, wall_delta - mono_delta)
        self._last_wall = now
        self._last_mono = mono
        if jump >= self._clock_drift_threshold_seconds:
            self._last_wakeup_jump_seconds = jump
            logger.info("scheduler wakeup drift detected ({:.1f}s); catching up", jump)
            if self._running:
                if self._catchup_task is None or self._catchup_task.done():
                    self._catchup_task = asyncio.get_running_loop().create_task(
                        self.run_catchup()
                    )
            else:
                await self.run_catchup()
        return jump

    def start(self) -> None:
        """Register all jobs, start AsyncIOScheduler, and schedule startup catch-up."""
        if self._running:
            return
        self._stopping = False
        for job in self._jobs:
            tz = ZoneInfo(job.timezone)
            trigger = CronTrigger.from_crontab(job.cron, timezone=tz)
            self._scheduler.add_job(
                self.execute_job,
                trigger=trigger,
                args=[job],
                id=job.key,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=DEFAULT_MISFIRE_GRACE_SECONDS,
            )
        self._scheduler.add_job(
            self.check_wakeup,
            trigger=IntervalTrigger(seconds=self._wakeup_interval_seconds),
            id="_wakeup_sentinel",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        now = self._now_fn()
        self._started_at = now.isoformat()
        self._heartbeat_at = self._started_at
        self._last_wall = now
        self._last_mono = self._monotonic_fn()
        with self._store_lock:
            try:
                recovered = self._store.recover_orphaned_running_watermarks(
                    recovered_at=self._started_at
                )
                if recovered:
                    logger.warning(
                        "recovered {} orphaned running watermark(s): {}",
                        len(recovered),
                        recovered,
                    )
            except sqlite3.Error as exc:
                logger.warning("orphan watermark recovery skipped: {}", exc)
            finally:
                self._close_store()
        self._scheduler.start()
        self._running = True
        self._persist_heartbeat()
        if self._auto_catchup:
            loop = asyncio.get_running_loop()
            self._catchup_task = loop.create_task(self.run_catchup())

    async def stop(self) -> None:
        """Gracefully stop scheduler, drain in-flight tasks, and close executor."""
        self._stopping = True
        if self._running:
            self._scheduler.shutdown(wait=False)
            self._running = False
        pending: list[asyncio.Task[Any]] = []
        if self._catchup_task is not None and not self._catchup_task.done():
            self._catchup_task.cancel()
            pending.append(self._catchup_task)
        current = asyncio.current_task()
        for task in list(self._running_tasks):
            if task is not current and not task.done():
                task.cancel()
                pending.append(task)
        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=5.0,
                )
            except TimeoutError:
                logger.warning(
                    "scheduler stop timed out draining {} tasks", len(pending)
                )
        self._catchup_task = None
        if self._owns_executor:
            await asyncio.to_thread(self._executor.shutdown, wait=True, timeout=5.0)

    def snapshot(self) -> dict[str, object]:
        """Expose live scheduler status for `/healthz` / `/readyz` / ops UI."""
        next_runs: dict[str, str | None] = {}
        if self._running:
            for ap_job in self._scheduler.get_jobs():
                if ap_job.id == "_wakeup_sentinel":
                    continue
                next_run = getattr(ap_job, "next_run_time", None)
                next_runs[ap_job.id] = (
                    next_run.isoformat() if isinstance(next_run, datetime) else None
                )
        return {
            "running": self._running,
            "timezone": str(SHANGHAI_TZ),
            "started_at": self._started_at,
            "heartbeat_at": self._heartbeat_at,
            "active_jobs": sorted(self._active_jobs),
            "last_catchup_at": self._last_catchup_at,
            "last_catchup_jobs": list(self._last_catchup_jobs),
            "last_wakeup_jump_seconds": self._last_wakeup_jump_seconds,
            "next_run_by_job": next_runs,
        }


def log_startup_fingerprint() -> None:
    """Log startup git/config/schema identity for morning check inspection."""
    settings = get_settings()
    conn: sqlite3.Connection | None = None
    try:
        conn = db_connect(settings.db_path, readonly=True)
    except sqlite3.Error:
        pass
    try:
        face = process_face(settings, conn=conn)
    finally:
        if conn is not None:
            conn.close()
    logger.info(
        "runtime fingerprint: git_sha={} git_dirty={} config_hash={} schema_version={}",
        face["git_sha"],
        face["git_dirty"],
        face["config_hash"],
        face["schema_version"],
    )
    if face["git_dirty"] == "true":
        logger.warning("WORKTREE DIRTY — 调度在未提交代码上运行(晨检亮黄,照跑不拒)")


@dataclass
class _ServeLockSlot:
    """Hold flock fd alive for the process lifetime."""

    fd: int | None = None


_SERVE_LOCK_NAME = "serve.lock"
_SERVE_LOCK = _ServeLockSlot()


def serve_lock_path() -> Path:
    """Single-instance scheduler lock path (`.scratch/serve.lock`)."""
    return Path(__file__).resolve().parents[4] / ".scratch" / _SERVE_LOCK_NAME


def acquire_serve_lock(path: Path | None = None) -> bool:
    """Non-blocking exclusive flock ensuring one scheduler per checkout."""
    resolved = path if path is not None else serve_lock_path()
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(resolved, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as exc:
        logger.warning("serve 单实例锁不可用（{}）——放行", exc)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    except OSError as exc:
        os.close(fd)
        logger.warning("serve 单实例锁加锁失败（{}）——放行", exc)
        return True
    _SERVE_LOCK.fd = fd
    mark_serve_lock_held(True)
    return True


def release_serve_lock() -> None:
    """Release and close the single-instance scheduler flock if held."""
    fd = _SERVE_LOCK.fd
    _SERVE_LOCK.fd = None
    mark_serve_lock_held(False)
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def select_jobs(only: str | None = None) -> list[ScheduledJob]:
    """Resolve active jobs safely (None -> RESUME_DEPLOYMENTS; 'all' -> all 38)."""
    jobs = build_jobs()
    known = set(jobs)
    if os.environ.get("GOALX_SRCT_NIGHT_OFF"):
        jobs.pop("srct-night", None)
        logger.info("GOALX_SRCT_NIGHT_OFF 置位：摘除 srct-night（手动连续窗防叠加）")
    if only is None:
        wanted = set(RESUME_DEPLOYMENTS)
        return [job for key, job in jobs.items() if key in wanted]
    if only.strip().lower() == "all":
        return list(jobs.values())
    wanted = {name.strip() for name in only.split(",") if name.strip()}
    if not wanted:
        raise SystemExit("--only 为空串或纯分隔符：要全量请显式传 all")
    unknown = wanted - known
    if unknown:
        known_names = sorted(known)
        msg = f"--only 未知作业：{sorted(unknown)}（可用 {known_names}）"
        raise SystemExit(msg)
    selected = [job for key, job in jobs.items() if key in wanted]
    logger.info("schedules --only：{}（其余停采面不注册）", sorted(wanted))
    return selected


def run_scheduler(*jobs: ScheduledJob) -> None:
    """Run `EmbeddedScheduler` standalone until SIGINT/SIGTERM."""

    async def _serve_forever() -> None:
        store = CorpusStore(get_settings().corpus_root)
        scheduler = EmbeddedScheduler(jobs, store)
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:  # pragma: no cover
                pass
        scheduler.start()
        try:
            await stop_event.wait()
        finally:
            await scheduler.stop()
            store.close()
            release_serve_lock()

    asyncio.run(_serve_forever())


def main(only: str | None = None) -> None:
    """Standalone scheduler entrypoint (single-instance lock + APScheduler 3.11)."""
    if not acquire_serve_lock():
        raise SystemExit(
            "goalx scheduler 已在役（.scratch/serve.lock 被持有）——拒绝起第二个实例"
        )
    log_startup_fingerprint()
    selected = select_jobs(only)
    run_scheduler(*selected)


RESUME_DEPLOYMENTS = (
    "morning-materialize",
    "daily-capture",
    "daily-capture-window",
    "daily-capture-window-evening",
    "draw-results-sync",
    "draw-results-sweep",
    "weekly-refresh",
    "daily-wrap",
    "baseline-freeze",
    "baseline-freeze-evening",
    *datasets.resume_names(),
)
DEAD_DEPLOYMENTS = (
    "auto-paper-day",
    "auto-paper-evening",
    "stack-watchdog",
    *datasets.dead_names(),
)
RESUME_JOBS = RESUME_DEPLOYMENTS
DEAD_JOBS = DEAD_DEPLOYMENTS


def build_arg_parser() -> argparse.ArgumentParser:
    """CLI parser for standalone APScheduler runner."""
    parser = argparse.ArgumentParser(
        description="GoalX APScheduler 3.11 调度入口（--only 停采期过滤）"
    )
    parser.add_argument(
        "--only",
        default=",".join(RESUME_DEPLOYMENTS),
        help=(
            "逗号分隔要服务的作业键（全量传 all）。默认停用："
            + ", ".join(DEAD_DEPLOYMENTS)
        ),
    )
    return parser


if __name__ == "__main__":
    args = build_arg_parser().parse_args()
    main(only=args.only)
