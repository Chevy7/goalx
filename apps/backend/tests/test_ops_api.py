"""Tests for /api/v1/ops sentinel, anchor matrix, identity ledger, and adjudications."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.identity_ledger import BEIJING, LEDGER_VERSION, REQUIRED_GATES
from goalx_backend.data.identity_repair import batch5_observe_path
from goalx_backend.db import connect, connect_research, migrate
from goalx_backend.main import create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, Settings]:
    db_path = tmp_path / "goalx.db"
    research_db_path = tmp_path / "research.db"
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    rconn = connect_research(research_db_path)
    rconn.close()
    settings = Settings(
        db_path=db_path,
        research_db_path=research_db_path,
        corpus_root=corpus_root,
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
        alert_min_free_disk_gib=0.1,
    )
    app = create_app(settings)
    return TestClient(app), settings


def _seed_catalog_row(
    settings: Settings,
    *,
    jc_match_id: str,
    status: str = "linked",
    score_check: str | None = "ok",
    strict: int | None = 1,
    meta: dict[str, object] | None = None,
    home_jc: str = "阿森纳",
    away_jc: str = "拜仁",
    home_srct: str | None = "阿森纳",
    away_srct: str | None = "拜仁",
) -> None:
    rconn = connect_research(settings.research_db_path)
    rconn.execute(
        """
        INSERT INTO jc_srct_catalog (
            jc_match_id, sid, league_jc, league_srct, season,
            home_jc, away_jc, home_srct, away_srct,
            last_change_date, kickoff_date, method, tier, status, cause,
            score_check, strict, meta, built_at, confirmed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            jc_match_id,
            "999001" if status == "linked" else None,
            "欧冠",
            "欧冠",
            "2026-2027",
            home_jc,
            away_jc,
            home_srct,
            away_srct,
            "2026-12-25",
            "2026-12-25",
            "direct",
            "t1",
            status,
            None if status == "linked" else "name_unresolved",
            score_check,
            strict,
            json.dumps(meta or {}, ensure_ascii=False),
            "2026-12-25T10:00:00+00:00",
            "2026-12-25T10:00:00+00:00" if status == "linked" else None,
        ),
    )
    rconn.commit()
    rconn.close()


def test_sentinel_reports_degraded_on_empty_surfaces_and_alert_on_failed_pub(
    tmp_path: Path,
) -> None:
    client, settings = _make_client(tmp_path)

    resp = client.get("/api/v1/ops/sentinel")
    assert resp.status_code == 200
    data = resp.json()
    # D-1: empty/missing checkpoint surfaces MUST report degraded, never healthy
    assert data["overall_status"] == "degraded"
    assert "dataset_watermarks_unavailable" in data["degraded_reasons"]
    assert "quarantine_ledger_unavailable" in data["degraded_reasons"]
    assert data["pending_adjudications"] == 0

    conn = connect(settings.db_path)
    for i in range(3):
        conn.execute(
            """
            INSERT INTO build_publications
                (dataset, status, ran_at, note, inputs, backlog)
            VALUES (?, 'failed', ?, 'boom', '{}', '{}')
            """,
            ("srct_silver_remat", f"2026-12-25T0{i}:00:00+00:00"),
        )
    conn.commit()
    conn.close()

    resp2 = client.get("/api/v1/ops/sentinel")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["overall_status"] == "alert"
    assert any(
        f["fingerprint"] == "dataset_failures:srct_silver_remat"
        for f in data2["findings"]
    )
    assert "哨兵告警" in data2["headline"]


