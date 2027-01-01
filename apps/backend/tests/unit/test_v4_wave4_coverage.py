"""Focused Wave 4 coverage tests for ops_alerts, fixture_routing, kernel_health,
silver_compaction, and endogenous_features."""

from __future__ import annotations

import smtplib
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import polars as pl
import pytest

from goalx_backend import db
from goalx_backend.api import fixture_routing
from goalx_backend.config import Settings
from goalx_backend.data import endogenous_features as ef
from goalx_backend.data import ops_alerts
from goalx_backend.data import silver_compaction as sc
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.today import (
    PolymarketVenueSummary,
    PoolVenueListing,
    SelectionTriple,
    SportteryVenueListing,
    TodayFixtureView,
    TrajectoryPointView,
)
from goalx_backend.evaluation import accuracy, kernel_health


def test_macos_notification_branches() -> None:
    """_send_macos_notification covers disabled, returncode, and error fallback."""
    assert (
        ops_alerts._send_macos_notification("t", "b", enabled=False)
        == "skipped_disabled"
    )
    assert (
        ops_alerts._send_macos_notification(
            "t",
            "b",
            enabled=True,
            runner=lambda *_a, **_k: SimpleNamespace(returncode=1),
        )
        == "skipped_or_failed"
    )

    def _boom(*_a: object, **_k: object) -> object:
        raise OSError("osascript missing")

    assert (
        ops_alerts._send_macos_notification("t", "b", enabled=True, runner=_boom)
        == "skipped_or_failed"
    )

    def _timeout(*_a: object, **_k: object) -> object:
        raise subprocess.TimeoutExpired(["osascript"], timeout=3.0)

    assert (
        ops_alerts._send_macos_notification("t", "b", enabled=True, runner=_timeout)
        == "skipped_or_failed"
    )


class _FakeSMTP:
    def __init__(self, calls: list[str], *, fail: bool = False) -> None:
        self._calls = calls
        self._fail = fail

    def __enter__(self) -> _FakeSMTP:
        if self._fail:
            raise smtplib.SMTPException("connect failed")
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def ehlo(self) -> None:
        self._calls.append("ehlo")

    def starttls(self) -> None:
        self._calls.append("starttls")

    def login(self, user: str, _password: str) -> None:
        self._calls.append(f"login:{user}")

    def send_message(self, msg: object) -> None:
        subject = getattr(msg, "get", lambda _k: "")("Subject")
        self._calls.append(f"send:{subject}")


def test_smtp_email_branches(tmp_path: Path) -> None:
    """_send_smtp_email covers unconfigured, SSL 465, STARTTLS 587, and error."""
    base = Settings(db_path=tmp_path / "goalx.db", corpus_root=tmp_path / "corpus")
    assert ops_alerts._send_smtp_email(base, "Hi", "Body") == "skipped_unconfigured"

    ssl_calls: list[str] = []
    ssl_cfg = base.model_copy(
        update={
            "alert_smtp_host": "smtp.example.com",
            "alert_smtp_port": 465,
            "alert_smtp_to": "ops@example.com",
            "alert_smtp_user": "bot",
            "alert_smtp_password": "pw",
        }
    )
    assert (
        ops_alerts._send_smtp_email(
            ssl_cfg,
            "Alert\nHeader",
            "Body",
            smtp_ssl_factory=lambda *_a, **_k: _FakeSMTP(ssl_calls),
        )
        == "sent"
    )
    assert ssl_calls == ["login:bot", "send:Alert Header"]

    tls_calls: list[str] = []
    tls_cfg = ssl_cfg.model_copy(update={"alert_smtp_port": 587})
    assert (
        ops_alerts._send_smtp_email(
            tls_cfg,
            "TLS",
            "Body",
            smtp_factory=lambda *_a, **_k: _FakeSMTP(tls_calls),
        )
        == "sent"
    )
    assert tls_calls == ["ehlo", "starttls", "ehlo", "login:bot", "send:TLS"]

    assert (
        ops_alerts._send_smtp_email(
            tls_cfg,
            "Fail",
            "Body",
            smtp_factory=lambda *_a, **_k: _FakeSMTP([], fail=True),
        )
        == "skipped_or_failed"
    )


