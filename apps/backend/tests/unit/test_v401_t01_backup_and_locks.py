"""v4.0.1 Ticket 01 (Ex-H1): root inference, CLI artifacts, manifest cache & locks."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from goalx_backend import (
    cli,
    morning_check,
    rate_limit,
    storage_backup,
    storage_schemas,
    tasks,
)
from goalx_backend.config import Settings
from goalx_backend.storage_layout import StorageLayout


def _unlimited_disk(_path: Path) -> SimpleNamespace:
    return SimpleNamespace(total=10**12, used=0, free=10**12)


def _configure_v2_only_db_path_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    v2root: Path,
    obs_dir: Path,
    cal_path: Path,
) -> None:
    monkeypatch.setattr(storage_backup.shutil, "disk_usage", _unlimited_disk)
    real_probe_locks = storage_backup.probe_active_locks
    monkeypatch.setattr(
        storage_backup,
        "probe_active_locks",
        lambda layout, targets, **_kw: real_probe_locks(
            layout, targets, repo_root=v2root
        ),
    )
    monkeypatch.delenv("GOALX_STATE_ROOT", raising=False)
    monkeypatch.delenv("GOALX_BACKUP_DIR", raising=False)
    monkeypatch.setenv(
        "GOALX_DB_PATH", str(v2root / "workstation" / "workstation.sqlite")
    )
    monkeypatch.setenv(
        "GOALX_RESEARCH_DB_PATH", str(v2root / "catalog" / "catalog.sqlite")
    )
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(v2root / "lake"))
    monkeypatch.setenv("GOALX_OBSERVATIONS_DIR", str(obs_dir))
    monkeypatch.setenv("GOALX_CALIBRATION_ARTIFACT_PATH", str(cal_path))
    monkeypatch.setenv("GOALX_BACKUP_MIN_FREE_BYTES", "1")
    monkeypatch.setenv("GOALX_ALERT_MACOS_ENABLED", "0")


def _seed_v2_and_artifacts(
    tmp_path: Path,
) -> tuple[Path, Path, Path, dict[Path, bytes]]:
    v2root = tmp_path / "v2root"
    storage_schemas.init_storage_v2(StorageLayout(state_root=v2root))
    obs_dir = tmp_path / "observations"
    (obs_dir / "sporttery").mkdir(parents=True)
    expected_bytes: dict[Path, bytes] = {}
    for idx in range(3):
        obs_file = obs_dir / "sporttery" / f"obs-{idx}.json.gz"
        obs_file.write_bytes(gzip.compress(f'{{"seq": {idx}}}\n'.encode()))
        expected_bytes[obs_file] = obs_file.read_bytes()
    cal_path = tmp_path / "signed-calibration.json"
    cal_path.write_text(
        '{"model": "pricing-kernel-v1", "sha256": "abc123"}\n', encoding="utf-8"
    )
    expected_bytes[cal_path] = cal_path.read_bytes()
    return v2root, obs_dir, cal_path, expected_bytes


def test_core_backup_and_volume_sentinel_infer_v2_root_from_db_path_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1.1 (R-01a): unset GOALX_STATE_ROOT infers v2root from GOALX_DB_PATH."""
    monkeypatch.setattr(storage_backup.shutil, "disk_usage", _unlimited_disk)
    ext_cwd = tmp_path / "empty_cwd"
    ext_cwd.mkdir()
    monkeypatch.chdir(ext_cwd)

    v2root = tmp_path / "v2root"
    storage_schemas.init_storage_v2(StorageLayout(state_root=v2root))

    for env_key in (
        "GOALX_STATE_ROOT",
        "GOALX_BACKUP_DIR",
        "GOALX_DB_PATH",
        "GOALX_RESEARCH_DB_PATH",
    ):
        monkeypatch.delenv(env_key, raising=False)

    settings = Settings(
        _env_file=None,
        db_path=v2root / "workstation" / "workstation.sqlite",
        corpus_root=v2root / "lake",
        backup_min_free_bytes=1,
        alert_macos_enabled=False,
    )
    assert settings.state_root == Path("data")

    receipt = tasks.core_backup(settings)
    assert receipt["status"] == "completed"
    archive_path = Path(str(receipt["archive_path"]))
    assert archive_path.is_file()
    assert archive_path.parent == (v2root / "backups" / "workstation").resolve()

    vol_check = morning_check.check_backup_volume_isolation(settings)
    assert vol_check.status == morning_check.DEGRADED
    assert "same_volume_backup_risk" in vol_check.detail
    assert str(v2root.resolve()) in vol_check.detail

    research_only = Settings(
        _env_file=None,
        research_db_path=v2root / "catalog" / "catalog.sqlite",
    )
    assert StorageLayout.from_settings(research_only).state_root == v2root.resolve()


