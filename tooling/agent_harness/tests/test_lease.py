import pytest

from tooling.agent_harness.lease import IntegratorLease, LeaseConflictError, LeaseError


def test_lease_acquire_renew_release_lifecycle(tmp_path):
    lease = IntegratorLease(tmp_path / ".git", worktree=tmp_path)
    assert lease.status(now=100.0) is None

    rec = lease.acquire("worker-a", ttl_seconds=60, reason="merge PR #9", now=100.0)
    assert rec.holder == "worker-a"
    assert rec.expires_at == 160.0
    assert lease.status(now=120.0) == rec

    with pytest.raises(LeaseConflictError):
        lease.acquire("worker-b", ttl_seconds=60, now=120.0)
    with pytest.raises(LeaseConflictError):
        lease.renew("worker-b", ttl_seconds=60, now=120.0)
    with pytest.raises(LeaseConflictError):
        lease.release("worker-b", now=120.0)

    renewed = lease.renew("worker-a", ttl_seconds=120, now=130.0)
    assert renewed.acquired_at == 100.0
    assert renewed.expires_at == 250.0

    assert lease.release("worker-a", now=140.0) is True
    assert lease.release("worker-a", now=140.0) is False
    assert lease.status(now=140.0) is None


def test_expired_lease_is_reclaimed_and_force_break_requires_reason(tmp_path):
    lease = IntegratorLease(tmp_path / ".git", worktree=tmp_path)
    lease.acquire("worker-a", ttl_seconds=10, now=100.0)
    assert lease.status(now=110.0) is None

    reclaimed = lease.acquire("worker-b", ttl_seconds=30, now=110.0)
    assert reclaimed.holder == "worker-b"

    with pytest.raises(LeaseError):
        lease.force_break("   ")
    evicted = lease.force_break("operator override")
    assert evicted is not None
    assert evicted.holder == "worker-b"
    assert lease.status(now=115.0) is None


def test_corrupt_lease_recovery_and_schema_rejects_bool_nan(tmp_path):
    from tooling.agent_harness.lease import LeaseRecord

    with pytest.raises(LeaseError):
        LeaseRecord.from_dict(
            {
                "holder": "a",
                "pid": True,
                "worktree": "/tmp",
                "reason": "",
                "acquired_at": 1.0,
                "expires_at": 2.0,
            }
        )
    with pytest.raises(LeaseError):
        LeaseRecord.from_dict(
            {
                "holder": "a",
                "pid": 1,
                "worktree": "/tmp",
                "reason": "",
                "acquired_at": 1.0,
                "expires_at": float("nan"),
            }
        )
    lease = IntegratorLease(tmp_path / ".git", worktree=tmp_path)
    lease.lease_path.parent.mkdir(parents=True, exist_ok=True)
    lease.lease_path.write_text("{corrupt", "utf-8")
    assert lease.force_break("recover corrupt file") is None
    assert lease.acquire("worker-c", ttl_seconds=60, now=200.0).holder == "worker-c"
