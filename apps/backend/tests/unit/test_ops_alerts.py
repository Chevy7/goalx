"""常开单机双通道运维告警单元测试（W0-2 裁决 D-1 / 规则 R1）。"""

from __future__ import annotations

import smtplib
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from goalx_backend.config import Settings
from goalx_backend.data import ops_alerts, publications
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, migrate


def _setup(
    tmp_path: Path, **settings_kwargs: Any
) -> tuple[sqlite3.Connection, CorpusStore, Settings]:
    settings_kwargs.setdefault("alert_min_free_disk_gib", 0.0)  # 默认不因测试机磁盘误报
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        **settings_kwargs,
    )
    conn = connect(settings.db_path)
    migrate(conn)
    store = CorpusStore(settings.corpus_root)
    store.ensure_tree()
    return conn, store, settings


def test_ops_alert_consecutive_failures_cooldown_and_recovery(tmp_path: Path) -> None:
    conn, store, settings = _setup(
        tmp_path,
        alert_smtp_host="smtp.example.test",
        alert_smtp_to="ops@example.test",
        alert_smtp_from="bot@example.test",
        alert_cooldown_seconds=14400,
    )
    t0 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    for i in range(3):
        publications.record_publication(
            conn,
            "srct_silver_remat",
            status=publications.STATUS_FAILED,
            note=f'boom "quote" #{i}',
            ran_at=(t0 - timedelta(minutes=30 * (3 - i))).isoformat(),
        )
    conn.commit()

    calls: list[list[str]] = []
    sent_emails: list[Any] = []

    def fake_osascript(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            assert timeout <= 5.0

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def send_message(self, msg: Any) -> None:
            sent_emails.append(msg)

    report = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0,
        anchor_coverage=0.10,
        macos_runner=fake_osascript,
        smtp_ssl_factory=FakeSMTP,
    )
    fps = {d.fingerprint for d in report.dispatched}
    assert fps == {"dataset_failures:srct_silver_remat", "sharp_anchor_coverage_low"}
    assert all(
        d.macos_delivery == "sent" and d.email_delivery == "sent"
        for d in report.dispatched
    )
    # 安全检查：标题和正文通过 argv 数组传入（on run argv），绝不插值进 AppleScript
    assert all("on run argv" in cmd[2] for cmd in calls)
    assert any('boom "quote" #2' in cmd[4] for cmd in calls)
    assert len(sent_emails) == 2

    # 冷却窗内再次巡检：同指纹被抑制，零重复投递
    calls.clear()
    sent_emails.clear()
    suppressed = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0 + timedelta(minutes=30),
        anchor_coverage=0.10,
        macos_runner=fake_osascript,
        smtp_ssl_factory=FakeSMTP,
    )
    assert suppressed.dispatched == []
    assert set(suppressed.suppressed_cooldown) == fps
    assert calls == []
    assert sent_emails == []

    # 故障解除：发出一次 recovery 恢复通知
    publications.record_publication(
        conn,
        "srct_silver_remat",
        status=publications.STATUS_BUILT,
        note="ok",
        ran_at=(t0 + timedelta(hours=1)).isoformat(),
    )
    conn.commit()
    recovered = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0 + timedelta(hours=1, minutes=5),
        anchor_coverage=0.95,
        macos_runner=fake_osascript,
        smtp_ssl_factory=FakeSMTP,
    )
    assert {d.kind for d in recovered.dispatched} == {"recovery"}
    assert {d.fingerprint for d in recovered.dispatched} == fps
    store.close()
    conn.close()


def test_ops_alert_smtp_failure_isolated_from_macos(tmp_path: Path) -> None:
    """规则 R1 相邻边界 C：SMTP 未配或超时失败绝不阻塞本地通知与落账。"""
    conn, store, settings_unconf = _setup(tmp_path, alert_min_free_disk_gib=1e9)
    t0 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    report1 = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings_unconf,
        now=t0,
        macos_runner=lambda _cmd, **_kw: SimpleNamespace(returncode=0),
    )
    assert len(report1.dispatched) == 1
    assert report1.dispatched[0].macos_delivery == "sent"
    assert report1.dispatched[0].email_delivery == "skipped_unconfigured"

    settings_timeout = settings_unconf.model_copy(
        update={
            "alert_smtp_host": "smtp.broken.test",
            "alert_smtp_to": "ops@example.test",
        }
    )

    def raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise smtplib.SMTPConnectError(421, "timeout")

    report2 = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings_timeout,
        now=t0 + timedelta(days=1),
        macos_runner=lambda _cmd, **_kw: SimpleNamespace(returncode=0),
        smtp_ssl_factory=raise_timeout,
    )
    assert len(report2.dispatched) == 1
    assert report2.dispatched[0].macos_delivery == "sent"
    assert report2.dispatched[0].email_delivery == "skipped_or_failed"
    store.close()
    conn.close()


def test_ops_alert_night_summary_stale(tmp_path: Path) -> None:
    conn, store, settings = _setup(tmp_path)
    store.record_night_summary(
        {
            "night_date": "2026-12-20",
            "started_at": "2026-12-20T17:00:00+00:00",
            "ended_at": "2026-12-20T19:00:00+00:00",
            "stop_reason": "done",
            "dates_attempted": 1,
            "dates_done": 1,
            "dates_not_found": 0,
            "pending_before": 1,
            "pending_after": 0,
            "requests": 5,
            "raw_new": 5,
            "parsed_ok": 5,
            "bronze_repaired": 0,
            "xg_matches": 1,
            "parse_failed_count": 0,
            "failed_count": 0,
            "failed_json": "{}",
            "budget_cap": 1000,
        }
    )
    findings = ops_alerts.evaluate_health(
        conn, store, settings, now=datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    )
    assert {f.fingerprint for f in findings} == {"srct_night_unclosed"}
    store.close()
    conn.close()


def test_ops_alert_unmeasured_does_not_emit_false_recovery_and_bad_header_isolated(
    tmp_path: Path,
) -> None:
    """回归：未传 anchor_coverage/disk_usage OSError 不误发恢复；恶意 SMTP 头不崩。"""
    conn, store, settings = _setup(
        tmp_path,
        alert_smtp_host="smtp.example.test",
        alert_smtp_to="ops@example.test",
        alert_smtp_from="bad\r\nheader@example.test",
    )
    t0 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    first = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0,
        anchor_coverage=0.05,
        macos_runner=lambda _cmd, **_kw: SimpleNamespace(returncode=0),
    )
    assert len(first.dispatched) == 1
    assert first.dispatched[0].macos_delivery == "sent"
    assert first.dispatched[0].email_delivery == "skipped_or_failed"

    # 未传入 anchor_coverage（None）→ 未评估，绝不发 recovery
    unmeasured = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0 + timedelta(minutes=10),
        anchor_coverage=None,
        macos_runner=lambda _cmd, **_kw: SimpleNamespace(returncode=0),
    )
    assert unmeasured.dispatched == []

    # 明确传入健康值 → 发出一次 recovery
    healthy = ops_alerts.run_ops_alert_check(
        conn,
        store,
        settings,
        now=t0 + timedelta(minutes=20),
        anchor_coverage=0.95,
        macos_runner=lambda _cmd, **_kw: SimpleNamespace(returncode=0),
    )
    assert [d.kind for d in healthy.dispatched] == ["recovery"]
    store.close()
    conn.close()