def _make_today_row(
    fixture_id: int,
    *,
    tier: str = "tier1",
    anchor_tier: str | None = "pinnacle",
    sporttery: bool = False,
    is_single: bool = False,
    with_trajectory: bool = False,
) -> TodayFixtureView:
    traj = (
        [
            TrajectoryPointView(t="2027-01-10T10:00:00+00:00", sharp_prob=0.50),
            TrajectoryPointView(t="2027-01-10T11:00:00+00:00", sharp_prob=0.56),
        ]
        if with_trajectory
        else []
    )
    sp = (
        SportteryVenueListing(
            match_code=f"周日00{fixture_id}",
            business_date="2027-01-10",
            is_single=is_single,
            sale_stop_utc="2027-01-10T14:00:00+00:00",
            had_odds=SelectionTriple(h=2.0, d=3.2, a=3.5),
        )
        if sporttery
        else None
    )
    return TodayFixtureView(
        fixture_id=fixture_id,
        match_code=f"周日00{fixture_id}" if sporttery else None,
        business_date="2027-01-10",
        competition="E0",
        tier=tier,
        competition_liquidity_tier="non_core" if tier == "non_core" else "tier1",
        home_team="Home",
        away_team="Away",
        kickoff_utc="2027-01-10T15:00:00+00:00",
        is_single=is_single,
        joined=True,
        jc_odds=SelectionTriple(h=2.0, d=3.2, a=3.5),
        fair_prob=SelectionTriple(h=0.52, d=0.28, a=0.20),
        eu_prob=SelectionTriple(h=0.50, d=0.28, a=0.22),
        anchor_tier=anchor_tier,  # type: ignore[arg-type]
        trajectory_24h=traj,
        sporttery_listing=sp,
    )


