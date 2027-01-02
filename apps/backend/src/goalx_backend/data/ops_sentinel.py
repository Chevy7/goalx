"""
Read-only ops sentinel & adjudication orchestration service (Ticket 10, D-1 / U6).

Aggregates:
- BuildPublication latest runs, APScheduler watermarks, Bronze/Raw quarantine counts,
  disk headroom, active ops alert findings, and recent alert deliveries.
- Per-competition anchor coverage over the upcoming/recent 3-day fixture window
  using exact canonical source tags (`sporttery`, `srct:1x2:177`, `srct:ah:47`,
  `propline:*`) and linked `srct` `source_match_links`.
- 14-day identity daily ledger grid + 7-day closure window progress.
- Real `pool_matches` order & official `draw_results` score wiring for adjudication
  queue & orientation contradiction guard.
- Dual-channel test alert dispatch (external I/O strictly outside SQLite write tx).

Missing or empty surfaces report explicit ``degraded`` status (`空≠无`, D-1).
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from collections import OrderedDict, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from goalx_backend.config import Settings
from goalx_backend.data import (
    decision_supply,
    decision_window,
    fixtures,
    identity_ledger,
    identity_repair,
    jc_srct_identity,
    ops_alerts,
    pool,
    propline_proof,
    results,
)
from goalx_backend.data import team_aliases as team_align
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.publications import latest_publications
from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.modelling import calibrated
from goalx_backend.storage_backup import check_backup_volume_isolation
from goalx_backend.storage_layout import StorageLayout

ANCHOR_BOOK_DICTIONARY: dict[str, str] = {
    "cid177": "平博 1X2 (Pinnacle)",
    "srct:1x2:177": "平博 1X2 (Pinnacle)",
    "177": "平博 1X2 (Pinnacle)",
    "cid47": "平博亚盘 (Pinnacle AH)",
    "srct:ah:47": "平博亚盘 (Pinnacle AH)",
    "47": "平博亚盘 (Pinnacle AH)",
    "cid3": "皇冠 (Crown)",
    "srct:1x2:3": "皇冠 (Crown)",
    "3": "皇冠 (Crown)",
    "cid31": "利记 (SBOBET)",
    "srct:1x2:31": "利记 (SBOBET)",
    "31": "利记 (SBOBET)",
    "propline": "PropLine 平博直连",
    "propline:pinnacle": "PropLine 平博直连",
    "jc": "中国竞彩官方",
    "sporttery": "中国竞彩官方",
}

ANCHOR_MATRIX_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cid177", "cid177"),
    ("cid47", "cid47"),
    ("propline", "propline:pinnacle"),
    ("jc", "sporttery"),
)


def resolve_anchor_book_name(raw_book_id: str) -> str:
    """将内部书商/数据源标识解析为标准直名；未知代号诚实回退原字符串（WC-09）。"""
    normalized = raw_book_id.strip().lower()
    return ANCHOR_BOOK_DICTIONARY.get(normalized, raw_book_id)


def anchor_book_columns() -> list[dict[str, str]]:
    """尖锐锚覆盖矩阵列元数据（直名 + 原始 cid/source 供悬浮排查）。"""
    return [
        {
            "key": key,
            "raw_id": raw_id,
            "display_name": resolve_anchor_book_name(key),
        }
        for key, raw_id in ANCHOR_MATRIX_COLUMNS
    ]


def failed_publication_names(conn: sqlite3.Connection) -> list[str]:
    """返回最近物化状态为 failed 的数据集名称（供验证页哨兵熔断器读取）。"""
    if not table_exists(conn, "build_publications"):
        return []
    pub_map = latest_publications(conn)
    return sorted(
        name for name, entry in pub_map.items() if str(entry["status"]) == "failed"
    )


def _as_int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _probe_disk(corpus_root: Path, threshold_gib: float) -> dict[str, Any]:
    probe = corpus_root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return {
            "path": str(probe),
            "free_gib": None,
            "total_gib": None,
            "threshold_gib": threshold_gib,
            "status": "degraded",
        }
    free_gib = round(usage.free / float(1024**3), 2)
    total_gib = round(usage.total / float(1024**3), 2)
    return {
        "path": str(probe),
        "free_gib": free_gib,
        "total_gib": total_gib,
        "threshold_gib": threshold_gib,
        "status": "low" if free_gib < threshold_gib else "ok",
    }


def _recent_alert_events(
    conn: sqlite3.Connection, *, limit: int = 20
) -> list[dict[str, Any]]:
    if not table_exists(conn, "ops_alert_events"):
        return []
    rows = conn.execute(
        """
        SELECT id, fingerprint, kind, severity, title, body,
               macos_delivery, email_delivery, created_at
        FROM ops_alert_events
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "fingerprint": str(row["fingerprint"]),
            "kind": str(row["kind"]),
            "severity": str(row["severity"]),
            "title": str(row["title"]),
            "body": str(row["body"]),
            "macos_delivery": str(row["macos_delivery"]),
            "email_delivery": str(row["email_delivery"]),
            "created_at": str(row["created_at"]),
        }
        for row in rows
    ]


