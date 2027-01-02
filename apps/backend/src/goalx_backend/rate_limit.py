"""
Unified sliding-window rate limiter (``pyrate-limiter``) and Source T priority bucket.

Replaces ``limits`` with monotonic-clock ``pyrate-limiter`` buckets encapsulated
solely in this module (enforced by Ruff ``TID251``). Wall-clock jumps cannot
stall or prematurely open windows. CLI processes automatically halve the Source T
rate ceiling from ``30.0/min`` to ``15.0/min`` whenever another active process
holds ``serve.lock``.
"""

from __future__ import annotations

import heapq
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pyrate_limiter import InMemoryBucket, Rate, RateItem, SlidingWindowLog

from goalx_backend.storage_layout import StorageLayout, _probe_flock_held

#: 源T 全局请求优先级：数值越小越优先。
PRIORITY_LIVE = 0
PRIORITY_BACKFILL = 1
DEFAULT_SRCT_RATE_PER_MINUTE = 30.0
CLI_BACKOFF_SRCT_RATE_PER_MINUTE = 15.0


@dataclass(frozen=True, slots=True)
class RateSpec:
    """Rate limit specification: at most ``limit`` hits per ``window_seconds``."""

    limit: int
    window_seconds: float

    def __post_init__(self) -> None:
        """Validate positive limit and window duration."""
        if self.limit <= 0:
            raise ValueError("limit must be > 0")
        if self.window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")

    @property
    def amount(self) -> int:
        """Backward-compatible alias for ``limit`` (legacy ``limits`` API)."""
        return self.limit

    @property
    def interval_ms(self) -> int:
        """Window duration in integer milliseconds (>= 1)."""
        return max(1, round(self.window_seconds * 1000.0))

    @classmethod
    def per_minute(cls, limit: int) -> RateSpec:
        """Create a ``limit`` requests per 60-second sliding window."""
        return cls(limit=limit, window_seconds=60.0)

    @classmethod
    def per_second(cls, limit: int) -> RateSpec:
        """Create a ``limit`` requests per 1-second sliding window."""
        return cls(limit=limit, window_seconds=1.0)