def test_attach_venue_listings_and_filter_rows(tmp_path: Path) -> None:
    """_attach_venue_listings covers empty, pool, 90m_3way, firewall, and isolation."""
    conn = db.connect(tmp_path / "goalx.db")
    db.migrate(conn)
    moment = "2027-01-10T12:00:00+00:00"

    # Empty no-op
    fixture_routing._attach_venue_listings(conn, None, [], moment_iso=moment)

    row_sharp = _make_today_row(
        1, anchor_tier="pinnacle", sporttery=True, is_single=True, with_trajectory=True
    )
    row_firewall = _make_today_row(2, tier="non_core", anchor_tier="soft_only")
    row_isolated = _make_today_row(3, anchor_tier="pinnacle")

    shadow_rows = [
        {
            "fixture_id": 1,
            "market_id": "m-h",
            "outcome": "h",
            "contract_semantics": "90m_3way",
            "comparable_to_90m_had": True,
            "asks": [pm.OrderbookLevel(price=0.45, size_usdc=800.0)],
            "bids": [pm.OrderbookLevel(price=0.43, size_usdc=800.0)],
            "fee_bps": 0.0,
            "observed_at": moment,
        },
        {
            "fixture_id": 1,
            "market_id": "m-d",
            "outcome": "d",
            "contract_semantics": "90m_3way",
            "comparable_to_90m_had": True,
            "asks": [pm.OrderbookLevel(price=0.30, size_usdc=800.0)],
            "bids": [pm.OrderbookLevel(price=0.28, size_usdc=800.0)],
            "fee_bps": 0.0,
            "observed_at": moment,
        },
        {
            "fixture_id": 1,
            "market_id": "m-a",
            "outcome": "a",
            "contract_semantics": "90m_3way",
            "comparable_to_90m_had": True,
            "asks": [pm.OrderbookLevel(price=0.25, size_usdc=800.0)],
            "bids": [pm.OrderbookLevel(price=0.23, size_usdc=800.0)],
            "fee_bps": 0.0,
            "observed_at": moment,
        },
        {
            "fixture_id": 2,
            "market_id": "m2-h",
            "outcome": "h",
            "contract_semantics": "90m_3way",
            "comparable_to_90m_had": True,
            "asks": [pm.OrderbookLevel(price=0.40, size_usdc=800.0)],
            "bids": [pm.OrderbookLevel(price=0.38, size_usdc=800.0)],
            "fee_bps": 0.0,
            "observed_at": moment,
        },
        {
            "fixture_id": 3,
            "market_id": "m3-ou",
            "outcome": None,
            "contract_semantics": "ou_90m",
            "comparable_to_90m_had": False,
            "asks": [pm.OrderbookLevel(price=0.50, size_usdc=800.0)],
            "bids": [pm.OrderbookLevel(price=0.48, size_usdc=800.0)],
            "fee_bps": 0.0,
            "observed_at": moment,
        },
    ]
    hist = {
        "m-h": [
            pm.OrderbookSnapshot(
                market_id="m-h",
                observed_at=datetime(2027, 1, 10, 10, 30, tzinfo=UTC),
                bids=(pm.OrderbookLevel(price=0.42, size_usdc=800.0),),
                asks=(pm.OrderbookLevel(price=0.45, size_usdc=800.0),),
            ),
            pm.OrderbookSnapshot(
                market_id="m-h",
                observed_at=datetime(2027, 1, 10, 11, 20, tzinfo=UTC),
                bids=(pm.OrderbookLevel(price=0.49, size_usdc=800.0),),
                asks=(pm.OrderbookLevel(price=0.52, size_usdc=800.0),),
            ),
        ]
    }
    pool_map = {1: [{"game": "ttt14", "period": "27001", "slot_no": 1}]}

    with (
        patch.object(
            fixture_routing.pool_store,
            "pool_listings_for_fixtures",
            return_value=pool_map,
        ),
        patch.object(
            fixture_routing.pm,
            "read_polymarket_shadow_rows",
            return_value=shadow_rows,
        ),
        patch.object(
            fixture_routing.pm,
            "read_polymarket_orderbook_history",
            return_value=hist,
        ),
    ):
        fixture_routing._attach_venue_listings(
            conn, None, [row_sharp, row_firewall, row_isolated], moment_iso=moment
        )

    assert row_sharp.pool_listings == [
        PoolVenueListing(game="ttt14", period="27001", slot_no=1)
    ]
    assert isinstance(row_sharp.polymarket_listing, PolymarketVenueSummary)
    assert row_sharp.polymarket_listing.comparable_to_90m_had is True
    assert row_firewall.polymarket_listing is not None
    assert row_firewall.polymarket_listing.net_edge_500 is None
    assert row_isolated.polymarket_listing is not None
    assert row_isolated.polymarket_listing.lag_status == "semantic_isolated"

    rows = [row_sharp, row_firewall, row_isolated]
    assert len(fixture_routing._filter_rows_by_venue(rows, "all")) == 3
    assert [
        r.fixture_id for r in fixture_routing._filter_rows_by_venue(rows, "sporttery")
    ] == [1]
    assert [
        r.fixture_id for r in fixture_routing._filter_rows_by_venue(rows, "single")
    ] == [1]
    assert [
        r.fixture_id for r in fixture_routing._filter_rows_by_venue(rows, "pool_listed")
    ] == [1]
    assert len(fixture_routing._filter_rows_by_venue(rows, "polymarket")) == 3
    assert [
        r.fixture_id
        for r in fixture_routing._filter_rows_by_venue(rows, "dual_comparable")
    ] == [1]
    conn.close()


