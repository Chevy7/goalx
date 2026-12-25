"""Cross-worktree single-writer integrator lease backed by git common dir."""

from __future__ import annotations

import fcntl
import json
import math
import os
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

_LEASE_FILENAME = "goalx-integrator.lease.json"
_LOCK_FILENAME = "goalx-integrator.lease.lock"


class LeaseError(RuntimeError):
    """Base error for integrator lease operations."""


class LeaseConflictError(LeaseError):
    """Raised when an unexpired lease is held by a different owner."""


@dataclass(frozen=True, slots=True)
class LeaseRecord:
    """Serialized lease ownership record."""

    holder: str
    pid: int
    worktree: str
    reason: str
    acquired_at: float
    expires_at: float

    def is_expired(self, now: float) -> bool:
        """Return whether the lease has expired at ``now``."""
        return now >= self.expires_at

    def to_dict(self) -> dict[str, object]:
        """Convert to a JSON-serializable dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> LeaseRecord:
        """Parse a lease record from decoded JSON."""
        holder = data.get("holder")
        pid = data.get("pid")
        worktree = data.get("worktree")
        reason = data.get("reason")
        acquired_at = data.get("acquired_at")
        expires_at = data.get("expires_at")
        if (
            not isinstance(holder, str)
            or isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
            or not isinstance(worktree, str)
            or not isinstance(reason, str)
            or isinstance(acquired_at, bool)
            or not isinstance(acquired_at, (int, float))
            or not math.isfinite(acquired_at)
            or isinstance(expires_at, bool)
            or not isinstance(expires_at, (int, float))
            or not math.isfinite(expires_at)
        ):
            raise LeaseError(f"corrupt lease record: {data!r}")
        return cls(
            holder=holder,
            pid=pid,
            worktree=worktree,
            reason=reason,
            acquired_at=float(acquired_at),
            expires_at=float(expires_at),
        )


def resolve_git_common_dir(repo_root: Path) -> Path:
    """Resolve the shared ``.git`` common directory across worktrees."""
    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    raw = result.stdout.strip()
    common = Path(raw)
    return common if common.is_absolute() else (repo_root / common).resolve()


class IntegratorLease:
    """Atomic cross-worktree single-writer lease using ``fcntl.flock``."""

    def __init__(self, common_dir: Path, worktree: Path | None = None) -> None:
        self.common_dir = common_dir
        self.worktree = worktree or Path.cwd()
        self.lease_path = common_dir / _LEASE_FILENAME
        self.lock_path = common_dir / _LOCK_FILENAME

    @classmethod
    def for_repo(cls, repo_root: Path) -> IntegratorLease:
        """Create a lease handle anchored at the repository's git common dir."""
        return cls(resolve_git_common_dir(repo_root), worktree=repo_root.resolve())

    @contextmanager
    def _locked(self) -> Generator[None]:
        self.common_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read_unlocked(self) -> LeaseRecord | None:
        if not self.lease_path.is_file():
            return None
        try:
            payload = json.loads(self.lease_path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LeaseError(f"failed to read lease file: {exc}") from exc
        if not isinstance(payload, dict):
            raise LeaseError("lease file JSON root must be an object")
        return LeaseRecord.from_dict(payload)

    def _write_unlocked(self, record: LeaseRecord) -> None:
        tmp = self.lease_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record.to_dict(), indent=2) + "\n", "utf-8")
        tmp.replace(self.lease_path)

    def status(self, *, now: float | None = None) -> LeaseRecord | None:
        """Return the active (unexpired) lease record, or ``None`` if vacant."""
        current_time = time.time() if now is None else now
        with self._locked():
            record = self._read_unlocked()
            if record is None or record.is_expired(current_time):
                return None
            return record

    def acquire(
        self,
        holder: str,
        *,
        ttl_seconds: int = 900,
        reason: str = "",
        now: float | None = None,
    ) -> LeaseRecord:
        """Acquire or idempotently renew the lease; reclaim expired leases."""
        if not holder.strip():
            raise LeaseError("holder must be non-empty")
        if ttl_seconds <= 0:
            raise LeaseError("ttl_seconds must be positive")
        current_time = time.time() if now is None else now
        with self._locked():
            existing = self._read_unlocked()
            if (
                existing is not None
                and not existing.is_expired(current_time)
                and existing.holder != holder
            ):
                raise LeaseConflictError(
                    f"lease held by {existing.holder!r} until {existing.expires_at:.0f}"
                )
            record = LeaseRecord(
                holder=holder,
                pid=os.getpid(),
                worktree=str(self.worktree),
                reason=reason or (existing.reason if existing else ""),
                acquired_at=existing.acquired_at
                if existing is not None
                and existing.holder == holder
                and not existing.is_expired(current_time)
                else current_time,
                expires_at=current_time + ttl_seconds,
            )
            self._write_unlocked(record)
            return record

    def renew(
        self,
        holder: str,
        *,
        ttl_seconds: int = 900,
        now: float | None = None,
    ) -> LeaseRecord:
        """Extend an active lease held by ``holder``."""
        if ttl_seconds <= 0:
            raise LeaseError("ttl_seconds must be positive")
        current_time = time.time() if now is None else now
        with self._locked():
            existing = self._read_unlocked()
            if existing is None or existing.is_expired(current_time):
                raise LeaseError("cannot renew: no active lease")
            if existing.holder != holder:
                raise LeaseConflictError(
                    f"cannot renew: lease held by {existing.holder!r}"
                )
            record = LeaseRecord(
                holder=existing.holder,
                pid=os.getpid(),
                worktree=str(self.worktree),
                reason=existing.reason,
                acquired_at=existing.acquired_at,
                expires_at=current_time + ttl_seconds,
            )
            self._write_unlocked(record)
            return record

    def release(self, holder: str, *, now: float | None = None) -> bool:
        """Release the lease if held by ``holder`` (or already expired)."""
        current_time = time.time() if now is None else now
        with self._locked():
            existing = self._read_unlocked()
            if existing is None:
                return False
            if not existing.is_expired(current_time) and existing.holder != holder:
                raise LeaseConflictError(
                    f"cannot release: lease held by {existing.holder!r}"
                )
            self.lease_path.unlink(missing_ok=True)
            return True

    def force_break(self, reason: str) -> LeaseRecord | None:
        """Forcibly remove the lease file (even if corrupt) and return any owner."""
        if not reason.strip():
            raise LeaseError("force_break requires a non-empty reason")
        with self._locked():
            existing: LeaseRecord | None = None
            try:
                existing = self._read_unlocked()
            except LeaseError:
                existing = None
            self.lease_path.unlink(missing_ok=True)
            return existing