class SlidingWindowLimiter:
    """Thread-safe monotonic sliding-window limiter backed by ``pyrate-limiter``."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[tuple[int, int], InMemoryBucket] = {}

    def _bucket_for(self, spec: RateSpec) -> InMemoryBucket:
        key = (spec.limit, spec.interval_ms)
        bucket = self._buckets.get(key)
        if bucket is None:
            rate = Rate(spec.limit, spec.interval_ms)
            bucket = InMemoryBucket([rate], algorithm=SlidingWindowLog())
            self._buckets[key] = bucket
        return bucket

    def try_hit(self, spec: RateSpec) -> tuple[bool, float]:
        """Attempt one hit; return ``(allowed, wait_seconds)`` using monotonic clock."""
        with self._lock:
            now_ms = int(self._clock() * 1000.0)
            bucket = self._bucket_for(spec)
            bucket.leak(now_ms)
            item = RateItem(name="default", timestamp=now_ms, weight=1)
            allowed = bool(bucket.put(item))
            if allowed:
                return True, 0.0
            wait_ms = bucket.waiting(item)
            ms = int(wait_ms) if isinstance(wait_ms, int) else 5
            return False, max(float(ms) / 1000.0, 0.005)

    def retained_items(self, spec: RateSpec | None = None) -> int:
        """Return currently retained window item count (for ``spec`` or all buckets)."""
        with self._lock:
            if spec is not None:
                bucket = self._buckets.get((spec.limit, spec.interval_ms))
                return bucket.count() if bucket is not None else 0
            return sum(bucket.count() for bucket in self._buckets.values())

    def hit(self, spec: RateSpec) -> bool:
        """Backward-compatible single-shot check returning ``True`` if allowed."""
        allowed, _ = self.try_hit(spec)
        return allowed


def default_limiter(
    *, clock: Callable[[], float] = time.monotonic
) -> SlidingWindowLimiter:
    """Create a fresh monotonic sliding-window limiter."""
    return SlidingWindowLimiter(clock=clock)


class PriorityTokenBucket:
    """Thread-safe strict-priority token bucket (live beats backfill)."""

    def __init__(
        self,
        *,
        rate_per_minute: float = DEFAULT_SRCT_RATE_PER_MINUTE,
        capacity: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be > 0")
        if capacity < 1.0:
            raise ValueError("capacity must be >= 1.0")
        self._rate_per_minute = float(rate_per_minute)
        self._rate_per_sec = self._rate_per_minute / 60.0
        self._capacity = capacity
        self._tokens = capacity
        self._clock = clock
        self._sleeper = sleeper
        self._last_refill = clock()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._waiters: list[tuple[int, int]] = []
        self._granted: dict[int, int] = {}

    @property
    def rate_per_minute(self) -> float:
        """Effective token refill rate per minute."""
        return self._rate_per_minute

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0:
            self._tokens = min(
                self._capacity, self._tokens + elapsed * self._rate_per_sec
            )
            self._last_refill = now

    def try_acquire(self, priority: int = PRIORITY_BACKFILL) -> bool:
        """Non-blocking acquire if token ready and no higher-priority waiter exists."""
        with self._cond:
            self._refill_locked(self._clock())
            if self._waiters and self._waiters[0][0] < priority:
                return False
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                self._granted[priority] = self._granted.get(priority, 0) + 1
                return True
            return False

    def acquire(
        self,
        priority: int = PRIORITY_BACKFILL,
        *,
        timeout: float | None = None,
    ) -> bool:
        """Block until caller is at head of min-heap priority queue and token ready."""
        deadline = None if timeout is None else self._clock() + timeout
        with self._cond:
            self._seq += 1
            entry = (priority, self._seq)
            heapq.heappush(self._waiters, entry)
            try:
                while True:
                    now = self._clock()
                    self._refill_locked(now)
                    if self._waiters[0] == entry and self._tokens >= 1.0:
                        heapq.heappop(self._waiters)
                        self._tokens -= 1.0
                        self._granted[priority] = self._granted.get(priority, 0) + 1
                        self._cond.notify_all()
                        return True
                    wait_for = max((1.0 - self._tokens) / self._rate_per_sec, 0.005)
                    if deadline is not None:
                        remaining = deadline - now
                        if remaining <= 0:
                            self._remove_waiter_locked(entry)
                            self._cond.notify_all()
                            return False
                        wait_for = min(wait_for, remaining)
                    if self._sleeper is time.sleep:
                        self._cond.wait(timeout=wait_for)
                    else:
                        self._cond.release()
                        try:
                            self._sleeper(wait_for)
                        finally:
                            self._cond.acquire()
            except BaseException:
                self._remove_waiter_locked(entry)
                self._cond.notify_all()
                raise

    def _remove_waiter_locked(self, entry: tuple[int, int]) -> None:
        try:
            self._waiters.remove(entry)
            heapq.heapify(self._waiters)
        except ValueError:
            pass

    def stats(self) -> dict[str, object]:
        """Snapshot queue depth and granted counts per priority."""
        with self._cond:
            self._refill_locked(self._clock())
            return {
                "rate_per_minute": self._rate_per_minute,
                "tokens": round(self._tokens, 4),
                "pending": len(self._waiters),
                "granted": dict(self._granted),
            }


_BUCKET_LOCK = threading.Lock()
_SRCT_PRIORITY_BUCKET: PriorityTokenBucket | None = None
_THIS_PROCESS_HOLDS_SERVE_LOCK = False


def mark_serve_lock_held(held: bool = True) -> None:
    """Record whether this process owns ``serve.lock`` (avoids self-throttling)."""
    global _THIS_PROCESS_HOLDS_SERVE_LOCK  # noqa: PLW0603
    with _BUCKET_LOCK:
        _THIS_PROCESS_HOLDS_SERVE_LOCK = held


_REPO_SERVE_LOCK_PATH = Path(__file__).resolve().parents[4] / ".scratch" / "serve.lock"


def _default_serve_lock_candidates() -> tuple[Path, ...]:
    from goalx_backend.config import get_settings  # noqa: PLC0415

    settings = get_settings()
    layout = StorageLayout.from_settings(settings)
    repo_lock = (
        settings.repo_serve_lock_path
        if settings.repo_serve_lock_path is not None
        else _REPO_SERVE_LOCK_PATH
    )
    raw_candidates: tuple[Path, ...] = (
        layout.runtime_dir / "serve.lock",
        settings.state_root / "runtime" / "serve.lock",
        repo_lock,
        *(
            (Path(".scratch") / "serve.lock",)
            if settings.repo_serve_lock_path is None
            else ()
        ),
    )
    seen: set[Path] = set()
    deduped: list[Path] = []
    for candidate in raw_candidates:
        resolved = candidate.expanduser().resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            deduped.append(candidate)
    return tuple(deduped)


def _external_serve_lock_active(lock_paths: Sequence[Path] | None = None) -> bool:
    if _THIS_PROCESS_HOLDS_SERVE_LOCK:
        return False
    candidates = (
        lock_paths if lock_paths is not None else _default_serve_lock_candidates()
    )
    return any(_probe_flock_held(path) for path in candidates)


def srct_priority_bucket(
    *, lock_paths: Sequence[Path] | None = None
) -> PriorityTokenBucket:
    """
    Process-wide Source T global priority token bucket.

    Uses ``30.0/min`` normally; halves to ``15.0/min`` in CLI processes when
    another active process holds an flock on ``serve.lock``.
    """
    global _SRCT_PRIORITY_BUCKET  # noqa: PLW0603
    with _BUCKET_LOCK:
        if lock_paths is not None:
            rate = (
                CLI_BACKOFF_SRCT_RATE_PER_MINUTE
                if _external_serve_lock_active(lock_paths)
                else DEFAULT_SRCT_RATE_PER_MINUTE
            )
            return PriorityTokenBucket(rate_per_minute=rate, capacity=1.0)
        if _SRCT_PRIORITY_BUCKET is None:
            rate = (
                CLI_BACKOFF_SRCT_RATE_PER_MINUTE
                if _external_serve_lock_active()
                else DEFAULT_SRCT_RATE_PER_MINUTE
            )
            _SRCT_PRIORITY_BUCKET = PriorityTokenBucket(
                rate_per_minute=rate, capacity=1.0
            )
        return _SRCT_PRIORITY_BUCKET


def reset_srct_priority_bucket(
    bucket: PriorityTokenBucket | None = None,
) -> PriorityTokenBucket | None:
    """Replace or clear the global Source T bucket (test seam)."""
    global _SRCT_PRIORITY_BUCKET  # noqa: PLW0603
    with _BUCKET_LOCK:
        prev = _SRCT_PRIORITY_BUCKET
        _SRCT_PRIORITY_BUCKET = bucket
        return prev


def throttle(
    limiter: SlidingWindowLimiter,
    item: RateSpec,
    sleeper: Callable[[float], None] = time.sleep,
    *,
    priority_bucket: PriorityTokenBucket | None = None,
    priority: int = PRIORITY_BACKFILL,
) -> None:
    """Wait on optional priority bucket, then sleep monotonic sliding-window delay."""
    if priority_bucket is not None:
        priority_bucket.acquire(priority)
    while True:
        allowed, wait_seconds = limiter.try_hit(item)
        if allowed:
            return
        sleeper(wait_seconds)