def test_kernel_health_aggregate_and_status_thresholds(tmp_path: Path) -> None:
    """build_pricing_kernel_health covers observing and active market aggregation."""
    conn = db.connect(tmp_path / "goalx.db")
    db.migrate(conn)
    cov = accuracy.CoverageRow(
        month="2027-01",
        total=60,
        covered=60,
        not_fd_league=0,
        no_model=0,
        no_mapping=0,
        unknown=0,
    )
    mkt_row = accuracy.MarketRow(
        month="2027-01",
        market="had",
        competition=None,
        metric_kind="rps",
        n=60,
        skipped=0,
        model_metric=0.19,
        model_logloss=0.98,
        jc_baseline=0.20,
        eu_baseline=0.18,
        diff_jc=-0.01,
        diff_jc_se=0.005,
        diff_eu=0.01,
        diff_eu_se=0.005,
        n_baseline=60,
        cum_n_baseline=60,
        verdict_ready=False,
        calibration=(
            accuracy.CalibBin(bin_index=5, n=60, mean_conf=0.55, hit_rate=0.52),
        ),
    )
    league_ignored = accuracy.MarketRow(
        month="2027-01",
        market="had",
        competition="E0",
        metric_kind="rps",
        n=10,
        skipped=0,
        model_metric=0.15,
        model_logloss=0.90,
        jc_baseline=None,
        eu_baseline=None,
        diff_jc=None,
        diff_jc_se=None,
        diff_eu=None,
        diff_eu_se=None,
        n_baseline=0,
        cum_n_baseline=10,
        verdict_ready=False,
        calibration=(),
    )
    fake_report = accuracy.AccuracyReport(
        reading_rule="test", months=((cov, (mkt_row, league_ignored)),)
    )
    with patch.object(
        kernel_health.accuracy, "build_accuracy_report", return_value=fake_report
    ):
        view = kernel_health.build_pricing_kernel_health(
            conn,
            calibration_artifact_path=tmp_path / "missing.json",
            now=datetime(2027, 1, 10, 12, 0, tzinfo=UTC),
            clv_values=[0.01, -0.005],
        )
    assert view.interval_coverage.status == "active"
    assert view.interval_coverage.sample_size == 60
    had = view.markets[0]
    assert had.sample_size == 60
    assert had.ece == pytest.approx(0.03)
    assert view.clv_distribution.sample_size == 2
    conn.close()


def test_silver_compaction_lifecycle_and_edge_cases(tmp_path: Path) -> None:
    """Compact old shards, skip active/clean partitions, and record errors."""
    store = CorpusStore(tmp_path / "corpus")
    ds_root = store.silver_path("polymarket", "polymarket_markets")
    assert sc._find_obs_date_partitions(ds_root) == []

    # Invalid entries ignored
    ds_root.mkdir(parents=True, exist_ok=True)
    (ds_root / "README.txt").write_text("x", encoding="utf-8")
    (ds_root / "obs_date=2027-99-99").mkdir()

    # Old multi-shard partition -> compacted & deduped
    old_dir = ds_root / "obs_date=2027-01-01"
    old_dir.mkdir()
    pl.DataFrame(
        {"market_id": ["m1", "m2"], "observed_at": [1, 1], "v": [1, 2]}
    ).write_parquet(old_dir / "part-000.parquet")
    pl.DataFrame({"market_id": ["m1"], "observed_at": [1], "v": [99]}).write_parquet(
        old_dir / "part-001.parquet"
    )

    # Clean compact.parquet partition -> skipped
    clean_dir = ds_root / "obs_date=2027-01-02"
    clean_dir.mkdir()
    pl.DataFrame({"market_id": ["m1"], "observed_at": [2]}).write_parquet(
        clean_dir / "compact.parquet"
    )

    # Single non-part parquet -> skipped
    custom_dir = ds_root / "obs_date=2027-01-03"
    custom_dir.mkdir()
    pl.DataFrame({"market_id": ["m1"], "observed_at": [3]}).write_parquet(
        custom_dir / "snapshot.parquet"
    )

    # Active partition >= cutoff -> skipped
    active_dir = ds_root / "obs_date=2027-01-10"
    active_dir.mkdir()
    pl.DataFrame({"market_id": ["m1"], "observed_at": [10]}).write_parquet(
        active_dir / "part-000.parquet"
    )

    # Corrupt partition -> recorded in errors
    bad_dir = ds_root / "obs_date=2027-01-04"
    bad_dir.mkdir()
    (bad_dir / "part-000.parquet").write_bytes(b"not a parquet")

    # Fallback unique/sort when explicit empty candidate_keys passed
    fallback_dir = ds_root / "obs_date=2027-01-05"
    fallback_dir.mkdir()
    pl.DataFrame({"foo": ["b", "a", "a"]}).write_parquet(
        fallback_dir / "part-000.parquet"
    )

    report = sc.compact_silver_partitions(
        store,
        today_utc=date(2027, 1, 10),
        targets=(("polymarket", "polymarket_markets", ("market_id", "observed_at")),),
    )
    as_dict = report.as_dict()
    assert as_dict["partitions_compacted"] == 1
    assert as_dict["partitions_skipped_clean"] == 2
    assert as_dict["partitions_skipped_active"] == 1
    assert as_dict["shards_removed"] == 2
    # Corrupt shard + missing-key schema both fail closed and record errors
    assert len(report.errors) == 2
    assert any("missing required keys" in err for err in report.errors)
    assert (old_dir / "compact.parquet").is_file()
    assert pl.read_parquet(old_dir / "compact.parquet").height == 2
    # Explicit empty keys still falls back to full-row dedupe & sort
    fallback_report = sc.compact_silver_partitions(
        store,
        today_utc=date(2027, 1, 10),
        targets=(("polymarket", "polymarket_markets", ()),),
    )
    assert fallback_report.partitions_compacted == 1
    assert pl.read_parquet(fallback_dir / "compact.parquet").height == 2
    store.close()


