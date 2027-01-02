"""
常开单机双通道运维告警哨兵（W0-2，裁决 D-1，规则 R1）。

检测四类静默故障信号：
1. ``build_publications`` 任意核心数据集连续失败 ≥3 次；
2. 源T 夜班摘要缺失或未在窗口内收口（>36h 未见收口摘要）；
3. 当日在售场次尖锐锚覆盖率低于阈值（未传入时保持 ``unknown``，不误发恢复）；
4. ``CorpusStore`` 所在磁盘可用空间低于安全水位（默认 25 GiB）。

双通道并行投递（短超时隔离，外部失败绝不阻塞巡检或本地告警账）：
- macOS 原生系统通知：``/usr/bin/osascript`` 通过 ``on run argv`` 传参，零字符串插值；
- SMTP 电子邮件：仅从 ``Settings`` / 环境变量读取凭据，独立 ``<=5s`` 超时。

按故障指纹冷却去重；仅当某指纹**被明确评估为健康**（而非未测量/报错）时，
才发出一次 ``recovery`` 恢复确认。
"""

from __future__ import annotations

import json
import shutil
import smtplib
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import (
    atomic,
    connect,
    connect_catalog,
    table_exists,
    utc_now_iso,
)

CONSECUTIVE_FAILURE_THRESHOLD = 3
_REAL_SUBPROCESS_RUN = subprocess.run
NIGHT_SUMMARY_MAX_AGE_HOURS = 36.0
_SMTP_SSL_PORT = 465
_SMTP_STARTTLS_PORT = 587
_OSASCRIPT_BIN = "/usr/bin/osascript"
_OSASCRIPT_PROGRAM = (
    "on run argv\n"
    "display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)


@dataclass(frozen=True)
class HealthFinding:
    """一条活跃故障检测结论。"""

    fingerprint: str
    severity: str  # critical | warning
    title: str
    body: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DispatchedAlert:
    """一条实际触发投递（或 dry-run 计划）的告警/恢复事件。"""

    fingerprint: str
    kind: str  # alert | recovery
    severity: str
    title: str
    body: str
    macos_delivery: str
    email_delivery: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OpsAlertReport:
    """一次巡检告警运行的完整摘要。"""

    checked_at: str
    findings: list[HealthFinding]
    dispatched: list[DispatchedAlert]
    suppressed_cooldown: list[str]
    dry_run: bool


def _parse_iso_utc(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _consecutive_publication_failures(
    conn: sqlite3.Connection,
) -> tuple[list[HealthFinding], set[str]]:
    if not table_exists(conn, "build_publications"):
        return [], set()
    datasets = [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT dataset FROM build_publications ORDER BY dataset"
        ).fetchall()
    ]
    findings: list[HealthFinding] = []
    evaluated: set[str] = set()
    for dataset in datasets:
        fp = f"dataset_failures:{dataset}"
        evaluated.add(fp)
        rows = conn.execute(
            """
            SELECT status, ran_at, note FROM build_publications
            WHERE dataset = ?
            ORDER BY ran_at DESC, id DESC
            LIMIT ?
            """,
            (dataset, CONSECUTIVE_FAILURE_THRESHOLD),
        ).fetchall()
        if len(rows) >= CONSECUTIVE_FAILURE_THRESHOLD and all(
            str(r["status"]) == "failed" for r in rows
        ):
            latest_note = str(rows[0]["note"] or "")
            findings.append(
                HealthFinding(
                    fingerprint=fp,
                    severity="critical",
                    title=f"GoalX 构建连续失败: {dataset}",
                    body=(
                        f"{dataset} 已连续失败 {len(rows)} 次；"
                        f"最近一次 ({rows[0]['ran_at']}): {latest_note[:160]}"
                    ),
                    detail={"dataset": dataset, "consecutive_failures": len(rows)},
                )
            )
    return findings, evaluated


def _night_summary_finding(
    store: CorpusStore, *, now: datetime, max_age_hours: float
) -> tuple[HealthFinding | None, bool]:
    """只读检查夜班摘要（不触发 checkpoint 建表 DDL）；返回 (故障, 是否完成评估)。"""
    summaries = store.night_summaries_if_present(limit=1)
    if not summaries:
        return None, False
    latest = summaries[0]
    ended_at = str(latest.get("ended_at") or "")
    ended_dt = _parse_iso_utc(ended_at)
    if ended_dt is None:
        return (
            HealthFinding(
                fingerprint="srct_night_unclosed",
                severity="warning",
                title="GoalX 夜班摘要时间戳异常",
                body=f"最近夜班摘要 ended_at={ended_at!r} 不可解析",
                detail={"ended_at": ended_at},
            ),
            True,
        )
    age_hours = (now - ended_dt).total_seconds() / 3600.0
    if age_hours > max_age_hours:
        return (
            HealthFinding(
                fingerprint="srct_night_unclosed",
                severity="warning",
                title="GoalX 夜班未按窗收口",
                body=(
                    f"距上次夜班收口 ({ended_at}) 已 {age_hours:.1f}h "
                    f"(阈值 {max_age_hours:.0f}h)"
                ),
                detail={"ended_at": ended_at, "age_hours": round(age_hours, 2)},
            ),
            True,
        )
    return None, True


def _disk_free_finding(
    corpus_root: Path, *, min_free_gib: float
) -> tuple[HealthFinding | None, bool]:
    probe = corpus_root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free_gib = shutil.disk_usage(probe).free / float(1024**3)
    except OSError:
        return None, False
    if free_gib < min_free_gib:
        return (
            HealthFinding(
                fingerprint="corpus_disk_low",
                severity="critical",
                title="GoalX 语料盘可用空间不足",
                body=(
                    f"{probe} 可用空间仅 {free_gib:.1f} GiB，"
                    f"低于水位 {min_free_gib:.1f} GiB"
                ),
                detail={"path": str(probe), "free_gib": round(free_gib, 2)},
            ),
            True,
        )
    return None, True


def _evaluate_health_with_coverage(
    conn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    now: datetime,
    anchor_coverage: float | None,
) -> tuple[list[HealthFinding], set[str]]:
    findings, evaluated = _consecutive_publication_failures(conn)
    night_finding, night_eval = _night_summary_finding(
        store, now=now, max_age_hours=NIGHT_SUMMARY_MAX_AGE_HOURS
    )
    if night_eval:
        evaluated.add("srct_night_unclosed")
        if night_finding is not None:
            findings.append(night_finding)
    if anchor_coverage is not None:
        evaluated.add("sharp_anchor_coverage_low")
        if anchor_coverage < settings.alert_min_anchor_coverage:
            findings.append(
                HealthFinding(
                    fingerprint="sharp_anchor_coverage_low",
                    severity="critical",
                    title="GoalX 尖锐锚覆盖率跌破阈值",
                    body=(
                        f"当日在售尖锐锚覆盖率 {anchor_coverage:.3f} < "
                        f"阈值 {settings.alert_min_anchor_coverage:.3f}"
                    ),
                    detail={
                        "anchor_coverage": anchor_coverage,
                        "threshold": settings.alert_min_anchor_coverage,
                    },
                )
            )
    disk_finding, disk_eval = _disk_free_finding(
        store.root, min_free_gib=settings.alert_min_free_disk_gib
    )
    if disk_eval:
        evaluated.add("corpus_disk_low")
        if disk_finding is not None:
            findings.append(disk_finding)
    return findings, evaluated


def evaluate_health(
    conn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    now: datetime | None = None,
    anchor_coverage: float | None = None,
) -> list[HealthFinding]:
    """只读执行四类常开单机健康检查，返回活跃故障列表。"""
    findings, _evaluated = _evaluate_health_with_coverage(
        conn,
        store,
        settings,
        now=now or datetime.now(UTC),
        anchor_coverage=anchor_coverage,
    )
    return findings


def _send_macos_notification(
    title: str,
    body: str,
    *,
    enabled: bool,
    runner: Callable[..., Any] | None = None,
) -> str:
    """经 argv 数组调用 osascript（零脚本插值，防注入）；失败降级不抛。"""
    if not enabled:
        return "skipped_disabled"
    eff_runner = subprocess.run if runner is None else runner
    if sys.platform != "darwin" and eff_runner is _REAL_SUBPROCESS_RUN:
        return "skipped_unsupported_platform"
    try:
        proc = eff_runner(
            [_OSASCRIPT_BIN, "-e", _OSASCRIPT_PROGRAM, title, body],
            timeout=3.0,
            check=False,
            capture_output=True,
        )
        return "sent" if getattr(proc, "returncode", 1) == 0 else "skipped_or_failed"
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("macOS 系统通知发送降级: {}", exc)
        return "skipped_or_failed"


def _sanitize_header(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _send_smtp_email(
    settings: Settings,
    title: str,
    body: str,
    *,
    smtp_ssl_factory: Callable[..., Any] = smtplib.SMTP_SSL,
    smtp_factory: Callable[..., Any] = smtplib.SMTP,
) -> str:
    """独立短超时 SMTP 发送；未配置或失败一律优雅降级不阻塞主巡检。"""
    if not settings.alert_smtp_host or not settings.alert_smtp_to:
        return "skipped_unconfigured"
    timeout = min(max(float(settings.alert_smtp_timeout_seconds), 0.5), 5.0)
    try:
        msg = EmailMessage()
        msg["Subject"] = _sanitize_header(title)
        msg["From"] = (
            settings.alert_smtp_from or settings.alert_smtp_user or "goalx@local"
        )
        msg["To"] = settings.alert_smtp_to
        msg.set_content(body)
        if settings.alert_smtp_port == _SMTP_SSL_PORT:
            with smtp_ssl_factory(
                settings.alert_smtp_host, settings.alert_smtp_port, timeout=timeout
            ) as client:
                if settings.alert_smtp_user:
                    client.login(settings.alert_smtp_user, settings.alert_smtp_password)
                client.send_message(msg)
        else:
            with smtp_factory(
                settings.alert_smtp_host, settings.alert_smtp_port, timeout=timeout
            ) as client:
                client.ehlo()
                if settings.alert_smtp_port == _SMTP_STARTTLS_PORT:
                    client.starttls()
                    client.ehlo()
                if settings.alert_smtp_user:
                    client.login(settings.alert_smtp_user, settings.alert_smtp_password)
                client.send_message(msg)
        return "sent"
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        logger.warning("SMTP 邮件告警发送降级: {}", exc)
        return "skipped_or_failed"


def _latest_events_by_fingerprint(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    if not table_exists(conn, "ops_alert_events"):
        return {}
    rows = conn.execute(
        """
        SELECT e.* FROM ops_alert_events e
        JOIN (
            SELECT fingerprint, MAX(id) AS max_id
            FROM ops_alert_events GROUP BY fingerprint
        ) latest ON latest.max_id = e.id
        """
    ).fetchall()
    return {str(row["fingerprint"]): row for row in rows}


def _persist_alerts(
    conn: sqlite3.Connection, events: Sequence[DispatchedAlert], *, recorded_at: str
) -> None:
    if not events or not table_exists(conn, "ops_alert_events"):
        return
    with atomic(conn):
        for ev in events:
            conn.execute(
                """
                INSERT INTO ops_alert_events
                    (fingerprint, kind, severity, title, body,
                     macos_delivery, email_delivery, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.fingerprint,
                    ev.kind,
                    ev.severity,
                    ev.title,
                    ev.body,
                    ev.macos_delivery,
                    ev.email_delivery,
                    json.dumps(ev.detail, ensure_ascii=False, sort_keys=True),
                    recorded_at,
                ),
            )


def _in_cooldown(prev: sqlite3.Row, *, current: datetime, cooldown: timedelta) -> bool:
    if str(prev["kind"]) != "alert":
        return False
    # 双通道均未送达时不拉满 4h 冷却，允许下一拍尽快重试
    if str(prev["macos_delivery"]) != "sent" and str(prev["email_delivery"]) != "sent":
        return False
    prev_dt = _parse_iso_utc(str(prev["created_at"]))
    return prev_dt is not None and (current - prev_dt) < cooldown


def emit_alert(
    settings: Settings,
    *,
    fingerprint: str,
    title: str,
    body: str,
    severity: str = "critical",
    conn: sqlite3.Connection | None = None,
    detail: dict[str, Any] | None = None,
) -> DispatchedAlert:
    """Dispatch a single event-triggered dual-channel alert (outside DB tx)."""
    macos_status = _send_macos_notification(
        title, body, enabled=settings.alert_macos_enabled
    )
    email_status = _send_smtp_email(settings, title, body)
    event = DispatchedAlert(
        fingerprint=fingerprint,
        kind="alert",
        severity=severity,
        title=title,
        body=body,
        macos_delivery=macos_status,
        email_delivery=email_status,
        detail=detail or {},
    )
    if conn is not None:
        _persist_alerts(conn, [event], recorded_at=utc_now_iso())
    return event


def _open_writable_alert_conn(
    conn: sqlite3.Connection,
) -> tuple[sqlite3.Connection | None, bool]:
    """Return ``(writable_conn, should_close)`` for ``ops_alert_events`` persistence."""
    db_files = {
        str(row[1]): str(row[2] or "")
        for row in conn.execute("PRAGMA database_list").fetchall()
    }
    catalog_file = db_files.get("catalog")
    if catalog_file and Path(catalog_file).is_file():
        return connect_catalog(catalog_file), True
    query_only = int(conn.execute("PRAGMA query_only").fetchone()[0])
    if query_only == 0:
        return conn, False
    main_file = db_files.get("main", "")
    if main_file and Path(main_file).is_file():
        return connect(main_file), True
    return None, False


def _has_alert_fingerprint(conn: sqlite3.Connection, fingerprint: str) -> bool:
    if not table_exists(conn, "ops_alert_events"):
        return False
    row = conn.execute(
        "SELECT 1 FROM ops_alert_events WHERE fingerprint = ? LIMIT 1",
        (fingerprint,),
    ).fetchone()
    return row is not None


def record_srct_outage_propline_alert(
    conn: sqlite3.Connection,
    *,
    fixture_id: int,
    business_date: str | None,
    match_code: str | None,
    recorded_at: str,
) -> bool:
    """
    Record an idempotent per-(business_date, fixture_id) Source T outage alert row.

    Safe to call from read-only GET connections (opens a short writable catalog/main
    connection only on first sighting; zero external I/O inside any DB transaction).
    """
    bdate = business_date or recorded_at[:10]
    code_label = match_code or f"fixture-{fixture_id}"
    fp = f"srct_outage_propline:{bdate}:{fixture_id}"
    if not table_exists(conn, "ops_alert_events") or _has_alert_fingerprint(conn, fp):
        return False
    writer, should_close = _open_writable_alert_conn(conn)
    if writer is None:
        return False
    inserted = False
    try:
        if table_exists(writer, "ops_alert_events"):
            with atomic(writer):
                if not _has_alert_fingerprint(writer, fp):
                    detail = {
                        "fixture_id": fixture_id,
                        "business_date": bdate,
                        "match_code": code_label,
                        "reference_source": "propline:pinnacle",
                    }
                    body = (
                        f"场次 {fixture_id} ({code_label}) 源T报价缺失或超龄，"
                        "已切换双侧核签 propline:pinnacle 灰阶参考"
                        "（主估值保持 Unpriced）。"
                    )
                    writer.execute(
                        """
                        INSERT INTO ops_alert_events
                            (fingerprint, kind, severity, title, body,
                             macos_delivery, email_delivery, detail, created_at)
                        VALUES (?, 'alert', 'warning', ?, ?,
                                'ledger_only', 'ledger_only', ?, ?)
                        """,
                        (
                            fp,
                            f"源T断流灰阶容灾激活: {bdate} {code_label}",
                            body,
                            json.dumps(detail, ensure_ascii=False, sort_keys=True),
                            recorded_at,
                        ),
                    )
                    inserted = True
    except sqlite3.Error as exc:
        logger.warning("srct outage alert ledger write skipped: {}", exc)
        return False
    finally:
        if should_close:
            writer.close()
    return inserted


@dataclass(frozen=True)
class FastlaneAdmittedCandidate:
    """One pre-SaleStop fastlane ``admitted=True`` positive-EV alert input."""

    fixture_id: int
    match_label: str
    market: str
    selection: str
    odds: float
    walk_away_floor: float
    ev_lower: float
    ttl_seconds: int
    goal_line: float | None = None


def notify_fastlane_admitted_candidates(
    conn: sqlite3.Connection,
    settings: Settings,
    candidates: Sequence[FastlaneAdmittedCandidate],
    *,
    now: datetime | None = None,
    cooldown_seconds: int | None = None,
    macos_runner: Callable[..., Any] | None = None,
) -> list[DispatchedAlert]:
    """Send cooldown-deduped macOS desktop notifications for admitted +EV hits."""
    if not candidates:
        return []
    current = now or datetime.now(UTC)
    checked_at = current.isoformat(timespec="seconds") if now else utc_now_iso()
    eff_cooldown = timedelta(
        seconds=(
            cooldown_seconds
            if cooldown_seconds is not None
            else settings.alert_cooldown_seconds
        )
    )
    latest_by_fp = _latest_events_by_fingerprint(conn)
    pending: list[tuple[str, str, str, dict[str, Any]]] = []
    for cand in candidates:
        line_str = f"{cand.goal_line:g}" if cand.goal_line is not None else "none"
        fp = (
            f"fastlane_admitted:{cand.fixture_id}:{cand.market}:"
            f"{cand.selection}:{line_str}"
        )
        prev = latest_by_fp.get(fp)
        if prev is not None and _in_cooldown(
            prev, current=current, cooldown=eff_cooldown
        ):
            continue
        ttl_mins = max(0, round(cand.ttl_seconds / 60))
        title = f"GoalX +EV 准入: {cand.match_label}"
        body = (
            f"{cand.market.upper()} {cand.selection} @{cand.odds:.2f} | "
            f"EV_lower {cand.ev_lower * 100:+.1f}% | "
            f"低于 @{cand.walk_away_floor:.2f} 停打 | TTL {ttl_mins}m"
        )
        pending.append(
            (
                fp,
                title,
                body,
                {
                    "fixture_id": cand.fixture_id,
                    "market": cand.market,
                    "selection": cand.selection,
                    "goal_line": cand.goal_line,
                    "odds": round(cand.odds, 4),
                    "walk_away_floor": round(cand.walk_away_floor, 4),
                    "ev_lower": round(cand.ev_lower, 6),
                    "ttl_seconds": cand.ttl_seconds,
                },
            )
        )
    if not pending:
        return []
    # Dispatch external macOS notification strictly outside SQLite write transactions.
    dispatched: list[DispatchedAlert] = []
    for fp, title, body, detail in pending:
        macos_status = _send_macos_notification(
            title,
            body,
            enabled=settings.alert_macos_enabled,
            runner=macos_runner,
        )
        dispatched.append(
            DispatchedAlert(
                fingerprint=fp,
                kind="alert",
                severity="info",
                title=title,
                body=body,
                macos_delivery=macos_status,
                email_delivery="skipped",
                detail=detail,
            )
        )
    _persist_alerts(conn, dispatched, recorded_at=checked_at)
    return dispatched


def run_ops_alert_check(  # noqa: PLR0913 - 测试接缝显式注入
    conn: sqlite3.Connection,
    store: CorpusStore,
    settings: Settings,
    *,
    now: datetime | None = None,
    anchor_coverage: float | None = None,
    dry_run: bool = False,
    macos_runner: Callable[..., Any] | None = None,
    smtp_ssl_factory: Callable[..., Any] = smtplib.SMTP_SSL,
    smtp_factory: Callable[..., Any] = smtplib.SMTP,
) -> OpsAlertReport:
    """
    执行健康巡检、冷却去重、恢复检测、双通道投递与短事务落账。

    所有外部 I/O（osascript / SMTP）严格在 SQLite 写事务外执行。
    """
    current = now or datetime.now(UTC)
    checked_at = current.isoformat(timespec="seconds") if now else utc_now_iso()
    findings, evaluated_fps = _evaluate_health_with_coverage(
        conn, store, settings, now=current, anchor_coverage=anchor_coverage
    )
    latest_by_fp = _latest_events_by_fingerprint(conn)
    active_fps = {f.fingerprint for f in findings}
    cooldown = timedelta(seconds=settings.alert_cooldown_seconds)
    suppressed: list[str] = []
    pending: list[tuple[str, str, str, str, str, dict[str, Any]]] = []

    for finding in findings:
        prev = latest_by_fp.get(finding.fingerprint)
        if prev is not None and _in_cooldown(prev, current=current, cooldown=cooldown):
            suppressed.append(finding.fingerprint)
            continue
        pending.append(
            (
                finding.fingerprint,
                "alert",
                finding.severity,
                finding.title,
                finding.body,
                finding.detail,
            )
        )

    for fp, prev in sorted(latest_by_fp.items()):
        # 仅当该指纹被明确评估为健康时才发恢复通知（未评估/报错不误发恢复）
        if (
            fp in evaluated_fps
            and fp not in active_fps
            and str(prev["kind"]) == "alert"
        ):
            pending.append(
                (
                    fp,
                    "recovery",
                    "info",
                    f"GoalX 告警已恢复: {fp}",
                    f"故障指纹 {fp} 已解除。",
                    {"recovered_from": str(prev["created_at"])},
                )
            )

    dispatched: list[DispatchedAlert] = []
    for fp, kind, severity, title, body, detail in pending:
        if dry_run:
            macos_status, email_status = "dry_run", "dry_run"
        else:
            macos_status = _send_macos_notification(
                title,
                body,
                enabled=settings.alert_macos_enabled,
                runner=macos_runner,
            )
            email_status = _send_smtp_email(
                settings,
                title,
                body,
                smtp_ssl_factory=smtp_ssl_factory,
                smtp_factory=smtp_factory,
            )
        dispatched.append(
            DispatchedAlert(
                fingerprint=fp,
                kind=kind,
                severity=severity,
                title=title,
                body=body,
                macos_delivery=macos_status,
                email_delivery=email_status,
                detail=detail,
            )
        )

    if not dry_run:
        _persist_alerts(conn, dispatched, recorded_at=checked_at)
    return OpsAlertReport(
        checked_at=checked_at,
        findings=findings,
        dispatched=dispatched,
        suppressed_cooldown=suppressed,
        dry_run=dry_run,
    )
