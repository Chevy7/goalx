"""Wave 4 Ticket 11 (Ex-C11): fastlane desktop alerts, attribution, kernel-health."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from goalx_backend import db
from goalx_backend.config import Settings
from goalx_backend.data import ops_alerts
from goalx_backend.main import create_app


def test_fastlane_admitted_notification_and_cooldown_dedup(tmp_path: Path) -> None:
    """Fastlane alert includes fixture/selection/walk_away_floor/TTL and dedups."""
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        alert_macos_enabled=True,
        alert_cooldown_seconds=1800,
    )
    conn = db.connect(settings.db_path)
    db.migrate(conn)

    calls: list[list[str]] = []

    def _fake_runner(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    cand = ops_alerts.FastlaneAdmittedCandidate(
        fixture_id=42,
        match_label="阿森纳 vs 切尔西",
        market="had",
        selection="h",
        odds=2.15,
        walk_away_floor=1.98,
        ev_lower=0.042,
        ttl_seconds=1200,
    )
    t0 = datetime(2027, 1, 10, 13, 0, tzinfo=UTC)
    sent1 = ops_alerts.notify_fastlane_admitted_candidates(
        conn, settings, [cand], now=t0, macos_runner=_fake_runner
    )
    assert len(sent1) == 1
    assert len(calls) == 1
    assert "阿森纳 vs 切尔西" in sent1[0].title
    assert "低于 @1.98 停打" in sent1[0].body
    assert "TTL 20m" in sent1[0].body
    assert "HAD h" in sent1[0].body

    # Second sweep 5m later inside 30m cooldown -> suppressed (0 new notification).
    sent2 = ops_alerts.notify_fastlane_admitted_candidates(
        conn,
        settings,
        [cand],
        now=t0 + timedelta(minutes=5),
        macos_runner=_fake_runner,
    )
    assert sent2 == []
    assert len(calls) == 1

    # After cooldown expires -> notifies again.
    sent3 = ops_alerts.notify_fastlane_admitted_candidates(
        conn,
        settings,
        [cand],
        now=t0 + timedelta(minutes=35),
        macos_runner=_fake_runner,
    )
    assert len(sent3) == 1
    assert len(calls) == 2
    conn.close()


def test_attribution_two_state_and_kernel_health_endpoint(tmp_path: Path) -> None:
    """Two-state empty attribution & /api/v1/validation/kernel-health response."""
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "rs.db",
        corpus_root=tmp_path / "corpus",
        calibration_artifact_path=tmp_path / "missing-cal.json",
        enable_embedded_scheduler=False,
    )
    conn = db.connect(settings.db_path)
    db.migrate(conn)
    conn.close()

    with TestClient(create_app(settings)) as client:
        attr = client.get("/api/v1/fixtures/today/attribution")
        assert attr.status_code == 200, attr.text
        a_body = attr.json()
        assert a_body["empty_state_kind"] == "engineering_blocked"
        assert "calibration_missing" in a_body["blocking_reasons"]
        assert a_body["admitted_candidate_count"] == 0

        kh = client.get("/api/v1/validation/kernel-health")
        assert kh.status_code == 200, kh.text
        k_body = kh.json()
        assert k_body["track"] == "canonical"
        assert [m["market"] for m in k_body["markets"]] == [
            "had",
            "hhad",
            "ttg",
            "crs",
            "hafu",
        ]
        assert k_body["artifact_status"]["status"] == "missing"
        assert k_body["clv_distribution"]["sample_size"] == 0


def test_kernel_health_populated_clv_and_calibration_bins() -> None:
    """Populated CLV distribution and calibration bin weighting compute accurately."""
    from goalx_backend.evaluation import kernel_health

    clv_dist = kernel_health._build_clv_distribution([-0.03, -0.01, 0.01, 0.04])
    assert clv_dist.sample_size == 4
    assert clv_dist.beat_rate == 0.5
    assert [b.count for b in clv_dist.buckets] == [1, 1, 1, 1]

    mkt = kernel_health._finalize_market_health(
        "had",
        [(0.18, 10), (0.22, 10)],
        [(0.90, 10), (1.00, 10)],
        {
            0: [(0.20, 0.25, 10), (0.20, 0.15, 10)],
            1: [(0.60, 0.65, 20)],
        },
    )
    assert mkt.market == "had"
    assert mkt.sample_size == 20
    assert mkt.rps_or_brier == 0.2
    assert mkt.logloss == 0.95
    assert mkt.ece is not None
    assert mkt.ece > 0
    assert len(mkt.calibration_bins) == 2
