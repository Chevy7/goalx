"""Wave 4 Ticket 16 契约回归：/today 跨线与 EV_lower + /research 五联读模型。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import today as today_mod
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import MatchCodeInput, Tier


def _seed_db(tmp_path: Path) -> tuple[sqlite3.Connection, Path, int]:
    db_path = tmp_path / "test_w4_16.sqlite"
    conn = connect(db_path)
    migrate(conn)
    now = datetime.now(UTC)
    ko = (now + timedelta(hours=3)).isoformat()
    biz_date = fx_store.beijing_business_date(now)
    comp_id = fx_store.upsert_competition(conn, "日职联", tier=Tier.TIER1)
    home_id = fx_store.upsert_team(conn, "神户胜利船")
    away_id = fx_store.upsert_team(conn, "川崎前锋")
    fx_id = fx_store.upsert_fixture(conn, comp_id, ko, home_id, away_id)
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fx_id,
            kind="jingcai",
            business_date=biz_date,
            code="周六001",
        ),
    )
    captured = (now - timedelta(minutes=10)).isoformat()
    for sel, odd in (("h", 1.85), ("d", 3.40), ("a", 3.80)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?, '{}')
            """,
            (fx_id, sel, odd, captured, captured, captured),
        )
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'hhad', ?, 'sporttery', ?, ?, ?, ?, ?)
            """,
            (
                fx_id,
                sel,
                odd + 0.5,
                captured,
                captured,
                captured,
                json.dumps({"goal_line": -1}),
            ),
        )
    conn.commit()
    return conn, db_path, fx_id


def test_today_view_populates_hhad_cross_line_and_trajectory(tmp_path: Path) -> None:
    conn, _db_path, fx_id = _seed_db(tmp_path)
    try:
        biz_date = fx_store.beijing_business_date(datetime.now(UTC))
        rows = today_mod.build_today_view(conn, biz_date)
        assert len(rows) == 1
        row = rows[0]
        assert row.fixture_id == fx_id
        assert row.hhad_cross_line is not None
        assert row.hhad_cross_line.goal_line == -1.0
        assert len(row.trajectory_24h) == 1
        assert row.adverse_selection_trap is False
    finally:
        conn.close()


def test_research_endpoint_returns_timeline_anchors_and_honest_lineup_status(
    tmp_path: Path,
) -> None:
    conn, db_path, fx_id = _seed_db(tmp_path)
    mat = ScoreMatrix.from_lambdas(1.8, 1.0, rho=-0.05)
    payload = {
        "lambda_home": 1.8,
        "lambda_away": 1.0,
        "rho": -0.05,
        "matrix": [list(row) for row in mat.grid],
    }
    conn.execute(
        """
        INSERT INTO forecasts
          (fixture_id, track, model_version, issued_at, content_hash, payload)
        VALUES (?, 'ml', 'dc-test', ?, 'hash-w4-16', ?)
        """,
        (fx_id, datetime.now(UTC).isoformat(), json.dumps(payload)),
    )
    conn.commit()
    conn.close()
    settings = Settings(
        db_path=db_path,
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        resp = client.get(f"/api/v1/fixtures/{fx_id}/research")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["timeline"]) == 1
        kinds = {a["kind"] for a in body["timeline_anchors"]}
        assert "lineup_75m" in kinds
        assert "salestop" in kinds
        assert body["half_npxg_card"]["lineup_status"] == "pending_75m"
        assert body["kernel_lab"] is not None
        assert body["kernel_lab"]["hhad_goal_line"] == -1.0
        assert len(body["kernel_lab"]["grid_7x7"]) == 7
        assert len(body["kernel_lab"]["waterfall"]) == 3


def test_downsample_evenly_and_mismatched_goal_line_fail_closed(
    tmp_path: Path,
) -> None:
    sampled = today_mod.downsample_evenly(list(range(31)), 16)
    assert len(sampled) == 16
    assert sampled[0] == 0
    assert sampled[-1] == 30

    conn, _db_path, fx_id = _seed_db(tmp_path)
    try:
        # 故意追加一条更晚的 goal_line=-2 模拟部分刷新撕裂
        newer = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'hhad', 'h', 'sporttery', 2.95, ?, ?, ?, ?)
            """,
            (fx_id, newer, newer, newer, json.dumps({"goal_line": -2})),
        )
        conn.commit()
        moment = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
        ev = fx_store.latest_odds_evidence_asof(
            conn, fx_id, "hhad", moment, source="sporttery"
        )
        assert today_mod.extract_goal_line(ev) is None
    finally:
        conn.close()