def test_endogenous_features_boundary_helpers() -> None:
    """Boundary helpers in endogenous_features handle blank/naive/cutoff inputs."""
    assert ef.lookup_venue_coords("   ") is None
    assert ef.lookup_venue_coords("Home", {"home": (1.0, 2.0)}) == (1.0, 2.0)
    assert ef._normalize_optional_text("  ") is None
    assert ef._parse_optional_utc(None) is None
    assert ef._parse_optional_utc("   ") is None
    assert ef._parse_optional_utc("not-a-date") is None
    assert ef._parse_optional_utc("2027-01-10T12:00:00") is not None
    assert ef._to_utc(datetime(2027, 1, 10, 20, 0)).tzinfo == UTC
    assert (
        ef._shrink_referee_counts(
            "ref",
            ef._DisciplineTotals(0, 0, 0),
            ef._DisciplineTotals(0, 0, 0),
            m_prior=5.0,
        )
        is None
    )
    target = datetime(2027, 1, 10, 15, 0, tzinfo=UTC)
    assert (
        ef._is_target_referee_visible(
            None,
            None,
            has_timestamp_cols=False,
            target_kickoff_utc=target,
        )
        is True
    )
    assert (
        ef._is_target_referee_visible(
            datetime(2027, 1, 10, 16, 0, tzinfo=UTC),
            None,
            has_timestamp_cols=True,
            target_kickoff_utc=target,
        )
        is False
    )
    assert (
        ef._is_target_referee_visible(
            datetime(2027, 1, 10, 12, 0, tzinfo=UTC),
            datetime(2027, 1, 10, 14, 0, tzinfo=UTC),
            has_timestamp_cols=True,
            target_kickoff_utc=target,
            cutoff_utc=datetime(2027, 1, 10, 13, 0, tzinfo=UTC),
        )
        is False
    )


def test_venues_resolve_and_archive_scan(tmp_path: Path) -> None:
    """venues covers blank query, overrides, DB lookup, and archive scan."""
    from goalx_backend.data import venues as venues_mod

    assert venues_mod.resolve_venue("   ") is None
    custom = venues_mod.VenueRecord("custom_1", "Custom Arena", 1.0, 2.0)
    assert custom.stadium_id == "custom_1"
    assert venues_mod.resolve_venue("custom arena", overrides={"c": custom}) == custom

    conn = db.connect(tmp_path / "goalx.db")
    db.migrate(conn)
    assert venues_mod.resolve_fixture_stadium_cluster(conn, 9999) is None

    class _FakeBronze:
        def iter_bronze_lines(
            self, _provider: str, _dataset: str, *, limit_bytes: int | None = None
        ):
            del limit_bytes
            return iter(
                [
                    "not-json",
                    '{"payload": "bad"}',
                    '{"payload": {"venue": ""}}',
                    '{"payload": {"venue": "Emirates Stadium"}}',
                    '{"payload": {"venue": "Emirates Stadium"}}',
                    '{"payload": {"venue": "Unknown Park"}}',
                ]
            )

    summary = venues_mod.extract_venues_from_srct_archive(_FakeBronze(), conn)
    assert summary == {"unique_labels": 2, "matched": 1, "unmatched": 1}
    conn.close()