def _quarantine_summary(store: CorpusStore) -> tuple[dict[str, Any], bool]:
    records = store.quarantine_records_if_present(limit=20)
    counts = store.quarantine_counts_if_present()
    if records is None or counts is None:
        return (
            {
                "status": "degraded",
                "total": None,
                "bronze_count": None,
                "raw_count": None,
                "recent": [],
            },
            False,
        )
    return (
        {
            "status": "ok",
            "total": counts["total"],
            "bronze_count": counts["bronze"],
            "raw_count": counts["raw"],
            "recent": [
                {
                    "id": _as_int(row.get("id")),
                    "layer": str(row.get("layer") or ""),
                    "provider": str(row.get("provider") or ""),
                    "dataset": str(row.get("dataset") or ""),
                    "artifact_key": str(row.get("artifact_key") or ""),
                    "reason": str(row.get("reason") or ""),
                    "intact_rows": _as_int(row.get("intact_rows")),
                    "replayed_rows": _as_int(row.get("replayed_rows")),
                    "quarantined_at": str(row.get("quarantined_at") or ""),
                }
                for row in records
            ],
        },
        True,
    )


def pool_orders_if_present(conn: sqlite3.Connection) -> pool.PoolOrders:
    """Return official pool match orders when `pool_matches` exists."""
    if not table_exists(conn, "pool_matches"):
        return {}
    return pool.pool_match_orders(conn)


def official_scores_by_jc_id(conn: sqlite3.Connection) -> dict[str, str]:
    """Return official non-void `draw_results` scores keyed by Jingcai match ID."""
    return results.draw_result_scores_by_jc_id(conn)


def _live_catalog_srct_scores(
    rconn: sqlite3.Connection,
    uniform_scores: dict[str, str],
    store: CorpusStore | None,
) -> dict[str, tuple[int, int]]:
    if store is None or not uniform_scores:
        return {}
    sids = jc_srct_identity.pending_live_score_sids(rconn, uniform_scores.keys())
    return jc_srct_identity.day_catalog_scores_by_sid(store, sids)


def resolve_pool_order_for_subject(
    conn: sqlite3.Connection, rconn: sqlite3.Connection, subject: str
) -> str | None:
    """Resolve official pool roster order for one linked catalog row."""
    orders = pool_orders_if_present(conn)
    pairs = orders.get(subject, ())
    if not pairs or not table_exists(rconn, "jc_srct_catalog"):
        return None
    row = rconn.execute(
        "SELECT home_jc, away_jc FROM jc_srct_catalog WHERE jc_match_id = ?",
        (subject,),
    ).fetchone()
    if row is None:
        return None
    verdict = identity_repair.pool_order_verdict(
        str(row["home_jc"] or ""), str(row["away_jc"] or ""), pairs
    )
    return None if verdict == "absent" else verdict