def test_cli_backup_and_restore_roundtrip_observations_and_calibration(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1.1 (R-01b): CLI backup-core & restore-core roundtrip 4 obs + calibration."""
    ext_cwd = tmp_path / "empty_cwd"
    ext_cwd.mkdir()
    monkeypatch.chdir(ext_cwd)

    v2root, obs_dir, cal_path, expected_bytes = _seed_v2_and_artifacts(tmp_path)
    _configure_v2_only_db_path_env(
        monkeypatch, v2root=v2root, obs_dir=obs_dir, cal_path=cal_path
    )

    first = tasks.core_backup()
    assert first["status"] == "completed"
    assert first["artifacts_count"] == 4

    obs_3 = obs_dir / "sporttery" / "obs-3.json.gz"
    obs_3.write_bytes(gzip.compress(b'{"seq": 3}\n'))
    expected_bytes[obs_3] = obs_3.read_bytes()

    assert cli.main(["ops", "backup-core"]) == 0
    bk_receipt = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert bk_receipt["status"] == "completed"
    assert bk_receipt["artifacts_count"] == 5
    assert bk_receipt["artifacts_copied"] == 1
    assert bk_receipt["artifacts_skipped"] == 4
    second_archive = str(bk_receipt["archive_path"])

    for path, raw in expected_bytes.items():
        assert path.read_bytes() == raw

    shutil.rmtree(obs_dir)
    cal_path.unlink()
    assert cli.main(["ops", "restore-core", "--archive", second_archive]) == 0
    rs_receipt = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert rs_receipt["status"] == "completed"
    assert len(cast("list[str]", rs_receipt["restored_artifacts"])) == 5

    for path, raw in expected_bytes.items():
        assert path.read_bytes() == raw
        assert hashlib.sha256(path.read_bytes()).hexdigest() == (
            hashlib.sha256(raw).hexdigest()
        )


def test_cli_restore_never_overwrites_or_deletes_existing_source_observations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1 Invariant: restore preserves any existing source observation file bytes."""
    v2root, obs_dir, cal_path, expected_bytes = _seed_v2_and_artifacts(tmp_path)
    _configure_v2_only_db_path_env(
        monkeypatch, v2root=v2root, obs_dir=obs_dir, cal_path=cal_path
    )

    assert cli.main(["ops", "backup-core"]) == 0
    bk_receipt = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    archive_path = str(bk_receipt["archive_path"])

    extra_obs = obs_dir / "sporttery" / "obs-extra.json.gz"
    extra_bytes = gzip.compress(b'{"seq": 999}\n')
    extra_obs.write_bytes(extra_bytes)
    obs_0 = obs_dir / "sporttery" / "obs-0.json.gz"
    sentinel_existing = gzip.compress(b'{"seq": "existing-do-not-clobber"}\n')
    obs_0.write_bytes(sentinel_existing)
    obs_2 = obs_dir / "sporttery" / "obs-2.json.gz"
    obs_2.unlink()

    assert cli.main(["ops", "restore-core", "--archive", archive_path]) == 0
    rs_partial = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert rs_partial["status"] == "completed"
    assert obs_2.read_bytes() == expected_bytes[obs_2]
    assert extra_obs.read_bytes() == extra_bytes
    assert obs_0.read_bytes() == sentinel_existing


def test_incremental_backup_skips_rehashing_unchanged_observations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1.1 (R-01c): unchanged immutable observations incur zero byte reads."""
    v2root, obs_dir, cal_path, _expected = _seed_v2_and_artifacts(tmp_path)
    _configure_v2_only_db_path_env(
        monkeypatch, v2root=v2root, obs_dir=obs_dir, cal_path=cal_path
    )
    unchanged_files = [obs_dir / "sporttery" / f"obs-{idx}.json.gz" for idx in range(3)]

    first = tasks.core_backup()
    assert first["status"] == "completed"
    assert first["artifacts_copied"] == 4

    obs_3 = obs_dir / "sporttery" / "obs-3.json.gz"
    obs_3.write_bytes(gzip.compress(b'{"match": 3, "sp": 2.10}\n'))

    opened_resolved: list[Path] = []
    real_open = Path.open

    def _spy_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened_resolved.append(self.resolve(strict=False))
        return real_open(self, *args, **kwargs)

    backup_obs_dir = (
        v2root / "backups" / "workstation" / "artifacts" / "observations" / "sporttery"
    )
    unchanged_resolved = {p.resolve() for p in unchanged_files} | {
        (backup_obs_dir / p.name).resolve() for p in unchanged_files
    }

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", _spy_open)
        assert cli.main(["ops", "backup-core"]) == 0
    second = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert second["status"] == "completed"
    assert second["artifacts_count"] == 5
    assert second["artifacts_copied"] == 1
    assert second["artifacts_skipped"] == 4
    assert unchanged_resolved.isdisjoint(opened_resolved)
    assert obs_3.resolve() in opened_resolved
    assert cal_path.resolve() in opened_resolved


def test_incremental_backup_rehashes_when_observation_size_corrupted(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1 Adjacent Boundary (R-01c): size change forces re-hash and preserves old."""
    v2root, obs_dir, cal_path, expected = _seed_v2_and_artifacts(tmp_path)
    _configure_v2_only_db_path_env(
        monkeypatch, v2root=v2root, obs_dir=obs_dir, cal_path=cal_path
    )
    obs_0 = obs_dir / "sporttery" / "obs-0.json.gz"
    obs_1 = obs_dir / "sporttery" / "obs-1.json.gz"
    orig_obs0_bytes = expected[obs_0]
    orig_obs1_bytes = expected[obs_1]

    first = tasks.core_backup()
    archive_1 = Path(str(first["archive_path"]))

    # Boundary A: source observation file suffers size-changing corruption.
    corrupted_bytes = b"truncated-corrupt-bytes"
    assert len(corrupted_bytes) != len(orig_obs0_bytes)
    obs_0.write_bytes(corrupted_bytes)
    corrupted_sha = f"sha256:{hashlib.sha256(corrupted_bytes).hexdigest()}"

    assert cli.main(["ops", "backup-core"]) == 0
    second = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert second["status"] == "completed"
    assert second["artifacts_copied"] == 1
    assert second["combined_logical_sha256"] != first["combined_logical_sha256"]
    archive_2 = Path(str(second["archive_path"]))
    assert storage_backup.verify_backup_archive(archive_2)["ok"] is True

    with tarfile.open(archive_2, "r:gz") as tf:
        mf_member = tf.extractfile("manifest.json")
        assert mf_member is not None
        manifest_2 = json.loads(mf_member.read().decode("utf-8"))
    obs0_entries = [
        item
        for item in manifest_2["artifacts"]
        if item["kind"] == "observations"
        and item["relative_path"] == "sporttery/obs-0.json.gz"
    ]
    assert len(obs0_entries) == 1
    assert obs0_entries[0]["file_sha256"] == corrupted_sha
    assert obs0_entries[0]["size_bytes"] == len(corrupted_bytes)

    # Prior healthy archive_1 remains valid & restores uncorrupted orig_obs0_bytes.
    assert storage_backup.verify_backup_archive(archive_1)["ok"] is True
    shutil.rmtree(obs_dir)
    assert cli.main(["ops", "restore-core", "--archive", str(archive_1)]) == 0
    _ = capsys.readouterr()
    assert obs_0.read_bytes() == orig_obs0_bytes

    # Boundary B: backup mirror file itself suffers size-changing truncation.
    mirror_obs1 = (
        v2root
        / "backups"
        / "workstation"
        / "artifacts"
        / "observations"
        / "sporttery"
        / "obs-1.json.gz"
    )
    mirror_obs1.write_bytes(b"bad")
    assert cli.main(["ops", "backup-core", "--force"]) == 0
    third = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    assert third["status"] == "completed"
    assert third["artifacts_copied"] == 1
    assert mirror_obs1.read_bytes() == orig_obs1_bytes
    assert (
        storage_backup.verify_backup_archive(Path(str(third["archive_path"])))["ok"]
        is True
    )


def _probe_srct_rate_in_subprocess(
    *, cwd: Path, env_overrides: dict[str, str | None]
) -> float:
    env = dict(os.environ)
    for key, val in env_overrides.items():
        if val is None:
            env.pop(key, None)
        else:
            env[key] = val
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from goalx_backend.rate_limit import srct_priority_bucket; "
                "print(srct_priority_bucket().rate_per_minute)"
            ),
        ],
        cwd=str(cwd),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return float(proc.stdout.strip())