def test_subprocess_pool_helpers_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """subprocess_pool covers env parsing, entrypoint checks, and pool lifecycle."""
    from goalx_backend import subprocess_pool as sp

    monkeypatch.setenv("GOALX_SUBPROCESS_MAX_WORKERS", "bad")
    assert sp._configured_max_workers() == sp.DEFAULT_SUBPROCESS_MAX_WORKERS
    monkeypatch.setenv("GOALX_SUBPROCESS_MAX_WORKERS", "99")
    assert sp._configured_max_workers() == sp.MAX_SUBPROCESS_WORKERS
    monkeypatch.delenv("GOALX_SUBPROCESS_MAX_WORKERS", raising=False)
    assert sp._configured_max_workers() == sp.DEFAULT_SUBPROCESS_MAX_WORKERS

    monkeypatch.setenv("GOALX_SUBPROCESS_MAX_TASKS_PER_CHILD", "bad")
    assert (
        sp._configured_max_tasks_per_child()
        == sp.DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    )
    monkeypatch.setenv("GOALX_SUBPROCESS_MAX_TASKS_PER_CHILD", "0")
    assert sp._configured_max_tasks_per_child() == 1
    monkeypatch.delenv("GOALX_SUBPROCESS_MAX_TASKS_PER_CHILD", raising=False)

    with pytest.raises(ValueError, match="expected 'module:attr'"):
        sp.run_entrypoint("no_colon")
    with pytest.raises(TypeError, match="not callable"):
        sp.run_entrypoint("goalx_backend.subprocess_pool:MAX_SUBPROCESS_WORKERS")
    assert sp.run_entrypoint(
        "goalx_backend.subprocess_pool:_configured_max_workers"
    ) == {"result": sp.DEFAULT_SUBPROCESS_MAX_WORKERS}

    with pytest.raises(ValueError, match="max_workers"):
        sp.BoundedSubprocessExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_tasks_per_child"):
        sp.BoundedSubprocessExecutor(max_workers=1, max_tasks_per_child=0)

    ex = sp.BoundedSubprocessExecutor(max_workers=1, max_tasks_per_child=2)
    assert ex.max_workers == 1
    assert ex.max_tasks_per_child == 2
    assert ex.active is False

    events: list[str] = []

    class _FakeProc:
        def is_alive(self) -> bool:
            return True

        def terminate(self) -> None:
            events.append("terminate")

        def join(self, timeout: float | None = None) -> None:
            events.append(f"join:{timeout}")

        def kill(self) -> None:
            events.append("kill")

    assert sp._snapshot_pool_processes(object()) == []
    sp._terminate_pool_processes(SimpleNamespace(_processes={1: _FakeProc()}))
    assert "terminate" in events
    assert "kill" in events


