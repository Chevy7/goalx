"""MD-03/04/05/07/08/10 backend verification suite (Ex-2, Ex-4, Ex-5, Ex-6, Ex-7)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.betting.pricing_gate import (
    CompanionPoolOption,
    CompanionPrimaryLeg,
    SelectionCandidate,
    evaluate_selection_admission,
    rank_companion_legs,
)
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.leagues import classify_competition_liquidity_tier
from goalx_backend.data.mapping import (
    UniverseRow,
    materialize_controlled_shift_fixtures,
)
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import polymarket_replay as pmr
from goalx_backend.main import create_app
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    MarketQuotesBundle,
    solve_pricing_kernel,
)
from goalx_backend.models import DrawResultInput, MatchCodeInput, SnapshotInput, Tier


def _seed_team_pair(conn: sqlite3.Connection, home: str, away: str) -> tuple[int, int]:
    return fx_store.upsert_team(conn, home), fx_store.upsert_team(conn, away)


def test_ex2_controlled_universe_and_attribution_isolation(tmp_path: Path) -> None:
    """Ex-2: Corpus15/PM appear on /today while attribution stays Sporttery-only."""
    db_path = tmp_path / "workstation.sqlite"
    conn = connect(db_path)
    migrate(conn)
    try:
        comp_epl = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        h_jc, a_jc = _seed_team_pair(conn, "阿森纳", "切尔西")
        f_jc = fx_store.upsert_fixture(
            conn, comp_epl, "2026-12-27T12:00:00+00:00", h_jc, a_jc
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_jc,
                kind="jingcai",
                business_date="2026-12-27",
                code="周日001",
                is_single=True,
            ),
        )
        # Pre-seed teams: Championship (Corpus15), Liga MX (PM), Indian tail (skip)
        h_ch, a_ch = _seed_team_pair(conn, "利兹联", "谢菲联")
        h_mx, a_mx = _seed_team_pair(conn, "墨西哥美洲", "蓝十字")
        _seed_team_pair(conn, "印度队A", "印度队B")
        conn.commit()

        live_rows = [
            UniverseRow(
                sid="7001",
                home="利兹联",
                away="谢菲联",
                kickoff_bj=datetime(2026, 12, 27, 22, 0),
                league="英冠",
            ),
            UniverseRow(
                sid="7002",
                home="墨西哥美洲",
                away="蓝十字",
                kickoff_bj=datetime(2026, 12, 27, 23, 0),
                league="墨超",
            ),
            UniverseRow(
                sid="7003",
                home="印度队A",
                away="印度队B",
                kickoff_bj=datetime(2026, 12, 27, 21, 0),
                league="印度超",
            ),
        ]
        created = materialize_controlled_shift_fixtures(
            conn, live_rows, listed_polymarket_sids={"7002"}
        )
        assert created == 2  # Championship + PM Liga MX admitted; 印度超 excluded!

        # Late Sporttery listing merges into the SAME Championship fixture_id
        compat = fx_store.find_compatible_fixture_for_teams(
            conn, h_ch, a_ch, "2026-12-27T14:30:00+00:00", tolerance_hours=12.0
        )
        assert compat is not None
        assert (
            fx_store.find_compatible_fixture_for_teams(
                conn, h_mx, a_mx, "2026-12-27T15:00:00+00:00"
            )
            is not None
        )
    finally:
        conn.close()

    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "research.sqlite",
        corpus_root=tmp_path / "corpus",
    )
    with TestClient(create_app(settings=settings)) as client:
        all_rows = client.get(
            "/api/v1/fixtures/today",
            params={"date": "2026-12-27", "venue": "all"},
        )
        assert all_rows.status_code == 200
        body = all_rows.json()
        assert len(body) == 3  # 1 Sporttery + 1 Corpus15 + 1 PM Liga MX
        non_jc = [r for r in body if r["match_code"] is None]
        assert len(non_jc) == 2
        assert all(r["sporttery_listing"] is None for r in non_jc)

        jc_only = client.get(
            "/api/v1/fixtures/today",
            params={"date": "2026-12-27", "venue": "sporttery"},
        )
        assert len(jc_only.json()) == 1

        attr = client.get(
            "/api/v1/fixtures/today/attribution",
            params={"date": "2026-12-27"},
        )
        assert attr.status_code == 200
        attr_body = attr.json()
        # Strict Sporttery denominator isolation (non-Sporttery excluded!)
        assert attr_body["total"] == 1
        assert attr_body["board_coverage"][0] == 1


def test_ex4_polymarket_3way_synthesis_yes_no_savings_and_lag() -> None:
    """Ex-4: 3-way Overround, Home No savings vs D+A, lag=135s, semantic lock."""
    markets = [
        {
            "market_id": "m-h",
            "contract_semantics": "90m_3way",
            "outcome": "h",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.5300, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.5380, size_usdc=800.0),),
        },
        {
            "market_id": "m-d",
            "contract_semantics": "90m_3way",
            "outcome": "d",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.2380, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.2460, size_usdc=800.0),),
        },
        {
            "market_id": "m-a",
            "contract_semantics": "90m_3way",
            "outcome": "a",
            "fee_bps": 0.0,
            "bids": (pm.OrderbookLevel(price=0.2380, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.2460, size_usdc=800.0),),
        },
    ]
    syn = pmr.synthesize_90m_3way_group(
        markets, fair_probs_90m={"h": 0.5600, "d": 0.2300, "a": 0.2100}
    )
    assert syn.comparable_to_90m_had is True
    home_q = next(q for q in syn.outcomes if q.outcome == "h")
    assert home_q.net_edge_500 == 0.022  # 0.5600 - 0.5380 = +2.20pp
    assert home_q.no_vwap_500 == 0.47  # 1 - 0.5300 = 0.4700
    assert home_q.split_others_vwap_500 == 0.492  # 0.2460 + 0.2460 = 0.4920
    assert home_q.complement_savings_pp == 2.2
    assert home_q.best_complement_route == "buy_no"

    # 2000 USDC exceeds 800 USDC top-5 depth -> partial_depth=True
    band_2000 = next(b for b in syn.overround_ladder if b.notional_usdc == 2000.0)
    assert band_2000.partial_depth is True

    # Lead-lag: Pinnacle jump +2.4pp at T-180s, PM follows >50% at T-45s => 135.0s
    as_of = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
    lag_s, status = pmr.compute_sharp_lead_lag(
        sharp_points=[
            (as_of - timedelta(seconds=300), 0.536),
            (as_of - timedelta(seconds=180), 0.560),
        ],
        pm_points=[
            (as_of - timedelta(seconds=240), 0.535),
            (as_of - timedelta(seconds=45), 0.550),
        ],
        as_of_utc=as_of,
    )
    assert status == "followed"
    assert lag_s == 135.0

    # Semantic hard lock: to_advance -> comparable=False, net_edge=None
    locked = pmr.synthesize_90m_3way_group(
        [
            {
                "market_id": "m-adv",
                "contract_semantics": "to_advance",
                "outcome": None,
                "bids": (pm.OrderbookLevel(price=0.50, size_usdc=500.0),),
                "asks": (pm.OrderbookLevel(price=0.52, size_usdc=500.0),),
            }
        ],
        fair_probs_90m={"h": 0.56},
    )
    assert locked.comparable_to_90m_had is False
    assert locked.best_net_edge_500 is None


def test_ex5_heteroskedastic_sigma_and_non_core_anchor_gate() -> None:
    """Ex-5: σ_p scales with tier & non_core soft_only is hard-rejected."""
    now = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    assert classify_competition_liquidity_tier("英超") == "tier1"
    assert classify_competition_liquidity_tier("欧冠") == "tier1"
    assert classify_competition_liquidity_tier("英冠") == "corpus_secondary"
    assert classify_competition_liquidity_tier("瑞典超") == "corpus_secondary"
    assert classify_competition_liquidity_tier("日职") == "corpus_secondary"
    assert classify_competition_liquidity_tier("泰乙") == "non_core"

    quotes = (
        Book1X2Quote(
            bookmaker_id="srct:1x2:177",
            home_odds=1.95,
            draw_odds=3.40,
            away_odds=3.90,
            observed_at=now - timedelta(minutes=5),
        ),
    )
    k_t1 = solve_pricing_kernel(
        MarketQuotesBundle("f1", now, quotes_1x2=quotes, competition_tier="tier1")
    )
    k_sec = solve_pricing_kernel(
        MarketQuotesBundle(
            "f2", now, quotes_1x2=quotes, competition_tier="corpus_secondary"
        )
    )
    k_nc = solve_pricing_kernel(
        MarketQuotesBundle("f3", now, quotes_1x2=quotes, competition_tier="non_core")
    )
    assert k_t1 is not None
    assert k_sec is not None
    assert k_nc is not None
    assert k_t1.sigma_p < k_sec.sigma_p < k_nc.sigma_p

    # Non-core without sharp anchor must be rejected even if allow_soft_anchor=True
    dec = evaluate_selection_admission(
        SelectionCandidate(
            fixture_id="99",
            market_code="had",
            selection_code="h",
            odds=2.50,
            p_point=0.50,
            sigma_p=0.0675,
            decision_clock=now,
            quote_observed_at=now,
            anchor_tier="soft_only",
            competition_tier="non_core",
        ),
        allow_soft_anchor=True,
    )
    assert dec.admitted is False
    assert "non_core_missing_sharp_anchor" in dec.reason_codes


def test_ex6_companion_leg_recommender() -> None:
    """A near-zero negative leg is excluded even with a profitable joint estimate."""
    primary = CompanionPrimaryLeg(
        fixture_id=11,
        business_date="2026-12-27",
        market_code="hhad",
        selection_code="h",
        odds=1.92,
        p_conservative=0.555,
        goal_line=-1.0,
    )
    pool = [
        CompanionPoolOption(
            fixture_id=14,
            match_code="周六014",
            business_date="2026-12-27",
            home_team="队X主",
            away_team="队X客",
            kickoff_utc="2026-12-27T14:00:00+00:00",
            market_code="had",
            selection_code="h",
            odds=1.48,
            p_conservative=0.665,
        ),
        CompanionPoolOption(
            fixture_id=18,
            match_code="周六018",
            business_date="2026-12-27",
            home_team="队Y主",
            away_team="队Y客",
            kickoff_utc="2026-12-27T15:00:00+00:00",
            market_code="had",
            selection_code="a",
            odds=3.80,
            p_conservative=0.215,
        ),
        CompanionPoolOption(
            fixture_id=20,
            match_code="周六020",
            business_date="2026-12-27",
            home_team="队Z主",
            away_team="队Z客",
            kickoff_utc="2026-12-27T16:00:00+00:00",
            market_code="had",
            selection_code="h",
            odds=1.75,
            p_conservative=0.65,
            adverse_selection_trap=True,
        ),
    ]
    ranked = rank_companion_legs(primary, pool, stake=200.0, mode="paper")
    assert ranked == []
    from dataclasses import replace

    ranked = rank_companion_legs(
        primary, [replace(pool[0], p_conservative=0.69)], stake=200.0, mode="paper"
    )
    assert len(ranked) == 1
    assert ranked[0].option.fixture_id == 14
    assert ranked[0].joint_after_tax_ev_lower == round(0.555 * 0.69 * (5.68 / 2) - 1, 4)
    assert ranked[0].shifts_tax_group is False

    # With explicit (p_hat, sigma_p), joint_parlay_uncertainty avoids double penalty
    import math

    pri_u = replace(primary, p_hat=0.585, sigma_p=0.02)
    opt_u = replace(pool[0], p_conservative=0.69, p_hat=0.72, sigma_p=0.02)
    ranked_u = rank_companion_legs(pri_u, [opt_u], stake=200.0, mode="paper")
    assert len(ranked_u) == 1
    expected_joint = 0.585 * 0.72 - 1.5 * math.hypot(0.72 * 0.02, 0.585 * 0.02)
    assert math.isclose(
        ranked_u[0].joint_p_conservative, round(expected_joint, 6), abs_tol=1e-6
    )
    assert ranked_u[0].joint_p_conservative > 0.555 * 0.69


def test_md03_notes_and_ex7_pit_sentinel(tmp_path: Path) -> None:
    """MD-03 RPO=0 notes append-only + Ex-7 PIT sentinel hides data at as_of + 1s."""
    db_path = tmp_path / "workstation.sqlite"
    conn = connect(db_path)
    migrate(conn)
    try:
        comp = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        h, a = _seed_team_pair(conn, "阿森纳", "利物浦")
        fid = fx_store.upsert_fixture(conn, comp, "2026-12-26T14:30:00+00:00", h, a)
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date="2026-12-26",
                code="周六001",
                is_single=True,
            ),
        )
        as_of_iso = "2026-12-26T13:15:00+00:00"
        future_iso = "2026-12-26T13:15:01+00:00"
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code="h",
                source="sporttery",
                odds=2.00,
                captured_at="2026-12-26T13:00:00+00:00",
                observed_at="2026-12-26T13:00:00+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "research.sqlite",
        corpus_root=tmp_path / "corpus",
    )
    with TestClient(create_app(settings=settings)) as client:
        # Post a note and verify read
        n1 = client.post(
            f"/api/v1/fixtures/{fid}/notes",
            json={"note_kind": "prematch", "body": "主力中卫复出"},
        )
        assert n1.status_code == 201
        notes_live = client.get(f"/api/v1/fixtures/{fid}/notes")
        assert notes_live.status_code == 200
        assert len(notes_live.json()) == 1
        assert notes_live.json()[0]["body"] == "主力中卫复出"

        # Historical snapshot before future jump + result
        before_r = client.get(
            f"/api/v1/fixtures/{fid}/research", params={"as_of": as_of_iso}
        )
        assert before_r.status_code == 200
        assert before_r.json()["jc_odds"]["h"] == 2.00
        assert before_r.json()["home_goals"] is None

        # Insert future odds jump + draw result at as_of + 1s
        conn2 = connect(db_path)
        try:
            fx_store.insert_odds_snapshot(
                conn2,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code="h",
                    source="sporttery",
                    odds=1.35,
                    captured_at=future_iso,
                    observed_at=future_iso,
                ),
            )
            rs_store.upsert_draw_result(
                conn2,
                DrawResultInput(
                    fixture_id=fid,
                    home_goals=2,
                    away_goals=1,
                    source="sporttery",
                    published_at=future_iso,
                ),
            )
            conn2.commit()
        finally:
            conn2.close()

        after_r = client.get(
            f"/api/v1/fixtures/{fid}/research", params={"as_of": as_of_iso}
        )
        assert after_r.status_code == 200
        assert after_r.json()["jc_odds"] == before_r.json()["jc_odds"]
        assert after_r.json()["home_goals"] is None
        assert after_r.json()["timeline"] == before_r.json()["timeline"]


def test_review_regressions_pm_split_partial_and_companion_asof(
    tmp_path: Path,
) -> None:
    """Review regressions: PM split route, partial null edge, fees, companion as_of."""
    markets = [
        {
            "market_id": "m-h",
            "contract_semantics": "90m_3way",
            "outcome": "h",
            "fee_bps": 100.0,
            # Only 200 USDC ask depth -> partial at 500 USDC => net_edge_500 is None
            "bids": (pm.OrderbookLevel(price=0.50, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.52, size_usdc=200.0),),
        },
        {
            "market_id": "m-d",
            "contract_semantics": "90m_3way",
            "outcome": "d",
            "fee_bps": 100.0,
            "bids": (pm.OrderbookLevel(price=0.22, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.23, size_usdc=800.0),),
        },
        {
            "market_id": "m-a",
            "contract_semantics": "90m_3way",
            "outcome": "a",
            "fee_bps": 100.0,
            "bids": (pm.OrderbookLevel(price=0.22, size_usdc=800.0),),
            "asks": (pm.OrderbookLevel(price=0.23, size_usdc=800.0),),
        },
    ]
    syn = pmr.synthesize_90m_3way_group(
        markets, fair_probs_90m={"h": 0.60, "d": 0.20, "a": 0.20}
    )
    home_q = next(q for q in syn.outcomes if q.outcome == "h")
    # Partial ask fill at 500 USDC -> net_edge_500 must be suppressed (None)
    assert home_q.yes_full_500 is False
    assert home_q.net_edge_500 is None
    # no_eff = 0.50 + 0.01 = 0.51; split_eff = 0.46 + 0.02 = 0.48 => split +3.00pp
    assert home_q.best_complement_route == "split"
    assert home_q.complement_savings_pp == 3.0

    # Companion legs API accepts historical as_of without throwing and returns empty
    db_path = tmp_path / "comp.sqlite"
    conn = connect(db_path)
    migrate(conn)
    conn.close()
    settings = Settings(
        db_path=db_path,
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings=settings)) as client:
        resp = client.post(
            "/api/v1/bets/companion-legs",
            json={
                "primary": {
                    "fixture_id": 1,
                    "market_code": "had",
                    "selection_code": "h",
                    "odds": 1.92,
                    "p_conservative": 0.55,
                },
                "stake": 100,
                "mode": "paper",
                "as_of": "2026-11-01T12:00:00Z",
                "top_k": 3,
            },
        )
        # Unversioned client price/probability cannot authorize a primary leg.
        assert resp.status_code == 422
