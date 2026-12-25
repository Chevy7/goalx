"""
统一限流闸门（用户裁定 HTTP 套件之 limits 件，2026-09-23）与源T 优先级令牌桶（D-5）。

限流一律时间滑动窗口（``MovingWindowRateLimiter`` + ``MemoryStorage``，
进程内、无外部存储依赖）。跨域共享：data/ingest 与 llm 采集器同用。

语义约定：固定礼貌间距 sleep（0.3/0.5s）是**间距参数**，窗口只加顶不改
间距——把均匀间距换成可突发的滑窗对 WAF 敏感源是行为退化（票 57 不变量）。
每次线上尝试前过闸；满窗时睡到窗口滑出再打。

D-5 补充：单进程内嵌调度下，源T 在售临场拍（``PRIORITY_LIVE=0``）与夜班/任期
回填（``PRIORITY_BACKFILL=1``）共享 ``PriorityTokenBucket``，保证临场拍严格优先
获得请求令牌且总速率永不越 ``30/min`` 硬顶。
"""

from __future__ import annotations

import heapq
import threading
import time
from collections.abc import Callable

from limits import RateLimitItem
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

#: 源T 全局请求优先级：数值越小越优先。
PRIORITY_LIVE = 0
PRIORITY_BACKFILL = 1


def default_limiter() -> MovingWindowRateLimiter:
    """新建滑动窗口限流器（每次采集调用一个，随调用生命周期）。"""
    return MovingWindowRateLimiter(MemoryStorage())


class PriorityTokenBucket:
    """Thread-safe strict-priority token bucket (live beats backfill)."""

    def __init__(
        self,
        *,
        rate_per_minute: float = 30.0,
        capacity: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be > 0")
        if capacity < 1.0:
            raise ValueError("capacity must be >= 1.0")
        self._rate_per_sec = rate_per_minute / 60.0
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
                "tokens": round(self._tokens, 4),
                "pending": len(self._waiters),
                "granted": dict(self._granted),
            }


_BUCKET_LOCK = threading.Lock()
_SRCT_PRIORITY_BUCKET: PriorityTokenBucket | None = None


def srct_priority_bucket() -> PriorityTokenBucket:
    """Process-wide Source T global priority token bucket (30/min ceiling)."""
    global _SRCT_PRIORITY_BUCKET  # noqa: PLW0603
    with _BUCKET_LOCK:
        if _SRCT_PRIORITY_BUCKET is None:
            _SRCT_PRIORITY_BUCKET = PriorityTokenBucket(
                rate_per_minute=30.0, capacity=1.0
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
    limiter: MovingWindowRateLimiter,
    item: RateLimitItem,
    sleeper: Callable[[float], None] = time.sleep,
    *,
    priority_bucket: PriorityTokenBucket | None = None,
    priority: int = PRIORITY_BACKFILL,
) -> None:
    """限流闸门：可选先过全局优先级令牌桶，满窗时睡到窗口滑出再打。"""
    if priority_bucket is not None:
        priority_bucket.acquire(priority)
    while not limiter.hit(item):
        wait = float(limiter.get_window_stats(item).reset_time) - time.time()
        sleeper(max(wait, 0.05))
