"""WC-02 & WC-04: single-fixture full markets, book open odds, goals EV_lower."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import connect, migrate
from goalx_backend.main import create_app
from goalx_backend.modelling.goals import conservative_goals_prob_lower, goals_ev_lower
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import MatchCodeInput, Tier


def test_ex_a4_conservative_tail_penalty_blocks_longshot_noise() -> None:
    """Ex-A4: CRS 4:2 @80.00 with p=0.015 has point EV +20% but EV_lower < 0."""
    p_low = conservative_goals_prob_lower(0.015, tier_multiplier=1.0)
    assert 0.007 <= p_low <= 0.009
    ev_low = goals_ev_lower(0.015, 80.0, tier_multiplier=1.0)
    assert ev_low is not None
    assert ev_low < -0.25


def test_research_exposes_hhad_ttg_crs_quotes_book_structure_and_rest_days(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Ex-A2 & Ex-A4 Seam 1: research & goals endpoints expose EV_lower and quotes."""
    db_path = tmp_path / "wc02_04.sqlite"
    conn = connect(db_path)
    migrate(conn)
    now = datetime(2026, 12, 27, 8, 0, 0, tzinfo=UTC)
    ko = (now + timedelta(hours=4)).isoformat(timespec="seconds")
    prev_ko = (now - timedelta(days=4) + timedelta(hours=4)).isoformat(
        timespec="seconds"
    )
    biz_date = fx_store.beijing_business_date(now)

    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    home_id = fx_store.upsert_team(conn, "阿森纳")
    away_id = fx_store.upsert_team(conn, "切尔西")
    other_id = fx_store.upsert_team(conn, "热刺")

    # Prior home fixture 4 days earlier for honest rest-day calculation
    fx_store.upsert_fixture(conn, comp_id, prev_ko, home_id, other_id)
    fx_id = fx_store.upsert_fixture(conn, comp_id, ko, home_id, away_id)
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fx_id,
            kind="jingcai",
            business_date=biz_date,
            code="周日001",
            is_single=True,
        ),
    )

    t_open = (now - timedelta(hours=6)).isoformat(timespec="seconds")
    t_curr = (now - timedelta(minutes=2)).isoformat(timespec="seconds")

    # Bookmaker snapshots: pinnacle has open + current; softbook has single snapshot
    for sel, odd in (("h", 1.95), ("d", 3.60), ("a", 4.00)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'had', ?, 'odds_api:pinnacle', ?, ?, ?, ?, '{}')
            """,
            (fx_id, sel, odd, t_open, t_open, t_open),
        )
    for sel, odd in (("h", 1.82), ("d", 3.70), ("a", 4.30)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'had', ?, 'odds_api:pinnacle', ?, ?, ?, ?, '{}')
            """,
            (fx_id, sel, odd, t_curr, t_curr, t_curr),
        )
    for sel, odd in (("h", 1.80), ("d", 3.60), ("a", 3.60)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'had', ?, 'odds_api:softbook', ?, ?, ?, ?, '{}')
            """,
            (fx_id, sel, odd, t_curr, t_curr, t_curr),
        )

    # Sporttery HAD, HHAD (-1), TTG, and CRS (2:1 @8.50, 4:2 @80.00)
    for sel, odd in (("h", 1.85), ("d", 3.45), ("a", 3.75)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'had', ?, 'sporttery', ?, ?, ?, ?, '{}')
            """,
            (fx_id, sel, odd, t_curr, t_curr, t_curr),
        )
    for sel, odd in (("h", 3.40), ("d", 3.55), ("a", 1.82)):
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
                odd,
                t_curr,
                t_curr,
                t_curr,
                json.dumps({"goal_line": -1}),
            ),
        )
    for code, odd in (("2", 3.40), ("3", 3.80)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'ttg', ?, 'sporttery', ?, ?, ?, ?, '{}')
            """,
            (fx_id, code, odd, t_curr, t_curr, t_curr),
        )
    for code, odd in (("2:1", 8.50), ("4:2", 80.00)):
        conn.execute(
            """
            INSERT INTO odds_snapshots
              (fixture_id, market_code, selection_code, source, odds,
               captured_at, observed_at, created_at, meta)
            VALUES (?, 'crs', ?, 'sporttery', ?, ?, ?, ?, '{}')
            """,
            (fx_id, code, odd, t_curr, t_curr, t_curr),
        )

    mat = ScoreMatrix.from_lambdas(1.85, 1.05, rho=-0.04)
    payload = {
        "lambda_home": 1.85,
        "lambda_away": 1.05,
        "rho": -0.04,
        "matrix": [list(row) for row in mat.grid],
    }
    conn.execute(
        """
        INSERT INTO forecasts
          (fixture_id, track, model_version, issued_at, content_hash, payload)
        VALUES (?, 'ml', 'dc-v3', ?, 'hash-wc02', ?)
        """,
        (fx_id, t_curr, json.dumps(payload)),
    )
    conn.commit()
    conn.close()

    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "research.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
    )
    with TestClient(create_app(settings=settings)) as client:
        res = client.get(
            f"/api/v1/fixtures/{fx_id}/research",
            params={"as_of": now.isoformat(timespec="seconds")},
        )
        assert res.status_code == 200
        body = res.json()

        # Book structure: sharp tier_group + open_odds on pinnacle, null on softbook
        books_by_id = {b["book"]: b for b in body["books"]}
        pin = books_by_id["odds_api:pinnacle"]
        assert pin["tier_group"] == "sharp"
        assert pin["open_odds"] == {"h": 1.95, "d": 3.60, "a": 4.00}
        soft = books_by_id["odds_api:softbook"]
        assert soft["tier_group"] == "other"
        assert soft["open_odds"] is None

        # Full markets on research endpoint
        assert body["hhad_quote"] is not None
        assert body["hhad_quote"]["goal_line"] == -1.0
        assert body["hhad_quote"]["odds"]["h"] == 3.40
        assert body["hhad_quote"]["ev_lower"]["h"] is not None

        assert body["ttg_quote"] is not None
        ttg_by_code = {s["code"]: s for s in body["ttg_quote"]["selections"]}
        assert ttg_by_code["2"]["odds"] == 3.40
        assert ttg_by_code["2"]["ev_lower"] is not None

        assert body["crs_quote"] is not None
        crs_by_code = {s["code"]: s for s in body["crs_quote"]["selections"]}
        assert crs_by_code["2:1"]["odds"] == 8.50
        assert crs_by_code["2:1"]["ev_lower"] is not None
        # Long-shot 4:2 @80.00 tail guard
        assert crs_by_code["4:2"]["ev"] is not None
        assert crs_by_code["4:2"]["ev_lower"] is not None
        assert crs_by_code["4:2"]["ev_lower"] < crs_by_code["4:2"]["ev"]

        # Honest schedule context: home had fixture 4.0 days ago, away had none
        assert body["half_npxg_card"]["home_rest_days"] == 4.0
        assert body["half_npxg_card"]["away_rest_days"] is None

        # /api/v1/markets/goals also exposes p_lower and ev_lower
        goals_res = client.get(
            "/api/v1/markets/goals",
            params={"date": biz_date, "as_of": now.isoformat(timespec="seconds")},
        )
        assert goals_res.status_code == 200
        g_rows = goals_res.json()
        assert len(g_rows) == 1
        g_crs = {s["code"]: s for s in g_rows[0]["crs"]["selections"]}
        assert g_crs["2:1"]["ev_lower"] == crs_by_code["2:1"]["ev_lower"]
        assert g_crs["4:2"]["p_lower"] is not None
