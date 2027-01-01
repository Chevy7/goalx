"""v4 Ticket 01: pyrate-limiter monotonic sliding-window and serve.lock backoff."""

from __future__ import annotations

import fcntl
import time
from pathlib import Path

from goalx_backend.rate_limit import (
    CLI_BACKOFF_SRCT_RATE_PER_MINUTE,
    DEFAULT_SRCT_RATE_PER_MINUTE,
    RateSpec,
    SlidingWindowLimiter,
    default_limiter,
    mark_serve_lock_held,
    srct_priority_bucket,
    throttle,
)


def test_throttle_empty_window_passes_without_wait() -> None:
    waits: list[float] = []
    throttle(default_limiter(), RateSpec.per_second(1), waits.append)
    assert waits == []


def test_throttle_full_window_waits_for_slide() -> None:
    limiter = default_limiter()
    spec = RateSpec.per_second(1)
    waits: list[float] = []

    def sleep_and_record(seconds: float) -> None:
        waits.append(seconds)
        time.sleep(seconds)

    throttle(limiter, spec, lambda _s: None)
    throttle(limiter, spec, sleep_and_record)
    assert 0 < waits[0] <= 1.05


def test_monotonic_window_immune_to_wall_clock_rollback(monkeypatch) -> None:
    now = [1000.0]
    waits: list[float] = []

    def advance(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    limiter = SlidingWindowLimiter(clock=lambda: now[0])
    spec = RateSpec(limit=30, window_seconds=60.0)
    for _ in range(30):
        throttle(limiter, spec, advance)
    assert waits == []

    # Simulate wall clock rolling back by 1 hour.
    monkeypatch.setattr(time, "time", lambda: 1.0)
    now[0] += 10.0  # only 10s elapsed on monotonic clock -> must sleep ~50s
    throttle(limiter, spec, advance)
    assert len(waits) == 1
    assert 49.0 <= waits[0] <= 51.0


def test_srct_bucket_halves_rate_only_when_external_serve_lock_active(
    tmp_path: Path,
) -> None:
    lock_file = tmp_path / "serve.lock"
    lock_file.write_text("stale\n", encoding="utf-8")
    mark_serve_lock_held(False)
    # Unlocked stale file keeps full 30.0/min rate.
    assert (
        srct_priority_bucket(lock_paths=[lock_file]).rate_per_minute
        == DEFAULT_SRCT_RATE_PER_MINUTE
    )

    with lock_file.open("r+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert (
                srct_priority_bucket(lock_paths=[lock_file]).rate_per_minute
                == CLI_BACKOFF_SRCT_RATE_PER_MINUTE
            )
            # Server process itself must not self-throttle.
            mark_serve_lock_held(True)
            assert (
                srct_priority_bucket(lock_paths=[lock_file]).rate_per_minute
                == DEFAULT_SRCT_RATE_PER_MINUTE
            )
        finally:
            mark_serve_lock_held(False)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