def adjudication_queue_snapshot(
    conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    *,
    limit: int = 100,
    store: CorpusStore | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build /api/v1/ops/adjudications payload backed by real pool orders & scores."""
    resolved_today = (now or datetime.now(UTC)).astimezone(UTC).date()
    pool_orders = pool_orders_if_present(conn)
    official_scores = official_scores_by_jc_id(conn)
    uniform_scores = results.uniform_score_strings_by_jc_id(conn)
    live_fixtures = fixtures.jingcai_fixture_teams_by_jc_id(conn)
    srct_scores = _live_catalog_srct_scores(rconn, uniform_scores, store)
    items, catalog_present, _total_rows, _total_unruled = (
        jc_srct_identity.list_adjudication_queue(
            rconn,
            limit=limit,
            pool_orders=pool_orders,
            official_scores=official_scores,
            uniform_scores=uniform_scores,
            pool_order_resolver=identity_repair.pool_order_verdict,
            live_fixtures=live_fixtures,
            srct_scores=srct_scores,
            today=resolved_today,
        )
    )
    history = jc_srct_identity.list_adjudication_history(rconn, limit=limit)
    return {
        "status": "ok" if catalog_present else "degraded",
        "degraded_reason": None if catalog_present else "jc_srct_catalog_missing",
        "items": items,
        "history": history,
    }


def _format_headline(
    overall_status: str,
    *,
    failed_pubs: int,
    critical_findings: int,
    degraded_count: int,
    pending_adjudications: int | None,
) -> str:
    pending_suffix = (
        f" · 待裁 {pending_adjudications}"
        if pending_adjudications is not None and pending_adjudications > 0
        else ""
    )
    if overall_status == "alert":
        parts: list[str] = []
        if failed_pubs > 0:
            parts.append(f"{failed_pubs} 项失败")
        if critical_findings > 0:
            parts.append(f"{critical_findings} 项告警")
        detail = " / ".join(parts) if parts else "异常"
        return f"哨兵告警: {detail}{pending_suffix}"
    if overall_status == "degraded":
        return f"哨兵降级 · {degraded_count} 项待查{pending_suffix}"
    return f"哨兵正常{pending_suffix}"


def _read_publications(
    conn: sqlite3.Connection, degraded_reasons: list[str]
) -> list[dict[str, Any]]:
    if not table_exists(conn, "build_publications"):
        degraded_reasons.append("build_publications_table_missing")
        return []
    pub_map = latest_publications(conn)
    if not pub_map:
        degraded_reasons.append("build_publications_empty")
        return []
    return [
        {
            "dataset": name,
            "status": str(entry["status"]),
            "ran_at": str(entry["ran_at"]),
            "note": str(entry["note"]),
            "inputs": entry["inputs"],
            "backlog": entry["backlog"],
        }
        for name, entry in pub_map.items()
    ]


def _read_watermarks(
    store: CorpusStore, degraded_reasons: list[str]
) -> list[dict[str, Any]]:
    watermarks_raw = store.dataset_watermarks_if_present()
    if watermarks_raw is None:
        degraded_reasons.append("dataset_watermarks_unavailable")
        return []
    if not watermarks_raw:
        degraded_reasons.append("dataset_watermarks_empty")
        return []
    return [
        {
            "job_key": str(row.get("job_key") or ""),
            "last_started_at": (
                str(row["last_started_at"]) if row.get("last_started_at") else None
            ),
            "last_succeeded_at": (
                str(row["last_succeeded_at"]) if row.get("last_succeeded_at") else None
            ),
            "last_status": str(row.get("last_status") or "never"),
            "last_error": str(row["last_error"]) if row.get("last_error") else None,
            "missed_runs": _as_int(row.get("missed_runs")),
            "updated_at": str(row.get("updated_at") or ""),
        }
        for row in watermarks_raw
    ]


_SENTINEL_CACHE_MAXSIZE = 16
_SENTINEL_CACHE_LOCK = threading.Lock()
_SENTINEL_ADJUDICATION_CACHE: OrderedDict[tuple[str, ...], tuple[bool, int, int]] = (
    OrderedDict()
)


def reset_sentinel_cache() -> None:
    """Clear cached slow-moving sentinel adjudication counts."""
    with _SENTINEL_CACHE_LOCK:
        _SENTINEL_ADJUDICATION_CACHE.clear()


def _research_db_path(rconn: sqlite3.Connection, fallback: Path) -> str:
    try:
        rows = rconn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if str(row[1]) == "main" and row[2]:
                return str(Path(str(row[2])).resolve(strict=False))
    except sqlite3.Error:
        pass
    return str(fallback.resolve(strict=False))


def _day_catalog_watermark(store: CorpusStore) -> str:
    parquet_path = store.silver_path("srct", "day_catalog") / "data.parquet"
    try:
        st = parquet_path.stat()
    except OSError:
        return "missing"
    return f"dc:{st.st_mtime_ns}:{st.st_size}"


def _research_adjudication_watermarks(rconn: sqlite3.Connection) -> list[str]:
    parts: list[str] = []
    if table_exists(rconn, "jc_srct_catalog"):
        r = rconn.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM jc_srct_catalog"
        ).fetchone()
        parts.append(f"cat:{r[0]}:{r[1]}")
    else:
        parts.append("cat:missing")
    if table_exists(rconn, "jc_srct_catalog_state"):
        r = rconn.execute(
            "SELECT COUNT(*), COALESCE(MAX(input_fingerprint), ''), "
            "COALESCE(MAX(last_build_at), '') FROM jc_srct_catalog_state"
        ).fetchone()
        parts.append(f"catst:{r[0]}:{r[1]}:{r[2]}")
    else:
        parts.append("catst:missing")
    if table_exists(rconn, "jc_identity_adjudications"):
        r = rconn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(decided_at), ''), "
            "COALESCE(SUM(length(decision) + length(COALESCE(sid, ''))), 0) "
            "FROM jc_identity_adjudications"
        ).fetchone()
        parts.append(f"adj:{r[0]}:{r[1]}:{r[2]}:{r[3]}")
    else:
        parts.append("adj:missing")
    return parts


def _runtime_match_watermarks(conn: sqlite3.Connection) -> list[str]:
    parts: list[str] = []
    if table_exists(conn, "pool_matches"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(kickoff_utc), ''), "
            "COALESCE(SUM(length(home_team) + length(away_team)), 0) FROM pool_matches"
        ).fetchone()
        parts.append(f"pm:{r[0]}:{r[1]}:{r[2]}:{r[3]}")
    else:
        parts.append("pm:missing")
    if table_exists(conn, "fixtures"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(kickoff_utc), ''), "
            "COALESCE(SUM(home_team_id + away_team_id + competition_id), 0) "
            "FROM fixtures"
        ).fetchone()
        parts.append(f"fx:{r[0]}:{r[1]}:{r[2]}:{r[3]}")
    else:
        parts.append("fx:missing")
    if table_exists(conn, "match_codes"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM match_codes"
        ).fetchone()
        parts.append(f"mc:{r[0]}:{r[1]}")
    else:
        parts.append("mc:missing")
    if table_exists(conn, "source_match_links"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), "
            "COALESCE(MAX(confirmed_at), ''), COALESCE(MAX(mapped_at), ''), "
            "COALESCE(SUM(CASE WHEN status = 'linked' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(length(COALESCE(source_match_id, ''))), 0) "
            "FROM source_match_links"
        ).fetchone()
        parts.append(f"sml:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}")
    else:
        parts.append("sml:missing")
    parts.append(team_align.team_aliases_watermark(conn))
    return parts


def _runtime_result_watermarks(conn: sqlite3.Connection) -> list[str]:
    parts: list[str] = []
    if table_exists(conn, "draw_results"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(created_at), '') "
            "FROM draw_results"
        ).fetchone()
        parts.append(f"dr:{r[0]}:{r[1]}:{r[2]}")
    else:
        parts.append("dr:missing")
    if table_exists(conn, "draw_result_revisions"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(recorded_at), '') "
            "FROM draw_result_revisions"
        ).fetchone()
        parts.append(f"drr:{r[0]}:{r[1]}:{r[2]}")
    else:
        parts.append("drr:missing")
    if table_exists(conn, "uniform_result_observations"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(observed_at), '') "
            "FROM uniform_result_observations"
        ).fetchone()
        parts.append(f"uro:{r[0]}:{r[1]}:{r[2]}")
    else:
        parts.append("uro:missing")
    return parts


def _sentinel_adjudication_watermark(
    conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    today: date | None = None,
) -> tuple[str, ...]:
    """Composite watermark across catalog, adjudications, runtime & day_catalog."""
    resolved_today = today if today is not None else datetime.now(UTC).date()
    return (
        _research_db_path(rconn, settings.research_db_path),
        f"pending_day:{resolved_today.isoformat()}",
        *_research_adjudication_watermarks(rconn),
        *_runtime_match_watermarks(conn),
        *_runtime_result_watermarks(conn),
        _day_catalog_watermark(store),
    )


def _cached_adjudication_counts(
    conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    today: date | None = None,
) -> tuple[bool, int, int]:
    resolved_today = today if today is not None else datetime.now(UTC).date()
    key = _sentinel_adjudication_watermark(
        conn, rconn, store, settings, today=resolved_today
    )
    with _SENTINEL_CACHE_LOCK:
        hit = _SENTINEL_ADJUDICATION_CACHE.get(key)
        if hit is not None:
            _SENTINEL_ADJUDICATION_CACHE.move_to_end(key)
            return hit

    pool_orders = pool_orders_if_present(conn)
    official_scores = official_scores_by_jc_id(conn)
    uniform_scores = results.uniform_score_strings_by_jc_id(conn)
    live_fixtures = fixtures.jingcai_fixture_teams_by_jc_id(conn)
    srct_scores = _live_catalog_srct_scores(rconn, uniform_scores, store)
    _queue_items, catalog_present, catalog_total_rows, total_unruled = (
        jc_srct_identity.list_adjudication_queue(
            rconn,
            limit=0,
            pool_orders=pool_orders,
            official_scores=official_scores,
            uniform_scores=uniform_scores,
            pool_order_resolver=identity_repair.pool_order_verdict,
            live_fixtures=live_fixtures,
            srct_scores=srct_scores,
            today=resolved_today,
        )
    )
    value = (catalog_present, catalog_total_rows, total_unruled)
    with _SENTINEL_CACHE_LOCK:
        _SENTINEL_ADJUDICATION_CACHE[key] = value
        _SENTINEL_ADJUDICATION_CACHE.move_to_end(key)
        while len(_SENTINEL_ADJUDICATION_CACHE) > _SENTINEL_CACHE_MAXSIZE:
            _SENTINEL_ADJUDICATION_CACHE.popitem(last=False)
    return value


def _record_calibration_health(
    settings: Settings,
    *,
    now: datetime,
    findings: list[dict[str, str]],
    degraded_reasons: list[str],
) -> calibrated.CalibrationHealth:
    cal_health = calibrated.inspect_calibration_artifact(
        settings.calibration_artifact_path,
        now=now,
    )
    if cal_health.status == "expired_fail_closed":
        findings.append(
            {
                "fingerprint": "calibration_artifact_expired",
                "severity": "critical",
                "title": "GoalX 折外校准工件已过期（Fail-Closed）",
                "body": (
                    f"工件 {cal_health.artifact_version} 已于 {cal_health.expires_at} "
                    "过期，在线估值已退回 diagnostic_only / Unpriced。"
                ),
            }
        )
    elif cal_health.status == "version_mismatch":
        findings.append(
            {
                "fingerprint": "calibration_artifact_version_mismatch",
                "severity": "critical",
                "title": "GoalX 折外校准工件版本或签名校验失败",
                "body": (
                    f"校准工件校验失败 ({cal_health.reason})，"
                    "在线估值已退回 diagnostic_only / Unpriced。"
                ),
            }
        )
    elif cal_health.status == "expiring_soon":
        remaining_text = (
            f"{cal_health.remaining_hours:.1f} 小时"
            if cal_health.remaining_hours is not None
            else "未知时间"
        )
        findings.append(
            {
                "fingerprint": "calibration_artifact_expiring_soon",
                "severity": "warning",
                "title": "GoalX 折外校准工件即将过期",
                "body": (
                    f"工件 {cal_health.artifact_version} 仅剩 "
                    f"{remaining_text}到期"
                    f"（{cal_health.expires_at}）。"
                ),
            }
        )
    elif cal_health.status == "missing":
        degraded_reasons.append("calibration_artifact_missing")
    return cal_health


def ops_sentinel_snapshot(
    conn: sqlite3.Connection,
    rconn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble full read-only /ops sentinel snapshot with explicit degradation."""
    current = now or datetime.now(UTC)
    degraded_reasons: list[str] = []

    publications = _read_publications(conn, degraded_reasons)
    watermarks = _read_watermarks(store, degraded_reasons)

    quarantine, quarantine_ok = _quarantine_summary(store)
    if not quarantine_ok:
        degraded_reasons.append("quarantine_ledger_unavailable")

    night_summaries = store.night_summaries_if_present(limit=1)
    if not night_summaries:
        degraded_reasons.append("night_summary_unavailable")

    disk = _probe_disk(store.root, settings.alert_min_free_disk_gib)
    if disk["status"] == "degraded":
        degraded_reasons.append("disk_usage_unavailable")

    backup_layout = StorageLayout.from_settings(settings)
    backup_volume_isolation = check_backup_volume_isolation(
        backup_layout.state_root, backup_layout.resolved_backup_dir
    )
    if backup_volume_isolation["status"] == "warn":
        degraded_reasons.append("same_volume_backup_risk")

    findings_raw = ops_alerts.evaluate_health(conn, store, settings, now=current)
    findings = [
        {
            "fingerprint": f.fingerprint,
            "severity": f.severity,
            "title": f.title,
            "body": f.body,
        }
        for f in findings_raw
    ]

    cal_health = _record_calibration_health(
        settings,
        now=current,
        findings=findings,
        degraded_reasons=degraded_reasons,
    )

    catalog_present, catalog_total_rows, total_unruled = _cached_adjudication_counts(
        conn, rconn, store, settings, today=current.astimezone(UTC).date()
    )
    if catalog_present:
        pending_adjudications: int | None = total_unruled
        if catalog_total_rows == 0:
            degraded_reasons.append("jc_srct_catalog_empty")
    else:
        pending_adjudications = None
        degraded_reasons.append("jc_srct_catalog_missing")

    failed_pubs = sum(1 for pub in publications if pub["status"] == "failed")
    critical_findings = sum(1 for f in findings if f["severity"] == "critical")
    warning_findings = sum(1 for f in findings if f["severity"] == "warning")

    if critical_findings > 0 or failed_pubs > 0:
        overall_status = "alert"
    elif warning_findings > 0 or degraded_reasons:
        overall_status = "degraded"
    else:
        overall_status = "healthy"

    headline = _format_headline(
        overall_status,
        failed_pubs=failed_pubs,
        critical_findings=critical_findings,
        degraded_count=max(len(degraded_reasons), warning_findings),
        pending_adjudications=pending_adjudications,
    )

    return {
        "checked_at": current.isoformat(timespec="seconds") if now else utc_now_iso(),
        "overall_status": overall_status,
        "headline": headline,
        "degraded_reasons": degraded_reasons,
        "pending_adjudications": pending_adjudications,
        "findings": findings,
        "publications": publications,
        "watermarks": watermarks,
        "quarantine": quarantine,
        "disk": disk,
        "backup_volume_isolation": backup_volume_isolation,
        "calibration": cal_health.to_dict(),
        "channels": {
            "macos_enabled": bool(settings.alert_macos_enabled),
            "smtp_configured": bool(
                settings.alert_smtp_host and settings.alert_smtp_to
            ),
        },
        "recent_alerts": _recent_alert_events(conn, limit=20),
    }


def _pct(numerator: int, denominator: int) -> float:
    return round((numerator / denominator) * 100.0, 1) if denominator > 0 else 0.0


def _verify_sentinel_groups(
    conn: sqlite3.Connection, sources: dict[int, set[str]], cutoff: str
) -> None:
    pp = {fid for fid, books in sources.items() if "propline:pinnacle" in books}
    if pp:
        verified = (
            propline_proof.covered_at(conn, pp, datetime.fromisoformat(cutoff))
            if table_exists(conn, "propline_verified_binds")
            else set()
        )
        for fid in pp - verified:
            sources[fid].discard("propline:pinnacle")


def _effective_receipt_clock(
    fid: int,
    now_dt: datetime,
    close_by_fid: dict[int, datetime] | None,
) -> datetime:
    close_dt = close_by_fid.get(fid) if close_by_fid is not None else None
    return min(now_dt, close_dt) if close_dt is not None else now_dt


def _fixture_close_utc(
    conn: sqlite3.Connection, fid: int, kickoff_raw: object, as_of_iso: str
) -> datetime | None:
    ko = fixtures.kickoff_to_utc(str(kickoff_raw or ""))
    if ko is None:
        return None
    stop_dt = decision_window.classify_salestop_window(ko).effective_salestop_utc
    close_dt = min(ko, stop_dt)
    sale = fixtures.latest_match_sale_state_asof(conn, fid, as_of_iso)
    if sale is not None and str(sale["sale_state"]) == "stopped":
        stopped_dt = _parse_iso_utc(sale["observed_at"])
        if stopped_dt is not None:
            close_dt = min(close_dt, stopped_dt)
    return close_dt


def _merge_decision_receipts(
    sources: dict[int, set[str]],
    receipt_age_s: dict[int, float],
    snap_obs_dt: dict[tuple[int, str], datetime],
    receipts: dict[int, dict[decision_supply.Market, decision_supply.Page]],
    now_dt: datetime,
    close_by_fid: dict[int, datetime] | None = None,
) -> None:
    """Merge latest valid receipts while honoring explicit withdrawals."""
    for fid, pages in receipts.items():
        ref_dt = _effective_receipt_clock(fid, now_dt, close_by_fid)
        for market, page in pages.items():
            if market == "1x2":
                page_books = {
                    q.bookmaker
                    for q in page.prices
                    if q.bookmaker.startswith("srct:1x2:")
                }
                snap_dt = snap_obs_dt.get((fid, "srct:1x2:177"))
                if "srct:1x2:177" in page_books:
                    sources[fid].add("srct:1x2:177")
                    receipt_age_s[fid] = max(
                        0.0, (ref_dt - page.received).total_seconds()
                    )
                elif snap_dt is None or page.received >= snap_dt:
                    sources[fid].discard("srct:1x2:177")
                    receipt_age_s.pop(fid, None)
            elif market == "ah" and any(
                q.bookmaker == "srct:ah:47" for q in page.prices
            ):
                sources[fid].add("srct:ah:47")


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (
        parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    )


def _window_anchor_sources(  # noqa: C901, PLR0912, PLR0913 read-only aggregator
    conn: sqlite3.Connection,
    start_iso: str,
    end_iso: str,
    cutoff: str,
    window: decision_window.DecisionWindow | None,
    *,
    receipts: dict[int, dict[decision_supply.Market, decision_supply.Page]]
    | None = None,
    now_dt: datetime | None = None,
    close_by_fid: dict[int, datetime] | None = None,
) -> tuple[dict[int, set[str]], set[int], dict[int, float]]:
    """Measured complete snapshots & latest decision receipts with explicit age."""
    sources: dict[int, set[str]] = defaultdict(set)
    receipt_age_s: dict[int, float] = {}
    snap_obs_dt: dict[tuple[int, str], datetime] = {}
    if table_exists(conn, "odds_snapshots") and table_exists(
        conn, "quote_observations"
    ):
        groups = conn.execute(
            """
           SELECT o.fixture_id,o.source,o.market_code,o.observation_id,
                  MAX(r.observed_at) AS obs_at
           FROM odds_snapshots o JOIN fixtures f ON f.id=o.fixture_id
           JOIN quote_observations r ON r.id=o.observation_id
           WHERE f.kickoff_utc BETWEEN ? AND ? AND o.purpose='live_capture'
             AND r.purpose='live' AND r.raw_sha256!=''
             AND (? OR o.source='propline:pinnacle')
             AND julianday(o.created_at)<=julianday(?)
             AND julianday(r.created_at)<=julianday(?)
             AND julianday(r.observed_at)<=julianday(?)
             AND julianday(o.observed_at)=julianday(r.observed_at)
             AND (o.source_updated_at IS NULL
                  OR julianday(o.source_updated_at)<=julianday(?))
             AND ((o.source='srct:1x2:177' AND r.source='srct')
                OR (o.source='srct:ah:47' AND r.source='srct')
                OR (o.source='propline:pinnacle' AND r.source='propline'
                    AND f.propline_event_id IS NOT NULL)
                OR (o.source='sporttery' AND r.source='sporttery'))
           GROUP BY o.fixture_id,o.source,o.market_code,o.observation_id,o.captured_at,
                    json_extract(CASE WHEN json_valid(o.meta)
                                 THEN o.meta END,'$.goal_line')
           HAVING MIN(o.odds)>1 AND MAX(o.odds)<1e308
              AND COUNT(*)=COUNT(DISTINCT o.selection_code)
              AND SUM(o.selection_code IN ('h','d','a'))=COUNT(*)
              AND ((o.market_code='had' AND o.source!='srct:ah:47' AND COUNT(*)=3)
               OR (o.market_code='ah' AND o.source='srct:ah:47'
                   AND COUNT(*)=2 AND SUM(o.selection_code='d')=0))
           """,
            (start_iso, end_iso, window is None, cutoff, cutoff, cutoff, cutoff),
        )
        for row in groups:
            fid = int(row["fixture_id"])
            src = str(row["source"])
            sources[fid].add(src)
            obs_dt = _parse_iso_utc(row["obs_at"])
            if obs_dt is not None:
                prev = snap_obs_dt.get((fid, src))
                if prev is None or obs_dt > prev:
                    snap_obs_dt[(fid, src)] = obs_dt
    _verify_sentinel_groups(conn, sources, cutoff)
    linked = set()
    if table_exists(conn, "source_match_links"):
        linked = {
            int(row[0])
            for row in conn.execute(
                """
          SELECT l.fixture_id FROM source_match_links l
          JOIN fixtures f ON f.id=l.fixture_id
          WHERE l.source='srct' AND l.status='linked' AND l.source_match_id IS NOT NULL
            AND julianday(l.confirmed_at)<=julianday(?)
            AND julianday(l.mapped_at)<=julianday(?)
            AND f.kickoff_utc BETWEEN ? AND ?
        """,
                (cutoff, cutoff, start_iso, end_iso),
            )
        }
    if window is not None:
        for fid, pages in window.pages.items():
            ref_dt = (
                _effective_receipt_clock(fid, now_dt, close_by_fid)
                if now_dt is not None
                else None
            )
            for market, page in pages.items():
                bookmakers = {
                    quote.bookmaker
                    for quote in page.prices
                    if quote.bookmaker.startswith(f"srct:{market}:")
                }
                sources[fid].update(bookmakers)
                if "srct:1x2:177" in bookmakers and ref_dt is not None:
                    receipt_age_s[fid] = max(
                        0.0, (ref_dt - page.received).total_seconds()
                    )
        for fid, face in window.faces.items():
            if face.menu.market("had") is not None:
                sources[fid].add("sporttery")
    if receipts is not None and now_dt is not None:
        _merge_decision_receipts(
            sources,
            receipt_age_s,
            snap_obs_dt,
            receipts,
            now_dt,
            close_by_fid=close_by_fid,
        )
    if now_dt is not None:
        for (fid, src), obs_dt in snap_obs_dt.items():
            if src == "srct:1x2:177" and src in sources[fid]:
                ref_dt = _effective_receipt_clock(fid, now_dt, close_by_fid)
                receipt_age_s.setdefault(
                    fid, max(0.0, (ref_dt - obs_dt).total_seconds())
                )
    return sources, linked, receipt_age_s


def _anchor_matrix_status(
    *, has_linked: bool, total_cid177: int, total_stale: int, max_age_s: int
) -> tuple[str, str | None]:
    if has_linked and total_cid177 == 0:
        return "degraded", "cid177_no_complete_quotes"
    if total_cid177 > 0 and total_stale == total_cid177:
        return (
            "degraded",
            f"cid177_quotes_stale ({total_stale}/{total_cid177} >{max_age_s}s)",
        )
    return "ok", None


def anchor_coverage_matrix_detailed(  # noqa: C901
    conn: sqlite3.Connection,
    *,
    weekly_axes: list[dict[str, Any]],
    now: datetime | None = None,
    days: int = 3,
) -> dict[str, Any]:
    """Build per-competition sharp anchor coverage with explicit staleness metrics."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    checked_at = current.isoformat()
    columns = anchor_book_columns()
    max_age_s = int(decision_supply.MAX_QUOTE_AGE.total_seconds())
    if not (table_exists(conn, "fixtures") and table_exists(conn, "competitions")):
        return {
            "status": "degraded",
            "degraded_reason": "fixtures_table_missing",
            "checked_at": checked_at,
            "evaluation_mode": "latest_due_cut_and_receipt",
            "max_quote_age_seconds": max_age_s,
            "cid177_fresh_n": 0,
            "cid177_stale_n": 0,
            "book_columns": columns,
            "weekly_axes": weekly_axes,
            "competitions": [],
        }

    start_iso = (current - timedelta(days=1)).isoformat(timespec="seconds")
    end_iso = (current + timedelta(days=days)).isoformat(timespec="seconds")
    fixtures_rows = conn.execute(
        """
        SELECT f.id, f.kickoff_utc, c.name AS competition
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        WHERE f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        """,
        (start_iso, end_iso),
    ).fetchall()
    if not fixtures_rows:
        return {
            "status": "degraded",
            "degraded_reason": "no_fixtures_in_window",
            "checked_at": checked_at,
            "evaluation_mode": "latest_due_cut_and_receipt",
            "max_quote_age_seconds": max_age_s,
            "cid177_fresh_n": 0,
            "cid177_stale_n": 0,
            "book_columns": columns,
            "weekly_axes": weekly_axes,
            "competitions": [],
        }

    fids = {int(f["id"]) for f in fixtures_rows}
    current_iso = current.isoformat()
    close_by_fid = {
        int(f["id"]): close_dt
        for f in fixtures_rows
        if (
            close_dt := _fixture_close_utc(
                conn, int(f["id"]), f["kickoff_utc"], current_iso
            )
        )
        is not None
    }
    has_obs = table_exists(conn, "quote_observations")
    window = decision_window.read_window(conn, fids, current) if has_obs else None
    receipts = (
        decision_supply.latest_receipts_asof(conn, fids, current)
        if has_obs and window is not None
        else None
    )
    sources_by_fixture, linked_sids, receipt_age_s = _window_anchor_sources(
        conn,
        start_iso,
        end_iso,
        current.isoformat(),
        window,
        receipts=receipts,
        now_dt=current,
        close_by_fid=close_by_fid,
    )

    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "n": 0,
            "linked": 0,
            "cid177": 0,
            "cid177_stale": 0,
            "cid47": 0,
            "propline": 0,
            "jc": 0,
            "ages": [],
        }
    )
    total_cid177 = 0
    total_stale = 0
    for row in fixtures_rows:
        fid = int(row["id"])
        comp = str(row["competition"] or "未知")
        bucket = grouped[comp]
        bucket["n"] += 1
        srcs = sources_by_fixture.get(fid, set())
        if fid in linked_sids:
            bucket["linked"] += 1
        if fid in linked_sids and "srct:1x2:177" in srcs:
            bucket["cid177"] += 1
            total_cid177 += 1
            age = receipt_age_s.get(fid)
            if age is not None:
                bucket["ages"].append(age)
                if age > max_age_s:
                    bucket["cid177_stale"] += 1
                    total_stale += 1
        if fid in linked_sids and "srct:ah:47" in srcs:
            bucket["cid47"] += 1
        if "propline:pinnacle" in srcs:
            bucket["propline"] += 1
        if "sporttery" in srcs:
            bucket["jc"] += 1

    competitions = [
        {
            "competition": comp,
            "fixtures_n": counts["n"],
            "identity_linked_n": counts["linked"],
            "cid177_quoted_n": counts["cid177"],
            "cid177_pct": _pct(counts["cid177"], counts["n"]),
            "cid177_stale_n": counts["cid177_stale"],
            "cid177_stale_pct": _pct(counts["cid177_stale"], counts["cid177"]),
            "latest_receipt_age_s": round(max(counts["ages"]), 1)
            if counts["ages"]
            else None,
            "cid47_pct": _pct(counts["cid47"], counts["n"]),
            "propline_pct": _pct(counts["propline"], counts["n"]),
            "jc_pct": _pct(counts["jc"], counts["n"]),
        }
        for comp, counts in sorted(grouped.items(), key=lambda kv: (-kv[1]["n"], kv[0]))
    ]
    status_str, reason = _anchor_matrix_status(
        has_linked=bool(linked_sids),
        total_cid177=total_cid177,
        total_stale=total_stale,
        max_age_s=max_age_s,
    )
    return {
        "status": status_str,
        "degraded_reason": reason,
        "checked_at": checked_at,
        "evaluation_mode": "latest_due_cut_and_receipt",
        "max_quote_age_seconds": max_age_s,
        "cid177_fresh_n": total_cid177 - total_stale,
        "cid177_stale_n": total_stale,
        "book_columns": columns,
        "weekly_axes": weekly_axes,
        "competitions": competitions,
    }


def anchor_coverage_matrix(
    conn: sqlite3.Connection,
    *,
    weekly_axes: list[dict[str, Any]],
    now: datetime | None = None,
    days: int = 3,
) -> dict[str, Any]:
    """OpenAPI-compatible anchor coverage matrix with explicit staleness reason."""
    detail = anchor_coverage_matrix_detailed(
        conn, weekly_axes=weekly_axes, now=now, days=days
    )
    row_keys = (
        "competition",
        "fixtures_n",
        "identity_linked_n",
        "cid177_quoted_n",
        "cid177_pct",
        "cid47_pct",
        "propline_pct",
        "jc_pct",
    )
    return {
        "status": detail["status"],
        "degraded_reason": detail["degraded_reason"],
        "checked_at": detail["checked_at"],
        "book_columns": detail["book_columns"],
        "weekly_axes": detail["weekly_axes"],
        "competitions": [
            {k: row[k] for k in row_keys} for row in detail["competitions"]
        ],
    }


def identity_ledger_window(
    store: CorpusStore, *, now: datetime | None = None, days: int = 14
) -> dict[str, Any]:
    """Read 14-day identity daily ledger grid and 7-day closure window."""
    current = now or datetime.now(UTC)
    through_day = identity_ledger.previous_day(current)
    closure = identity_ledger.closure_window(store.root, through_day)
    anchor_date = datetime.fromisoformat(through_day).date()
    ledger_days: list[dict[str, Any]] = []
    present_count = 0
    for offset in range(days - 1, -1, -1):
        day_str = (anchor_date - timedelta(days=offset)).isoformat()
        evidence = identity_ledger.read_ledger(store.root, day_str)
        if evidence is None:
            ledger_days.append(
                {
                    "day": day_str,
                    "present": False,
                    "green": False,
                    "problems": ["ledger_missing"],
                    "gates": {},
                }
            )
            continue
        present_count += 1
        problems = identity_ledger.ledger_problems(evidence)
        raw_gates = evidence.get("gates")
        gates: dict[str, int | None] = {}
        if isinstance(raw_gates, dict):
            for key in identity_ledger.REQUIRED_GATES:
                val = raw_gates.get(key)
                gates[key] = (
                    int(val)
                    if isinstance(val, int) and not isinstance(val, bool)
                    else None
                )
        ledger_days.append(
            {
                "day": day_str,
                "present": True,
                "green": len(problems) == 0,
                "problems": problems,
                "gates": gates,
            }
        )

    return {
        "status": "degraded" if present_count == 0 else "ok",
        "degraded_reason": "identity_ledgers_missing" if present_count == 0 else None,
        "through_day": through_day,
        "consecutive_green": int(closure["consecutive_green"]),
        "target_days": identity_ledger.CLOSURE_DAYS,
        "weekend_covered": bool(closure["weekend_covered"]),
        "closure_ready": bool(closure["closure_ready"]),
        "recompute_consistent": (
            bool(closure["recompute"]["consistent"])
            if closure["recompute"] is not None
            else None
        ),
        "cutover_status": str(closure["cutover_recompute"]["status"]),
        "days": ledger_days,
    }


def dispatch_test_alert(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send (or dry-run) a dual-channel ops self-test alert outside DB write tx."""
    if dry_run:
        smtp_configured = bool(settings.alert_smtp_host and settings.alert_smtp_to)
        return {
            "fingerprint": "ops_self_test",
            "dry_run": True,
            "macos_delivery": (
                "dry_run" if settings.alert_macos_enabled else "skipped_disabled"
            ),
            "email_delivery": "dry_run" if smtp_configured else "skipped_unconfigured",
            "recorded_at": utc_now_iso(),
        }
    event = ops_alerts.emit_alert(
        settings,
        fingerprint="ops_self_test",
        title="GoalX 哨兵告警连通性自检",
        body="Web 哨兵台触发的双通道自检通知。",
        severity="info",
        conn=conn,
        detail={"trigger": "web_ops"},
    )
    return {
        "fingerprint": event.fingerprint,
        "dry_run": False,
        "macos_delivery": event.macos_delivery,
        "email_delivery": event.email_delivery,
        "recorded_at": utc_now_iso(),
    }