def test_anchors_degraded_on_empty_and_populated_with_fixture(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)
    empty = client.get("/api/v1/ops/anchors")
    assert empty.status_code == 200
    assert empty.json()["status"] == "degraded"

    conn = connect(settings.db_path)
    now_iso = datetime.now(UTC).isoformat()
    kickoff = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
    conn.execute(
        "INSERT INTO competitions (name, tier, created_at) VALUES ('英超', 'tier1', ?)",
        (now_iso,),
    )
    comp_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        "INSERT INTO teams (canonical_name, created_at) VALUES ('阿森纳', ?)",
        (now_iso,),
    )
    home_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        "INSERT INTO teams (canonical_name, created_at) VALUES ('切尔西', ?)",
        (now_iso,),
    )
    away_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        """
        INSERT INTO fixtures (competition_id, kickoff_utc, home_team_id, away_team_id)
        VALUES (?, ?, ?, ?)
        """,
        (comp_id, kickoff, home_id, away_id),
    )
    fid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    # Real canonical source strings + ambiguous link must not be misclassified
    conn.execute(
        """
        INSERT INTO odds_snapshots
            (fixture_id, market_code, selection_code, source, purpose,
             odds, captured_at, created_at)
        VALUES (?, 'had', 'h', 'srct:1x2:177', 'live_capture', 1.95, ?, ?),
               (?, 'had', 'h', 'srct:ah:8', 'live_capture', 1.90, ?, ?),
               (?, 'had', 'h', 'sporttery', 'live_capture', 1.85, ?, ?)
        """,
        (fid, kickoff, kickoff, fid, kickoff, kickoff, fid, kickoff, kickoff),
    )
    conn.commit()
    conn.close()

    res = client.get("/api/v1/ops/anchors")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["competitions"][0]["competition"] == "英超"
    # A lone home price is not a same-observation three-way market.
    assert body["competitions"][0]["cid177_pct"] == 0.0
    assert body["competitions"][0]["cid47_pct"] == 0.0
    assert body["competitions"][0]["jc_pct"] == 0.0

    # Add a second fixture with ONLY an ambiguous link and no srct:1x2:177 snapshot
    conn = connect(settings.db_path)
    conn.execute(
        """
        INSERT INTO fixtures (competition_id, kickoff_utc, home_team_id, away_team_id)
        VALUES (?, ?, ?, ?)
        """,
        (
            1,
            (datetime.now(UTC) + timedelta(hours=8)).isoformat(),
            2,
            1,
        ),
    )
    fid2 = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, mapped_at)
        VALUES (?, 'srct', NULL, NULL, 'ambiguous', ?)
        """,
        (fid2, kickoff),
    )
    conn.commit()
    conn.close()
    res2 = client.get("/api/v1/ops/anchors")
    assert res2.json()["competitions"][0]["cid177_pct"] == 0.0


def test_identity_ledger_degraded_empty_and_counts_green_days(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)
    empty = client.get("/api/v1/ops/identity/ledger")
    assert empty.status_code == 200
    assert empty.json()["status"] == "degraded"
    assert empty.json()["consecutive_green"] == 0

    yesterday = (datetime.now(BEIJING) - timedelta(days=1)).date()
    for offset in range(7):
        day = (yesterday - timedelta(days=offset)).isoformat()
        path = batch5_observe_path(settings.corpus_root, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": LEDGER_VERSION,
                    "day": day,
                    "complete": True,
                    "gates": dict.fromkeys(REQUIRED_GATES, 0),
                }
            ),
            encoding="utf-8",
        )

    res = client.get("/api/v1/ops/identity/ledger")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["consecutive_green"] == 7
    assert body["weekend_covered"] is True


def test_adjudication_append_only_and_contradiction_guard(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)

    # Reversed pool_order / mirrored score -> confirm IS allowed
    _seed_catalog_row(
        settings,
        jc_match_id="109882",
        score_check="mismatch",
        strict=0,
        meta={
            "pool_order": "reversed",
            "score_reversed": True,
            "jc_score": "0:2",
            "srct_score": "2:0",
        },
        away_srct="拜仁",
    )
    # Same-direction asymmetric score match -> confirm MUST be rejected (409)
    _seed_catalog_row(
        settings,
        jc_match_id="200001",
        score_check="ok",
        strict=1,
        meta={"jc_score": "2:1", "srct_score": "2:1"},
    )
    # Ambiguous unlinked candidate -> shows up in queue
    _seed_catalog_row(
        settings,
        jc_match_id="300001",
        status="ambiguous",
        score_check=None,
        strict=0,
        home_srct=None,
        away_srct=None,
    )

    queue_resp = client.get("/api/v1/ops/adjudications")
    assert queue_resp.status_code == 200
    items = {item["jc_match_id"]: item for item in queue_resp.json()["items"]}
    assert "109882" in items
    assert items["109882"]["pool_order"] == "reversed"
    assert items["109882"]["orientation_confirm_blocked"] is False
    assert "300001" in items

    # 1. Valid reversed orientation confirm -> 201 append-only
    ok_resp = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "109882",
            "kind": "catalog_orientation",
            "decision": "confirm",
            "reason": "足彩官方名单序核实主客反序",
            "evidence_ref": "manual-check-20261225",
            "decided_by": "operator",
        },
    )
    assert ok_resp.status_code == 201
    first_id = ok_resp.json()["id"]

    # Supersedes creates a NEW row, never mutates the old one
    rev_resp = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "109882",
            "kind": "catalog_orientation",
            "decision": "defer",
            "reason": "补充复核保留证据链",
            "evidence_ref": "manual-check-rev2",
            "decided_by": "operator",
            "supersedes": first_id,
        },
    )
    assert rev_resp.status_code == 201
    assert rev_resp.json()["id"] != first_id
    assert rev_resp.json()["supersedes"] == first_id

    # 2. Contradictory confirm on same-direction asymmetric score -> 409 Conflict
    bad_resp = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "200001",
            "kind": "catalog_orientation",
            "decision": "confirm",
            "reason": "误点测试",
            "evidence_ref": "ref-bad",
            "decided_by": "operator",
        },
    )
    assert bad_resp.status_code == 409
    assert "否认换向" in bad_resp.json()["detail"]

    # 3. Validation error on blank reason / unlinked orientation confirm -> 422
    unlinked = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "300001",
            "kind": "catalog_orientation",
            "decision": "confirm",
            "reason": "测试未链拦截",
            "evidence_ref": "ref-unlinked",
            "decided_by": "operator",
        },
    )
    assert unlinked.status_code == 422

    # 4. In-place mutation/deletion entrypoints MUST NOT exist
    assert client.put("/api/v1/ops/adjudications", json={}).status_code in (404, 405)
    assert client.patch("/api/v1/ops/adjudications/1", json={}).status_code in (
        404,
        405,
    )
    assert client.delete("/api/v1/ops/adjudications/1").status_code in (404, 405)

    history = client.get("/api/v1/ops/adjudications").json()["history"]
    assert len(history) == 2
    assert {row["id"] for row in history} == {first_id, rev_resp.json()["id"]}


def test_sentinel_empty_tables_degraded_and_true_quarantine_count(
    tmp_path: Path,
) -> None:
    client, settings = _make_client(tmp_path)
    store = CorpusStore(settings.corpus_root)
    # Initialize empty checkpoint tables (zero rows)
    store._checkpoint().execute("SELECT 1")
    for idx in range(25):
        store._record_quarantine(
            layer="bronze",
            provider="srct",
            dataset="odds",
            artifact_key=f"part-{idx}",
            original_path=tmp_path / f"orig-{idx}.gz",
            quarantine_path=tmp_path / f"q-{idx}.gz",
            byte_size=128,
            reason="truncated",
        )
    store.close()

    sentinel = client.get("/api/v1/ops/sentinel").json()
    assert sentinel["overall_status"] == "degraded"
    assert "build_publications_empty" in sentinel["degraded_reasons"]
    assert "dataset_watermarks_empty" in sentinel["degraded_reasons"]
    assert "night_summary_unavailable" in sentinel["degraded_reasons"]
    assert "jc_srct_catalog_empty" in sentinel["degraded_reasons"]
    # True count is 25, while recent list is capped at 20
    assert sentinel["quarantine"]["total"] == 25
    assert sentinel["quarantine"]["bronze_count"] == 25
    assert sentinel["quarantine"]["raw_count"] == 0
    assert len(sentinel["quarantine"]["recent"]) == 20


def test_real_pool_order_and_draw_results_contradiction_guard(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)
    now_iso = datetime.now(UTC).isoformat()
    conn = connect(settings.db_path)
    conn.execute(
        "INSERT INTO competitions (name, tier, created_at) VALUES ('英超', 'tier1', ?)",
        (now_iso,),
    )
    conn.execute(
        "INSERT INTO teams (canonical_name, created_at) VALUES ('阿森纳', ?)",
        (now_iso,),
    )
    conn.execute(
        "INSERT INTO teams (canonical_name, created_at) VALUES ('拜仁', ?)", (now_iso,)
    )
    conn.execute(
        """
        INSERT INTO fixtures (competition_id, kickoff_utc, home_team_id, away_team_id)
        VALUES (1, ?, 1, 2)
        """,
        (now_iso,),
    )
    conn.execute(
        """
        INSERT INTO match_codes (fixture_id, kind, business_date, code, source_match_id)
        VALUES (1, 'jingcai', '2026-12-25', '周三001', '770001')
        """
    )
    conn.execute(
        """
        INSERT INTO draw_results
            (fixture_id, home_goals, away_goals, void, source, created_at)
        VALUES (1, 2, 1, 0, 'official', ?)
        """,
        (now_iso,),
    )
    conn.execute(
        """
        INSERT INTO pool_periods (market_code, period_no)
        VALUES ('ttt14', '26180')
        """
    )
    # Official roster order REVERSED relative to catalog 770002 (no meta pool_order)
    conn.execute(
        """
        INSERT INTO pool_matches
            (pool_period_id, match_seq, source_match_id, league, kickoff_utc,
             home_team, away_team)
        VALUES (1, 1, '770002', '英超', ?, '拜仁', '阿森纳')
        """,
        (now_iso,),
    )
    conn.commit()
    conn.close()

    # Empty meta! Real score comes from draw_results (2:1 asymmetric -> 409)
    _seed_catalog_row(
        settings, jc_match_id="770001", score_check="ok", strict=1, meta={}
    )
    # Empty meta! Real pool_order comes from pool_matches (reversed -> queued & allowed)
    _seed_catalog_row(
        settings, jc_match_id="770002", score_check="ok", strict=1, meta={}
    )

    items = {
        i["jc_match_id"]: i
        for i in client.get("/api/v1/ops/adjudications").json()["items"]
    }
    assert "770002" in items
    assert items["770002"]["pool_order"] == "reversed"
    assert items["770002"]["orientation_confirm_blocked"] is False

    # Contradictory confirm on 770001 blocked by real draw_results 2:1
    bad = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "770001",
            "kind": "catalog_orientation",
            "decision": "confirm",
            "reason": "误点测试",
            "evidence_ref": "ref-770001",
            "decided_by": "operator",
        },
    )
    assert bad.status_code == 409
    # Cross-kind supersedes rejected with 422
    ok = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "770002",
            "kind": "catalog_orientation",
            "decision": "confirm",
            "reason": "官方名单序核实",
            "evidence_ref": "ref-770002",
            "decided_by": "operator",
        },
    )
    assert ok.status_code == 201
    cross = client.post(
        "/api/v1/ops/adjudications",
        json={
            "subject": "770002",
            "kind": "catalog_link",
            "decision": "defer",
            "reason": "跨族测试",
            "evidence_ref": "ref-cross",
            "decided_by": "operator",
            "supersedes": ok.json()["id"],
        },
    )
    assert cross.status_code == 422


def test_alert_self_test_dry_run_and_checkpoint_reads(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)
    store = CorpusStore(settings.corpus_root)
    store.record_job_finish(
        "srct-remat",
        status="ok",
        finished_at="2026-12-25T08:15:00+00:00",
    )
    store.close()

    resp = client.post("/api/v1/ops/alerts/test", json={"dry_run": True})
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True
    assert body["macos_delivery"] == "skipped_disabled"
    assert body["email_delivery"] == "skipped_unconfigured"

    sentinel = client.get("/api/v1/ops/sentinel").json()
    assert len(sentinel["watermarks"]) == 1
    assert sentinel["watermarks"][0]["job_key"] == "srct-remat"
    assert sentinel["quarantine"]["status"] == "ok"
    assert sentinel["quarantine"]["total"] == 0