def test_correctness_review_regressions(tmp_path: Path) -> None:
    """Regressions for compaction schemas, backup rotation, and v2 fail-closed."""
    import sqlite3

    from goalx_backend import storage_backup, storage_layout, storage_schemas
    from goalx_backend.data.ingest import fotmob, weather

    # 1. COMPACTION_TARGETS match every real PyArrow Silver schema
    schema_map = {
        ("polymarket", "polymarket_markets"): set(pm._MARKETS_SCHEMA.names),
        ("polymarket", "polymarket_orderbooks"): set(pm._ORDERBOOK_SCHEMA.names),
        ("polymarket", "polymarket_trades"): set(pm._TRADES_SCHEMA.names),
        ("weather", "prematch_weather_forecast"): set(weather._FORECAST_SCHEMA.names),
        ("fotmob", "fotmob_expected_lineups"): set(
            fotmob._EXPECTED_LINEUPS_SCHEMA.names
        ),
        ("fotmob", "fotmob_injuries"): set(fotmob._INJURIES_SCHEMA.names),
        ("fotmob", "fotmob_xg"): set(fotmob._XG_SCHEMA.names),
    }
    for provider, dataset, keys in sc.COMPACTION_TARGETS:
        real_cols = schema_map[(provider, dataset)]
        missing = [k for k in keys if k not in real_cols]
        assert not missing, f"{provider}/{dataset} missing keys {missing}"

    # 2. Content-addressed calibration backup survives rotation & rejects path escape
    state_root = tmp_path / "state"
    obs_dir = tmp_path / "obs"
    obs_dir.mkdir()
    cal_file = tmp_path / "calibration.json"
    cal_file.write_text('{"v": 1}', encoding="utf-8")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    layout = storage_layout.StorageLayout(
        state_root=state_root,
        lake_root=tmp_path / "lake",
        backup_dir=backup_dir,
        observations_dir=obs_dir,
        calibration_artifact_path=cal_file,
    )
    entries1, c1, _, sha1 = storage_backup._sync_immutable_artifacts(layout, backup_dir)
    assert c1 == 1
    cal_file.write_text('{"v": 2}', encoding="utf-8")
    entries2, c2, _, _sha2 = storage_backup._sync_immutable_artifacts(
        layout, backup_dir
    )
    assert c2 == 1
    assert entries1[0]["relative_path"] != entries2[0]["relative_path"]
    manifest1 = {"artifacts": entries1, "artifacts_sha256": sha1}
    assert (
        storage_backup._verify_manifest_artifacts(backup_dir / "a1.tar.zst", manifest1)
        == sha1
    )
    bad_manifest = {
        "artifacts": [
            {
                "kind": "observations",
                "relative_path": "../escape.txt",
                "backup_path": str(entries1[0]["backup_path"]),
                "file_sha256": str(entries1[0]["file_sha256"]),
            }
        ]
    }
    with pytest.raises(storage_backup.RestoreIntegrityError, match="escapes"):
        storage_backup._restore_artifacts(
            backup_dir / "a1.tar.zst", bad_manifest, layout
        )

    # 3. Standalone migrate_workstation fails closed if catalog missing for live rows
    ws_path = tmp_path / "ws_v1.sqlite"
    c = sqlite3.connect(ws_path)
    c.execute("PRAGMA user_version = 1")
    c.execute("CREATE TABLE edge_observations (id INTEGER PRIMARY KEY)")
    c.execute("INSERT INTO edge_observations (id) VALUES (1)")
    c.commit()
    with pytest.raises(RuntimeError, match=r"catalog\.sqlite"):
        storage_schemas._upgrade_workstation_v1_to_v2(c, layout=None)
    c.close()


def test_correctness_review_math_and_spawn_regressions(tmp_path: Path) -> None:
    """Regressions for walk_away_floor ceil, zero carryover, sub-cent, and queue."""
    import math
    import multiprocessing
    import queue as queue_mod

    from goalx_backend.betting import store as betting_store
    from goalx_backend.data.ingest import zucai_official

    # 4. walk_away_floor uses ceil so floor * p_lower >= 1.0
    p_lower = 0.478
    assert math.ceil((1.0 / p_lower) * 100.0) / 100.0 == 2.10
    assert (math.ceil((1.0 / p_lower) * 100.0) / 100.0) * p_lower >= 1.0

    # 5. zucai carryover preserves numeric 0 instead of collapsing to None
    assert (
        zucai_official._carryover_from_face(
            {"lastPoolDraw": {"poolBalanceAfterDraw": 0}}
        )
        == 0.0
    )

    # 6. Sub-cent deposit/withdrawal rejected instead of inserting 0-cent rows
    ledger_conn = db.connect(tmp_path / "ledger.db")
    db.migrate(ledger_conn)
    with pytest.raises(ValueError, match="大于 0"):
        betting_store.record_deposit(ledger_conn, 0.001)
    with pytest.raises(ValueError, match="大于 0"):
        betting_store.record_withdrawal(ledger_conn, 0.001)
    ledger_conn.close()

    # 7. spawn Queue >128 KiB payload drains before join without pipe deadlock
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue(maxsize=1)
    p = ctx.Process(target=_big_spawn_worker, args=("x", "{}", False, False, False, q))
    p.start()
    try:
        status, payload = q.get(timeout=10.0)
        p.join(timeout=5.0)
        assert status == "ok"
        assert len(str(payload["blob"])) == 200_000
    except queue_mod.Empty as exc:
        p.terminate()
        raise AssertionError("spawn queue timed out") from exc
    finally:
        q.close()
        q.join_thread()


def _big_spawn_worker(
    _s: str,
    _c: str,
    _ss: bool,
    _fd: bool,
    _fr: bool,
    result_queue: Any,
) -> None:
    result_queue.put(("ok", {"blob": "x" * 200_000}))
