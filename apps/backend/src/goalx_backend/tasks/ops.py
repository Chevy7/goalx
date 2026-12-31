"""Operational backup tasks."""

from __future__ import annotations

from loguru import logger

from goalx_backend.config import Settings, get_settings
from goalx_backend.data import (
    ops_alerts,
)
from goalx_backend.storage_backup import (
    BackupPolicy,
    backup_legacy_active_dbs,
    backup_workstation,
)
from goalx_backend.storage_layout import (
    CORE_BACKUP_DOMAINS,
    StorageLayout,
)
from goalx_backend.tasks._shared import pkg_attr


def core_backup(
    settings: Settings | None = None, *, force: bool = False
) -> dict[str, object]:
    """Daily post-market ``core`` tier hot backup (D-6; covers active legacy DB)."""
    resolved = settings or pkg_attr("get_settings", get_settings)()
    layout = StorageLayout.from_settings(resolved)

    def _alert_on_failure(title: str, message: str) -> None:
        event = ops_alerts.emit_alert(
            resolved,
            fingerprint=f"core_backup:{title}",
            title=f"GoalX 核心热备失败: {title}",
            body=message,
            severity="critical",
        )
        if event.macos_delivery != "sent" and event.email_delivery != "sent":
            logger.warning(
                "core_backup failure alert not delivered (macos={}, email={})",
                event.macos_delivery,
                event.email_delivery,
            )

    policy = BackupPolicy(
        max_dir_bytes=resolved.backup_max_dir_bytes,
        min_free_bytes=resolved.backup_min_free_bytes,
        gfs_daily_keep=resolved.backup_gfs_daily_keep,
        gfs_weekly_keep=resolved.backup_gfs_weekly_keep,
    )

    state_root_resolved = layout.state_root.resolve(strict=False)
    legacy_ops = (
        resolved.db_path
        if resolved.db_path.parent.resolve(strict=False) == state_root_resolved
        else layout.state_root / "goalx.db"
    )
    legacy_research = (
        resolved.research_db_path
        if resolved.research_db_path.parent.resolve(strict=False) == state_root_resolved
        else layout.state_root / "goalx-research.db"
    )
    missing = [dom for dom in CORE_BACKUP_DOMAINS if not layout.db_path(dom).is_file()]
    use_legacy = legacy_ops.is_file() and (
        len(missing) == len(CORE_BACKUP_DOMAINS)
        or legacy_ops.stat().st_mtime > layout.workstation_db_path.stat().st_mtime
    )
    if use_legacy:
        return backup_legacy_active_dbs(
            legacy_ops,
            legacy_research if legacy_research.is_file() else None,
            backup_dir=layout.resolved_backup_dir,
            lock_path=layout.runtime_dir / ".backup.lock",
            policy=policy,
            force=force,
            on_failure_alert=_alert_on_failure,
        )

    # Only skip cleanly before cutover when NEITHER core DB nor legacy DB exists.
    # A single missing RPO=0 core DB MUST fail closed and alert!
    if len(missing) == len(CORE_BACKUP_DOMAINS):
        return {
            "status": "skipped_unmigrated",
            "state_root": str(layout.state_root),
            "missing_dbs": list(missing),
        }

    return backup_workstation(
        layout,
        profile="core",
        env_enabled_dbs=resolved.backup_enabled_dbs,
        policy=policy,
        force=force,
        on_failure_alert=_alert_on_failure,
    )
