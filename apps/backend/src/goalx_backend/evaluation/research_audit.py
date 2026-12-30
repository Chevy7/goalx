"""Read-only G1 inventory. Never infer a repair, recoverability or a release."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

import psutil

from goalx_backend.data import jc_srct_identity
from goalx_backend.data.ingest.srct_remat import (
    FULL_REMAT_MIN_FREE_DISK_BYTES,
    FULL_REMAT_MIN_HEADROOM_BYTES,
)
from goalx_backend.db import utc_now_iso
from goalx_backend.evaluation.research_intake import digest
from goalx_backend.storage_layout import StorageLayout, infer_domain_layout


def review_queue(backup: Path, previous: Iterable[str] = ()) -> dict[str, object]:
    """Historical catalog review, keeping active bindings and PP conflicts separate."""
    if Path(str(backup) + "-wal").exists():
        raise ValueError("isolated closed backup required")
    with closing(
        sqlite3.connect(
            backup.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=5
        )
    ) as con:
        con.row_factory = sqlite3.Row
        inferred = infer_domain_layout(backup)
        if inferred is not None and inferred[0] == "catalog":
            ref_path = inferred[1].reference_db_path
            if not ref_path.is_file() or Path(str(ref_path) + "-wal").exists():
                raise ValueError("isolated closed reference.sqlite backup required")
            con.execute(
                "ATTACH DATABASE ? AS reference",
                (ref_path.resolve().as_uri() + "?mode=ro&immutable=1",),
            )
        rows, present, total, n = jc_srct_identity.list_adjudication_queue(
            con, limit=1_000_000
        )
    if not present or not total:
        raise ValueError("missing catalog")
    fields = (
        "jc_match_id",
        "sid",
        "league_jc",
        "season",
        "home_jc",
        "away_jc",
        "home_srct",
        "away_srct",
        "kickoff_date",
        "status",
        "cause",
        "strict",
        "orientation_swap",
        "orientation_conflict",
        "orientation_block_reason",
    )
    items = [{k: r[k] for k in fields} for r in rows if not r["active_rulings"]]
    current = {str(r["jc_match_id"]) for r in items}
    ruled = {str(r["jc_match_id"]) for r in rows if r["active_rulings"]}
    prior = set(previous)
    if len(current) != n:
        raise ValueError("incomplete adjudication queue")
    return {
        "catalog_sha256": digest(backup),
        "catalog_n": total,
        "unruled_n": n,
        "snapshot": "catalog_only_no_pool_override",
        "items": items,
        "diff": {
            "still_pending": sorted(prior & current),
            "new": sorted(current - prior),
            "ruled": sorted(prior & ruled),
            "unresolved": sorted(prior - current - ruled),
        }
        if prior
        else None,
    }


def _size(root: Path) -> tuple[int | None, int | None]:
    if root.is_symlink() or not root.exists():
        return None, None
    if root.is_file():
        return root.stat().st_size, 1
    total = count = 0

    def reraise(error: OSError) -> None:
        raise error

    try:
        for directory, _, files in os.walk(root, onerror=reraise, followlinks=False):
            for name in files:
                path = Path(directory) / name
                if path.is_symlink():
                    continue
                total += path.stat().st_size
                count += 1
    except OSError:
        return None, None
    return total, count


def _dedup_dir_bytes(path: Path, seen_roots: list[Path]) -> int:
    resolved = path.resolve()
    if any(resolved == prev or resolved.is_relative_to(prev) for prev in seen_roots):
        return 0
    size, _ = _size(path)
    if size is None:
        return 0
    seen_roots.append(resolved)
    return size


def _compute_volume_attribution(
    layout: StorageLayout,
    old_obs: Path,
    usage: shutil._ntuple_diskusage,
    disk_warning_gib: float,
) -> dict[str, object]:
    """Read-only, deduplicated byte breakdown across GoalX five domains and volume."""
    backups_root = (
        layout.backup_dir
        if layout.backup_dir is not None
        else layout.state_root / "backups"
    )
    raw_domains: list[tuple[str, Path]] = [
        ("workstation", layout.workstation_dir),
        ("reference", layout.reference_dir),
        ("catalog", layout.catalog_dir),
        ("lake/raw", layout.lake_dir / "raw"),
        ("lake/bronze", layout.lake_dir / "bronze"),
        ("runtime", layout.runtime_dir),
        ("backups", backups_root),
    ]
    seen_roots: list[Path] = []
    domain_bytes = {
        label: _dedup_dir_bytes(path, seen_roots) for label, path in raw_domains
    }
    domain_bytes["lake/silver+gold"] = _dedup_dir_bytes(
        layout.lake_dir / "silver", seen_roots
    ) + _dedup_dir_bytes(layout.lake_dir / "gold", seen_roots)
    if old_obs.is_dir():
        domain_bytes["legacy_observations"] = _dedup_dir_bytes(old_obs, seen_roots)

    goalx_total = sum(domain_bytes.values())
    same_device_lake = True
    try:
        if layout.lake_dir.exists():
            same_device_lake = (
                layout.state_root.stat().st_dev == layout.lake_dir.stat().st_dev
            )
    except OSError:
        same_device_lake = True
    non_goalx_used = max(0, usage.used - goalx_total) if same_device_lake else None
    alert_threshold_bytes = int(disk_warning_gib * 1024**3)
    return {
        "volume_total_bytes": usage.total,
        "volume_used_bytes": usage.used,
        "volume_free_bytes": usage.free,
        "same_device_lake": same_device_lake,
        "domain_bytes": domain_bytes,
        "goalx_total_bytes": goalx_total,
        "non_goalx_volume_used_bytes": non_goalx_used,
        "full_remat_breaker_bytes": FULL_REMAT_MIN_FREE_DISK_BYTES,
        "full_remat_breaker_headroom_bytes": (
            usage.free - FULL_REMAT_MIN_FREE_DISK_BYTES
        ),
        "alert_threshold_bytes": alert_threshold_bytes,
        "alert_headroom_bytes": usage.free - alert_threshold_bytes,
        "read_only": True,
        "auto_delete": False,
    }


def inventory(
    layout: StorageLayout, *, disk_warning_gib: float, active: Iterable[Path] = ()
) -> dict[str, object]:
    """Logical bytes and positive reference evidence. Unknown is never reclaimable."""
    paths = {p.resolve() for p in active}

    def item(path: Path, kind: str, recipe: str) -> dict[str, object]:
        size, files = _size(path)
        live = any(
            x == path.resolve() or x.is_relative_to(path.resolve()) for x in paths
        )
        return {
            "path": str(path),
            "class": kind,
            "files": files,
            "logical_bytes": size,
            "active": True if live else None,
            "reclaimable_bytes": None,
            "recovery": recipe,
            "auto_delete": False,
        }

    entries = [
        item(layout.workstation_dir, "rpo0", "verify-backup"),
        item(layout.reference_dir, "rpo0", "verify-backup"),
        item(
            layout.catalog_dir, "derived", "rebuild and compare manifest in isolation"
        ),
    ]
    for base, kind in (
        (layout.runtime_dir, "transient"),
        (layout.lake_dir, "lake"),
        (layout.resolved_backup_dir, "backup"),
    ):
        if not base.is_dir() or base.is_symlink():
            entries.append(item(base, kind, "verify source and active references"))
            continue
        for path in sorted(base.iterdir()):
            role = kind
            if kind == "lake":
                role = (
                    "derived" if path.name in {"silver", "gold", "catalog"} else "rpo0"
                )
            entries.append(
                item(
                    path,
                    role,
                    "verify-backup"
                    if role in {"backup", "rpo0"}
                    else "offline replay and compare checksums",
                )
            )
    # One legacy raw root, if present. Never traverse a legacy operational DB.
    old = layout.state_root / "observations"
    if old.is_dir():
        entries.append(item(old, "rpo0", "validate raw sha256 against receipt"))
    usage = shutil.disk_usage(layout.state_root)
    disk = usage.free
    memory = psutil.virtual_memory().available
    swap = psutil.swap_memory().free
    volume_attribution = _compute_volume_attribution(
        layout, old, usage, disk_warning_gib
    )
    alert_threshold_bytes = int(disk_warning_gib * 1024**3)
    return {
        "checked_at": utc_now_iso(),
        "free_disk_bytes": disk,
        "disk_warning_gib": disk_warning_gib,
        "below_warning": disk < alert_threshold_bytes,
        "available_memory_bytes": memory,
        "free_swap_bytes": swap,
        "full_remat_min_bytes": FULL_REMAT_MIN_HEADROOM_BYTES,
        "full_remat_min_free_disk_bytes": FULL_REMAT_MIN_FREE_DISK_BYTES,
        "full_remat_resource_ok": (
            memory + swap >= FULL_REMAT_MIN_HEADROOM_BYTES
            and disk >= FULL_REMAT_MIN_FREE_DISK_BYTES
        ),
        "publication_recovery": "unverified",
        "volume_attribution": volume_attribution,
        "items": entries,
    }