def test_serve_lock_detected_from_external_tmp_cwd_non_destructively(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ex-H1.2 (R-14): external /tmp cwd detects inferred runtime & repo serve.lock."""
    ext_cwd = tmp_path / "ext_cwd"
    ext_cwd.mkdir(parents=True)

    v2root = tmp_path / "v2root"
    runtime_lock = v2root / "runtime" / "serve.lock"
    runtime_lock.parent.mkdir(parents=True, exist_ok=True)
    sentinel = b"pid=4242\n"
    runtime_lock.write_bytes(sentinel)

    # 1. With GOALX_REPO_SERVE_LOCK_PATH unset, default candidates include BOTH the
    # real repo-anchored .scratch/serve.lock and inferred <v2root>/runtime/serve.lock.
    with monkeypatch.context() as patch:
        patch.chdir(ext_cwd)
        patch.delenv("GOALX_REPO_SERVE_LOCK_PATH", raising=False)
        patch.delenv("GOALX_STATE_ROOT", raising=False)
        patch.setenv(
            "GOALX_DB_PATH", str(v2root / "workstation" / "workstation.sqlite")
        )
        patch.setenv(
            "GOALX_RESEARCH_DB_PATH", str(v2root / "catalog" / "catalog.sqlite")
        )
        resolved_candidates = {
            p.resolve(strict=False) for p in rate_limit._default_serve_lock_candidates()
        }
        assert Settings(_env_file=None).repo_serve_lock_path is None
    expected_repo_lock = (
        Path(rate_limit.__file__).resolve().parents[4] / ".scratch" / "serve.lock"
    ).resolve(strict=False)
    assert expected_repo_lock in resolved_candidates
    assert runtime_lock.resolve(strict=False) in resolved_candidates

    # Typed Settings field check (Spec (b).1: zero raw os.environ in rate_limit.py):
    custom_lock = tmp_path / "typed_lock" / "serve.lock"
    with monkeypatch.context() as patch:
        patch.setenv("GOALX_REPO_SERVE_LOCK_PATH", str(custom_lock))
        assert Settings(_env_file=None).repo_serve_lock_path == custom_lock
    rate_limit_src = Path(rate_limit.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in rate_limit_src

    # 2. Hermetic subprocess probes (isolated from any live host .scratch/serve.lock).
    repo_anchor_lock = tmp_path / "repo_anchor" / "serve.lock"
    repo_anchor_lock.parent.mkdir(parents=True, exist_ok=True)
    repo_sentinel = b"repo-serve-active\n"
    repo_anchor_lock.write_bytes(repo_sentinel)

    v2_env: dict[str, str | None] = {
        "GOALX_STATE_ROOT": None,
        "GOALX_DB_PATH": str(v2root / "workstation" / "workstation.sqlite"),
        "GOALX_RESEARCH_DB_PATH": str(v2root / "catalog" / "catalog.sqlite"),
        "GOALX_REPO_SERVE_LOCK_PATH": str(repo_anchor_lock),
    }

    # (a) Stale unlocked serve.lock files must NOT throttle or be deleted/truncated.
    assert (
        _probe_srct_rate_in_subprocess(cwd=ext_cwd, env_overrides=v2_env)
        == rate_limit.DEFAULT_SRCT_RATE_PER_MINUTE
    )
    assert runtime_lock.read_bytes() == sentinel
    assert repo_anchor_lock.read_bytes() == repo_sentinel

    # (b) Active flock on inferred <v2root>/runtime/serve.lock halves rate from ext_cwd.
    with runtime_lock.open("r+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert (
                _probe_srct_rate_in_subprocess(cwd=ext_cwd, env_overrides=v2_env)
                == rate_limit.CLI_BACKOFF_SRCT_RATE_PER_MINUTE
            )
            assert runtime_lock.read_bytes() == sentinel
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # (c) Active flock on repo-anchored serve.lock halves rate from ext_cwd.
    with repo_anchor_lock.open("r+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            isolated_env: dict[str, str | None] = {
                "GOALX_STATE_ROOT": str(tmp_path / "other_state"),
                "GOALX_DB_PATH": str(tmp_path / "other_state" / "goalx.db"),
                "GOALX_REPO_SERVE_LOCK_PATH": str(repo_anchor_lock),
            }
            assert (
                _probe_srct_rate_in_subprocess(cwd=ext_cwd, env_overrides=isolated_env)
                == rate_limit.CLI_BACKOFF_SRCT_RATE_PER_MINUTE
            )
            assert repo_anchor_lock.read_bytes() == repo_sentinel
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_sliding_window_limiter_leaks_expired_items_across_200_windows() -> None:
    """Ex-H1.2 (R-14): SlidingWindowLimiter evicts expired items via bucket.leak."""
    now = [1_000.0]
    limiter = rate_limit.SlidingWindowLimiter(clock=lambda: now[0])
    spec = rate_limit.RateSpec(limit=5, window_seconds=1.0)

    for window_idx in range(200):
        now[0] = 1_000.0 + window_idx * 1.5
        for _ in range(5):
            allowed, wait_s = limiter.try_hit(spec)
            assert allowed is True
            assert wait_s == 0.0
        denied, retry_s = limiter.try_hit(spec)
        assert denied is False
        assert retry_s > 0.0

    assert limiter.retained_items(spec) == 5
    assert limiter.retained_items() == 5


def test_multi_step_v1_v2_v3_observation_versions_and_dr_state_root_isolation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-4 & OQ-1: V1->V2->V3 preserves V1 for GFS archive_1; DR --state-root safe."""
    v2root, obs_dir, cal_path, expected = _seed_v2_and_artifacts(tmp_path)
    _configure_v2_only_db_path_env(
        monkeypatch, v2root=v2root, obs_dir=obs_dir, cal_path=cal_path
    )
    from datetime import UTC, datetime

    obs_0 = obs_dir / "sporttery" / "obs-0.json.gz"
    v1_bytes = expected[obs_0]
    orig_cal_bytes = expected[cal_path]

    # V1 archive (Day 1)
    monkeypatch.setattr(
        storage_backup, "_utc_now", lambda: datetime(2027, 1, 1, 15, 45, tzinfo=UTC)
    )
    first = tasks.core_backup()
    archive_v1 = Path(str(first["archive_path"]))

    # Mutate obs-0 -> V2 (Day 2)
    monkeypatch.setattr(
        storage_backup, "_utc_now", lambda: datetime(2027, 1, 2, 15, 45, tzinfo=UTC)
    )
    v2_bytes = b"v2-mutated-observation-payload"
    obs_0.write_bytes(v2_bytes)
    assert cli.main(["ops", "backup-core", "--force"]) == 0
    second = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    archive_v2 = Path(str(second["archive_path"]))

    # Mutate obs-0 -> V3 (Day 3: must NOT overwrite V1 at base observations mirror!)
    monkeypatch.setattr(
        storage_backup, "_utc_now", lambda: datetime(2027, 1, 3, 15, 45, tzinfo=UTC)
    )
    v3_bytes = b"v3-second-mutation-different-length-payload"
    obs_0.write_bytes(v3_bytes)
    assert cli.main(["ops", "backup-core", "--force"]) == 0
    third = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    archive_v3 = Path(str(third["archive_path"]))

    # All 3 historical GFS archives must remain 100% integrity-verified!
    assert storage_backup.verify_backup_archive(archive_v1)["ok"] is True
    assert storage_backup.verify_backup_archive(archive_v2)["ok"] is True
    assert storage_backup.verify_backup_archive(archive_v3)["ok"] is True

    # Simulate live production rotating calibration_artifact_path to a new live file;
    # DR drills to --state-root /tmp/drill_* MUST NOT clobber live cal_path or obs_dir!
    live_cal_sentinel = b'{"model": "live-newer-calibration-do-not-overwrite"}\n'
    cal_path.write_bytes(live_cal_sentinel)

    for label, arch, exp_obs0 in (
        ("drill_v1", archive_v1, v1_bytes),
        ("drill_v2", archive_v2, v2_bytes),
        ("drill_v3", archive_v3, v3_bytes),
    ):
        drill_root = tmp_path / label
        assert (
            cli.main(
                [
                    "ops",
                    "restore-core",
                    "--archive",
                    str(arch),
                    "--state-root",
                    str(drill_root),
                ]
            )
            == 0
        )
        drill_receipt = cast("dict[str, object]", json.loads(capsys.readouterr().out))
        assert drill_receipt["status"] == "completed"
        assert (
            drill_root / "observations" / "sporttery" / "obs-0.json.gz"
        ).read_bytes() == exp_obs0
        assert (drill_root / "models" / cal_path.name).read_bytes() == orig_cal_bytes

    # Live calibration artifact and live obs_0 remain completely untouched!
    assert cal_path.read_bytes() == live_cal_sentinel
    assert obs_0.read_bytes() == v3_bytes


def test_cli_ops_deploy_macos_precheck_resolves_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI ``ops deploy-macos --mode precheck`` 定位真实仓根 pyproject.toml。"""
    v2root = tmp_path / "v2root"
    layout = StorageLayout(state_root=v2root, lake_root=v2root / "lake")
    storage_schemas.init_storage_v2(layout)
    plist_path = tmp_path / "LaunchAgents" / "org.goalx.test.plist"

    with monkeypatch.context() as mp:
        mp.setenv("GOALX_DB_PATH", str(layout.workstation_db_path))
        mp.setenv("GOALX_RESEARCH_DB_PATH", str(layout.catalog_db_path))
        rc = cli.main(
            [
                "ops",
                "deploy-macos",
                "--mode",
                "precheck",
                "--plist-path",
                str(plist_path),
            ]
        )
    payload = cast("dict[str, object]", json.loads(capsys.readouterr().out))
    checks = cast("dict[str, object]", payload["checks"])
    assert rc == 0
    assert payload["ok"] is True
    assert checks["repo_pyproject_exists"] is True
    assert checks["db_readable"] is True
    assert checks["research_db_readable"] is True
