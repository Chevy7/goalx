"""Ticket 10 (Ex-E10) tests: causal Maker/Taker Markout replay & 3-venue routing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.evaluation.polymarket_markout import (
    MakerTakerReplayConfig,
    SharpTimelinePoint,
    replay_maker_taker_markout,
)


def _book(
    market_id: str,
    observed_at: datetime,
    bid: float,
    ask: float,
    *,
    size: float = 500.0,
) -> pm.OrderbookSnapshot:
    return pm.OrderbookSnapshot(
        market_id=market_id,
        observed_at=observed_at,
        bids=(pm.OrderbookLevel(price=bid, size_usdc=size),),
        asks=(pm.OrderbookLevel(price=ask, size_usdc=size),),
    )


def _trade(
    market_id: str,
    trade_id: str,
    side: str,
    price: float,
    size_usdc: float,
    traded_at: datetime,
) -> pm.PolymarketTradeRecord:
    return pm.PolymarketTradeRecord(
        market_id=market_id,
        trade_id=trade_id,
        side="sell" if side == "sell" else "buy",
        price=price,
        size_usdc=size_usdc,
        traded_at=traded_at,
    )


@pytest.mark.parametrize(
    ("cancel_latency", "reaction_delay"),
    [
        (0.0, 2.0),
        (-0.5, 2.0),
        (2.0, 0.0),
        (2.0, -1.0),
        (float("nan"), 2.0),
        (2.0, float("inf")),
    ],
)
def test_replay_rejects_non_positive_or_non_finite_latencies(
    cancel_latency: float, reaction_delay: float
) -> None:
    ko = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    cfg = MakerTakerReplayConfig(
        cancel_latency_seconds=cancel_latency,
        reaction_delay_seconds=reaction_delay,
    )
    with pytest.raises(ValueError, match="> 0"):
        replay_maker_taker_markout(
            market_id="mkt-ucl-1",
            kickoff_utc=ko,
            frames=[],
            trades=[],
            sharp_timeline=[],
            config=cfg,
        )


def test_ex_e10_maker_positive_markout_lineup_pull_and_latency_snipe() -> None:
    ko = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    market_id = "mkt-ucl-home"
    t_160 = ko - timedelta(minutes=160)
    t_150 = ko - timedelta(minutes=150)
    t_120 = ko - timedelta(minutes=120)
    t_80 = ko - timedelta(minutes=80)
    t_72 = ko - timedelta(minutes=72)
    t_55 = ko - timedelta(minutes=55)
    t_45 = ko - timedelta(minutes=45)

    # Fair = 0.505, edge buffer = 0.015 -> resting bid = floor_tick(0.490) = 0.49.
    sharp_timeline = [
        SharpTimelinePoint(
            observed_at=t_160,
            fair_prob=0.505,
            sharp_velocity_pp_per_15m=0.0,
            synchronous_sharp_count=0,
        ),
        # T-150m: sharp jumps -1.5pp in 60s -> velocity breaches threshold.
        SharpTimelinePoint(
            observed_at=t_150,
            fair_prob=0.490,
            sharp_velocity_pp_per_15m=-3.0,
            synchronous_sharp_count=2,
        ),
        # T-120m: market stabilizes back to fair = 0.505.
        SharpTimelinePoint(
            observed_at=t_120,
            fair_prob=0.505,
            sharp_velocity_pp_per_15m=0.0,
            synchronous_sharp_count=0,
        ),
        # T-72m: inside [T-80m, T-55m] lineup window, striker injured (-6pp).
        SharpTimelinePoint(
            observed_at=t_72,
            fair_prob=0.445,
            sharp_velocity_pp_per_15m=-6.0,
            synchronous_sharp_count=3,
        ),
        # T-55m: lineup window ends, but sharp velocity still elevated -> stay silent.
        SharpTimelinePoint(
            observed_at=t_55,
            fair_prob=0.440,
            sharp_velocity_pp_per_15m=-2.0,
            synchronous_sharp_count=1,
        ),
        # T-45m: stabilized -> allowed to re-quote (fair 0.440 -> bid 0.425 -> 0.42).
        SharpTimelinePoint(
            observed_at=t_45,
            fair_prob=0.440,
            sharp_velocity_pp_per_15m=0.0,
            synchronous_sharp_count=0,
        ),
    ]

    frames = [
        _book(market_id, t_160, 0.48, 0.51),
        _book(market_id, t_150, 0.48, 0.51),
        _book(market_id, t_150 + timedelta(seconds=10), 0.46, 0.49),
        _book(market_id, t_150 + timedelta(seconds=60), 0.45, 0.48),
        # T-120m: Bid 0.48 / Ask 0.51; +60s mid rises to 0.505 (0.495 / 0.515).
        _book(market_id, t_120, 0.48, 0.51),
        _book(market_id, t_120 + timedelta(seconds=10), 0.485, 0.51),
        _book(market_id, t_120 + timedelta(seconds=60), 0.495, 0.515),
        # Future frame beyond +60s must NOT be read for +60s markout.
        _book(market_id, t_120 + timedelta(seconds=90), 0.90, 0.92),
        # T-72m crash frames.
        _book(market_id, t_72, 0.43, 0.46),
        _book(market_id, t_72 + timedelta(seconds=10), 0.42, 0.45),
        _book(market_id, t_72 + timedelta(seconds=60), 0.42, 0.45),
        _book(market_id, t_45, 0.42, 0.45),
    ]

    trades = [
        # T-150m + 1.5s is STRICTLY inside cancel_latency=3.0s -> sniped fill!
        _trade(
            market_id,
            "tr-snipe-150",
            "sell",
            0.49,
            100.0,
            t_150 + timedelta(seconds=1.5),
        ),
        # T-150m + 3.5s is AFTER cancel effective -> must NOT fill.
        _trade(
            market_id,
            "tr-after-cancel-150",
            "sell",
            0.48,
            100.0,
            t_150 + timedelta(seconds=3.5),
        ),
        # T-120m + 5s: benign fill at 0.49 -> positive +60s markout!
        _trade(
            market_id,
            "tr-good-120",
            "sell",
            0.49,
            100.0,
            t_120 + timedelta(seconds=5),
        ),
        # T-72m crash inside [T-80m, T-55m]: MUST have 0 sniped fills!
        _trade(market_id, "tr-dump-72a", "sell", 0.48, 200.0, t_72),
        _trade(
            market_id,
            "tr-dump-72b",
            "sell",
            0.43,
            200.0,
            t_72 + timedelta(seconds=2),
        ),
        # T-55m still volatile -> silent, must NOT fill.
        _trade(
            market_id,
            "tr-vol-55",
            "sell",
            0.40,
            100.0,
            t_55 + timedelta(seconds=1),
        ),
    ]

    cfg = MakerTakerReplayConfig(
        cancel_latency_seconds=3.0,
        reaction_delay_seconds=5.0,
        lineup_pull_window_minutes=(80.0, 55.0),
        velocity_pull_threshold_pp_per_15m=1.5,
        taker_velocity_threshold_pp_per_15m=2.5,
        maker_edge_buffer=0.015,
        inventory_skew_per_1000_usdc=0.0,
        order_size_usdc=100.0,
        tick_size=0.01,
        taker_fee_bps=0.0,
        taker_notional_usdc=200.0,
    )
    summary = replay_maker_taker_markout(
        market_id=market_id,
        kickoff_utc=ko,
        frames=frames,
        trades=trades,
        sharp_timeline=sharp_timeline,
        config=cfg,
    )

    assert summary.status == "simulated"
    maker_fills = [f for f in summary.fills if f.mode == "maker"]
    assert [f.trade_id for f in maker_fills] == ["tr-snipe-150", "tr-good-120"]

    sniped = maker_fills[0]
    assert sniped.sniped is True
    assert sniped.trigger_reason == "sniped_during_cancel_latency"
    assert sniped.fill_price == pytest.approx(0.49)
    # Latest frame <= t_150 + 61.5s is t_150 + 60s (mid = 0.465).
    assert sniped.mid_60s == pytest.approx(0.465)
    assert sniped.markout_60s == pytest.approx(-0.025)

    good = maker_fills[1]
    assert good.sniped is False
    assert good.fill_price == pytest.approx(0.49)
    # Latest frame <= t_120 + 65s is t_120 + 60s (mid = 0.505); t_120+90s ignored!
    assert good.mid_60s == pytest.approx(0.505)
    assert good.markout_60s == pytest.approx(0.015)

    # Zero sniped fills during lineup window T-72m.
    assert all(f.filled_at < t_80 or f.filled_at >= t_45 for f in maker_fills)

    assert summary.maker.fill_count == 2
    assert summary.maker.sniped_fills == 1
    assert summary.maker.turnover_usdc == pytest.approx(200.0)
    assert summary.auto_pull_counts["sharp_velocity_auto_pull"] == 1
    assert summary.auto_pull_counts["lineup_window_auto_pull"] == 1
    pull_80 = next(
        p for p in summary.auto_pulls if p.reason == "lineup_window_auto_pull"
    )
    assert pull_80.triggered_at == t_80
    assert pull_80.effective_at == t_80 + timedelta(seconds=3.0)

    # Taker mode triggers at T-150m (-3.0pp) and T-72m (-6.0pp), executes at >= t+5s.
    taker_fills = [f for f in summary.fills if f.mode == "taker"]
    assert len(taker_fills) == 2
    assert taker_fills[0].side == "sell"
    assert taker_fills[0].filled_at >= t_150 + timedelta(seconds=5.0)
    assert taker_fills[0].fill_price == pytest.approx(0.46)
    assert taker_fills[1].side == "sell"
    assert taker_fills[1].filled_at >= t_72 + timedelta(seconds=5.0)
    assert taker_fills[1].fill_price == pytest.approx(0.42)


def test_replay_returns_insufficient_tape_when_empty() -> None:
    ko = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    summary = replay_maker_taker_markout(
        market_id="mkt-empty",
        kickoff_utc=ko,
        frames=[],
        trades=[],
        sharp_timeline=[],
    )
    assert summary.status == "insufficient_tape"
    assert summary.maker.fill_count == 0
    assert summary.taker.fill_count == 0
    assert summary.fills == ()
    assert summary.auto_pulls == ()


def test_replay_filters_post_kickoff_sharp_quotes() -> None:
    """Post-kickoff sharp jump sentinel must not alter maker/taker replay outputs."""
    ko = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    mid = "mkt-pit-ko"
    t_120 = ko - timedelta(minutes=120)
    t_100 = ko - timedelta(minutes=100)
    t_post = ko + timedelta(minutes=5)

    pre_sharp = [
        SharpTimelinePoint(
            observed_at=t_120, fair_prob=0.50, sharp_velocity_pp_per_15m=0.0
        ),
        SharpTimelinePoint(
            observed_at=t_100, fair_prob=0.50, sharp_velocity_pp_per_15m=0.0
        ),
    ]
    with_post_jump = [
        *pre_sharp,
        SharpTimelinePoint(
            observed_at=t_post,
            fair_prob=0.85,
            sharp_velocity_pp_per_15m=20.0,
            synchronous_sharp_count=3,
        ),
    ]
    frames = [
        _book(mid, t_120, 0.48, 0.52),
        _book(mid, t_100, 0.48, 0.52),
        _book(mid, t_post, 0.48, 0.52),
        _book(mid, t_post + timedelta(seconds=10), 0.49, 0.53),
    ]
    trades = [
        _trade(mid, "tr-post", "sell", 0.49, 100.0, t_post + timedelta(seconds=1)),
    ]
    cfg = MakerTakerReplayConfig(
        cancel_latency_seconds=3.0,
        reaction_delay_seconds=2.0,
        velocity_pull_threshold_pp_per_15m=1.5,
        taker_velocity_threshold_pp_per_15m=2.0,
    )
    base = replay_maker_taker_markout(
        market_id=mid,
        kickoff_utc=ko,
        frames=frames,
        trades=trades,
        sharp_timeline=pre_sharp,
        config=cfg,
    )
    polluted = replay_maker_taker_markout(
        market_id=mid,
        kickoff_utc=ko,
        frames=frames,
        trades=trades,
        sharp_timeline=with_post_jump,
        config=cfg,
    )
    assert polluted == base
    assert polluted.auto_pull_counts["sharp_velocity_auto_pull"] == 0
    assert polluted.taker.fill_count == 0


def test_replay_quote_both_sides_and_taker_fee_deduction() -> None:
    ko = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    mid = "mkt-both-sides"
    t_160 = ko - timedelta(minutes=160)
    t_150 = ko - timedelta(minutes=150)

    sharp_timeline = [
        SharpTimelinePoint(
            observed_at=t_160, fair_prob=0.50, sharp_velocity_pp_per_15m=0.0
        ),
        SharpTimelinePoint(
            observed_at=t_150,
            fair_prob=0.53,
            sharp_velocity_pp_per_15m=3.0,
            synchronous_sharp_count=2,
        ),
    ]
    frames = [
        _book(mid, t_160, 0.48, 0.52),
        _book(mid, t_150, 0.48, 0.52),
        _book(mid, t_150 + timedelta(seconds=2), 0.51, 0.53),
        _book(mid, t_150 + timedelta(seconds=60), 0.54, 0.56),
    ]
    trades = [
        # Passive ask = ceil_tick(0.50 + 0.015) = 0.52; opposing buy hits in latency.
        _trade(
            mid,
            "tr-ask-snipe",
            "buy",
            0.52,
            100.0,
            t_150 + timedelta(seconds=1.0),
        ),
    ]
    cfg = MakerTakerReplayConfig(
        cancel_latency_seconds=3.0,
        reaction_delay_seconds=2.0,
        velocity_pull_threshold_pp_per_15m=1.5,
        taker_velocity_threshold_pp_per_15m=2.0,
        maker_edge_buffer=0.015,
        inventory_skew_per_1000_usdc=0.0,
        order_size_usdc=100.0,
        taker_notional_usdc=100.0,
        taker_fee_bps=50.0,  # 0.005 fee rate
        quote_both_sides=True,
        closing_fair_prob=0.55,
    )
    summary = replay_maker_taker_markout(
        market_id=mid,
        kickoff_utc=ko,
        frames=frames,
        trades=trades,
        sharp_timeline=sharp_timeline,
        config=cfg,
    )
    maker_fills = [f for f in summary.fills if f.mode == "maker"]
    assert len(maker_fills) == 1
    assert maker_fills[0].side == "sell"
    assert maker_fills[0].sniped is True
    assert maker_fills[0].fill_price == pytest.approx(0.52)
    # Sell markout is sign-flipped: fill_price - mid_60s = 0.52 - 0.55 = -0.03.
    assert maker_fills[0].markout_60s == pytest.approx(-0.03)
    assert maker_fills[0].markout_close == pytest.approx(0.52 - 0.55)

    taker_fills = [f for f in summary.fills if f.mode == "taker"]
    assert len(taker_fills) == 1
    assert taker_fills[0].side == "buy"
    assert taker_fills[0].fill_price == pytest.approx(0.53)
    assert taker_fills[0].fee_cost == pytest.approx(0.005)
    # Buy markout net of fee: (0.55 - 0.53) - 0.005 = 0.015.
    assert taker_fills[0].markout_60s == pytest.approx(0.015)
    assert taker_fills[0].markout_close == pytest.approx(0.015)


def test_markout_lab_api_empty_and_validation(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend.config import Settings
    from goalx_backend.main import create_app

    settings = Settings(
        db_path=tmp_path / "goalx.sqlite",
        corpus_root=tmp_path / "corpus",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        # Honest empty tape
        resp = client.get("/api/v1/polymarket/markout-lab")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "insufficient_tape"
        assert body["fills"] == []
        assert body["maker"]["fill_count"] == 0
        assert body["taker"]["fill_count"] == 0
        assert body["recorded_frame_count"] == 0
        assert body["recorded_trade_count"] == 0

        # Non-positive latencies rejected at HTTP boundary
        assert (
            client.get(
                "/api/v1/polymarket/markout-lab",
                params={"cancel_latency_seconds": 0},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/polymarket/markout-lab",
                params={"reaction_delay_seconds": -1},
            ).status_code
            == 422
        )
        # Naive timestamp rejected
        assert (
            client.get(
                "/api/v1/polymarket/markout-lab",
                params={"as_of": "2026-12-31T12:00:00"},
            ).status_code
            == 422
        )


def _seed_three_venue_fixture(tmp_path) -> tuple[object, int, datetime]:
    import json

    from goalx_backend.config import Settings
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.data import pool as pool_store
    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.db import connect as db_connect
    from goalx_backend.db import migrate
    from goalx_backend.models import MatchCodeInput, SaleStatusInput, SnapshotInput

    db_path = tmp_path / "goalx.sqlite"
    corpus_root = tmp_path / "corpus"
    settings = Settings(db_path=db_path, corpus_root=corpus_root)
    now = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    ko = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)

    conn = db_connect(db_path)
    try:
        migrate(conn)
        comp_id = fx_store.upsert_competition(conn, "德甲")
        home_id = fx_store.upsert_team(conn, "拜仁")
        away_id = fx_store.upsert_team(conn, "多特")
        fid = fx_store.upsert_fixture(conn, comp_id, ko.isoformat(), home_id, away_id)
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date="2026-12-31",
                code="周四001",
                source_match_id="123456",
                is_single=False,
            ),
        )
        fx_store.append_sale_status(
            conn,
            SaleStatusInput(
                fixture_id=fid,
                market_code="had",
                sale_state="on_sale",
                single_eligible=False,
                observed_at=now.isoformat(),
                source_updated_at=now.isoformat(),
            ),
        )
        for sel, odds in (("h", 1.72), ("d", 3.90), ("a", 4.10)):
            fx_store.insert_odds_snapshot(
                conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=sel,
                    source="sporttery",
                    odds=odds,
                    captured_at=now.isoformat(),
                    observed_at=now.isoformat(),
                    source_updated_at=now.isoformat(),
                ),
            )
        for sel, odds in (("h", 3.75), ("d", 3.60), ("a", 1.75)):
            fx_store.insert_odds_snapshot(
                conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="hhad",
                    selection_code=sel,
                    source="sporttery",
                    odds=odds,
                    captured_at=now.isoformat(),
                    observed_at=now.isoformat(),
                    source_updated_at=now.isoformat(),
                    meta={"goal_line": "-1"},
                ),
            )
        pid = pool_store.upsert_pool_period(
            conn, "pick9", "26190", (ko - timedelta(hours=1)).isoformat()
        )
        pool_store.replace_pool_matches(
            conn,
            pid,
            [
                pool_store.PoolMatchInput(
                    match_seq=3,
                    source_match_id="123456",
                    league="德甲",
                    kickoff_utc=ko.isoformat(),
                    home_team="拜仁",
                    away_team="多特",
                    euro_odds=(None, None, None),
                )
            ],
        )
        pool_store.ingest_measured_public_shares(
            conn,
            pid,
            [
                pool_store.PoolShareInput(
                    match_seq=3, shares={"3": 0.35, "1": 0.32, "0": 0.33}
                )
            ],
            source="test_feed",
            captured_at=now.isoformat(),
            raw_payload_sha256="abc123def456",
        )
        forecast_payload = {
            "lambda_home": 1.65,
            "lambda_away": 1.55,
            "matrix": [[0.21, 0.38], [0.41, 0.0]],
        }
        conn.execute(
            """
            INSERT INTO forecasts(
                fixture_id, track, model_version, issued_at, content_hash, payload
            ) VALUES (?, 'ml', 'dc_v1', ?, 'hash-test-1', ?)
            """,
            (
                fid,
                (now - timedelta(minutes=30)).isoformat(),
                json.dumps(forecast_payload),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    store = CorpusStore(corpus_root)
    rules = (
        "90 minutes regular time plus stoppage time. "
        "Extra time and penalties do not count."
    )
    records = [
        pm.build_market_record(
            market_id=f"pm-{o}",
            title=title,
            rules_text=rules,
            observed_at=now,
            outcome=o,
        )
        for o, title in (
            ("h", "Bayern to win in 90 minutes"),
            ("d", "Draw in 90 minutes"),
            ("a", "Dortmund to win in 90 minutes"),
        )
    ]
    books = [
        pm.OrderbookSnapshot(
            market_id=mid,
            observed_at=now,
            bids=(pm.OrderbookLevel(price=bid, size_usdc=600.0),),
            asks=(pm.OrderbookLevel(price=ask, size_usdc=600.0),),
        )
        for mid, bid, ask in (
            ("pm-h", 0.40, 0.41),
            ("pm-d", 0.20, 0.21),
            ("pm-a", 0.35, 0.36),
        )
    ]
    pm.record_polymarket_snapshots(
        store,
        markets=records,
        orderbooks=books,
        trades=[],
        fixture_ids={"pm-h": fid, "pm-d": fid, "pm-a": fid},
        observed_at=now,
        disk_free_fn=lambda _p: 50 * 1024**3,
    )
    return settings, fid, now


def test_venue_routing_api_assembles_all_three_venues(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from goalx_backend.main import create_app

    settings, fid, now = _seed_three_venue_fixture(tmp_path)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        # 404 for unknown fixture
        assert client.get("/api/v1/fixtures/999999/venue-routing").status_code == 404
        # 422 for naive as_of
        assert (
            client.get(
                f"/api/v1/fixtures/{fid}/venue-routing",
                params={"as_of": "2026-12-31T10:00:00"},
            ).status_code
            == 422
        )
        # Valid call
        resp = client.get(
            f"/api/v1/fixtures/{fid}/venue-routing",
            params={"as_of": (now + timedelta(minutes=1)).isoformat()},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["fixture_id"] == fid
        assert data["jingcai"]["listed"] is True
        assert data["jingcai"]["cross_pool_route"] == "dominant_synthetic_route"
        assert data["jingcai"]["cross_pool_advantage_yuan"] > 0.0
        assert data["pool"]["listed"] is True
        assert "pick9" in data["pool"]["games"]
        assert data["pool"]["share_source"] == "measured"
        assert data["pool"]["anti_draw_verdict"] == "anti_draw_split_30"
        assert data["pool"]["recommended_digit_code"] == "30"
        assert data["polymarket"]["listed"] is True
        assert data["polymarket"]["comparable_to_90m_had"] is True
        # 0.41 + 0.21 + 0.36 = 0.98 -> merge_arb_edge = +0.02
        assert data["polymarket"]["merge_arb_edge"] == pytest.approx(0.02)

        # PIT isolation: before snapshot timestamp, polymarket should show unavailable
        early = client.get(
            f"/api/v1/fixtures/{fid}/venue-routing",
            params={"as_of": (now - timedelta(minutes=5)).isoformat()},
        )
        assert early.status_code == 200
        assert early.json()["polymarket"]["listed"] is False


def test_venue_routing_wires_kernel_tau_fair_probs_and_velocity_pull(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live wiring: tau<=2.15 shield, sharp fair_probs_90m, and velocity_pull."""
    import json
    import sqlite3

    from fastapi.testclient import TestClient

    from goalx_backend.data import pool as pool_store
    from goalx_backend.evaluation import live_pricing
    from goalx_backend.main import create_app
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    settings, fid, now = _seed_three_venue_fixture(tmp_path)
    # Seed a low-draw-share, high-draw-prob fixture (p_d=0.30, s_d=0.25 -> r_d=1.20)
    # which ONLY triggers anti_draw_shield when expected_total_goals <= 2.15 is passed
    # (because p_d=0.30 < 0.31 fallback threshold when expected_total_goals is None).
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        pid = pool_store.pool_period_id(conn, "pick9", "26190")
        assert pid is not None
        conn.execute(
            "DELETE FROM public_shares WHERE pool_period_id = ?",
            (pid,),
        )
        pool_store.ingest_measured_public_shares(
            conn,
            pid,
            [
                pool_store.PoolShareInput(
                    match_seq=3, shares={"3": 0.40, "1": 0.25, "0": 0.35}
                )
            ],
            source="test_feed_shield",
            captured_at=now.isoformat(),
            raw_payload_sha256="shield123",
        )
        forecast_payload = {
            "lambda_home": 1.0,
            "lambda_away": 1.0,
            "matrix": [[0.30, 0.34], [0.36, 0.0]],
        }
        conn.execute(
            "UPDATE forecasts SET payload = ? WHERE fixture_id = ?",
            (json.dumps(forecast_payload), fid),
        )
        conn.commit()
    finally:
        conn.close()

    sharp_had = {"h": 0.48, "d": 0.24, "a": 0.28}
    grid = [[0.0] * 11 for _ in range(11)]
    grid[1][0] = 0.48
    grid[0][0] = 0.24
    grid[0][1] = 0.28
    sharp_matrix = ScoreMatrix(
        grid=tuple(tuple(r) for r in grid), lam_home=0.48, lam_away=0.28
    )

    monkeypatch.setattr(
        live_pricing,
        "solve_fixture_routing_kernel",
        lambda *_a, **_kw: (sharp_had, sharp_matrix, 2.05, 1.8),
    )

    app = create_app(settings=settings)
    with TestClient(app) as client:
        # 120m before kickoff (outside [55, 80] lineup window) -> velocity_pull!
        resp = client.get(
            f"/api/v1/fixtures/{fid}/venue-routing",
            params={"as_of": (now + timedelta(minutes=1)).isoformat()},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["pool"]["anti_draw_verdict"] == "anti_draw_shield"
        assert data["polymarket"]["maker_status"] == "velocity_pull"
        # Sharp fair_probs_90m wired into synthesize_90m_3way_group -> net_edge_500 set
        assert data["polymarket"]["net_edge_500"] is not None
        assert data["polymarket"]["net_edge_500"] == pytest.approx(0.07, abs=1e-4)

        # Inside [55, 80] lineup window (ko is 18:00Z -> 16:50Z is 70m before ko)
        resp_lineup = client.get(
            f"/api/v1/fixtures/{fid}/venue-routing",
            params={"as_of": (now + timedelta(hours=6, minutes=50)).isoformat()},
        )
        assert resp_lineup.status_code == 200
        assert resp_lineup.json()["polymarket"]["maker_status"] == "lineup_window_pull"


def test_fixture_research_wires_sharp_score_matrix_to_derivatives(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_fixture_research passes sharp score_matrix to ou_90m/to_advance only."""
    from fastapi.testclient import TestClient

    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.evaluation import live_pricing
    from goalx_backend.main import create_app
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    settings, fid, now = _seed_three_venue_fixture(tmp_path)
    store = CorpusStore(settings.corpus_root)
    ou_rules = (
        "90 minutes regular time plus stoppage time. Over 2.5 total goals. "
        "Extra time and penalties do not count."
    )
    adv_rules = "Team to advance to the next round including extra time and penalties."
    out_rules = "Team to win the tournament outright."
    t1 = now + timedelta(seconds=10)
    extra_records = [
        pm.build_market_record(
            market_id="pm-ou-25",
            title="Bayern vs Dortmund Over 2.5 goals",
            rules_text=ou_rules,
            observed_at=t1,
            outcome=None,
        ),
        pm.build_market_record(
            market_id="pm-adv",
            title="Which team will advance: Bayern?",
            rules_text=adv_rules,
            observed_at=t1,
            outcome=None,
        ),
        pm.build_market_record(
            market_id="pm-out",
            title="Will Bayern win the Champions League champion title?",
            rules_text=out_rules,
            observed_at=t1,
            outcome=None,
        ),
    ]
    extra_books = [
        pm.OrderbookSnapshot(
            market_id=mid,
            observed_at=t1,
            bids=(pm.OrderbookLevel(price=0.44, size_usdc=600.0),),
            asks=(pm.OrderbookLevel(price=0.46, size_usdc=600.0),),
        )
        for mid in ("pm-ou-25", "pm-adv", "pm-out")
    ]
    pm.record_polymarket_snapshots(
        store,
        markets=extra_records,
        orderbooks=extra_books,
        trades=[],
        fixture_ids={"pm-ou-25": fid, "pm-adv": fid, "pm-out": fid},
        observed_at=t1,
        disk_free_fn=lambda _p: 50 * 1024**3,
    )
    store.close()

    grid = [[0.0] * 11 for _ in range(11)]
    grid[2][1] = 0.55  # 3 goals (> 2.5) and home win
    grid[1][0] = 0.25  # 1 goal (<= 2.5) and home win
    grid[1][1] = 0.20  # 2 goals (<= 2.5) and draw
    sharp_matrix = ScoreMatrix(
        grid=tuple(tuple(r) for r in grid), lam_home=0.48, lam_away=0.28
    )
    sharp_had = dict(sharp_matrix.had())

    monkeypatch.setattr(
        live_pricing,
        "solve_fixture_research_kernel",
        lambda *_a, **_kw: (sharp_had, sharp_matrix, 2.7, 0.4),
    )

    app = create_app(settings=settings)
    with TestClient(app) as client:
        resp = client.get(
            f"/api/v1/fixtures/{fid}/research",
            params={"as_of": (now + timedelta(minutes=1)).isoformat()},
        )
        assert resp.status_code == 200
        by_id = {m["market_id"]: m for m in resp.json()["polymarket_shadow"]}
        ou = by_id["pm-ou-25"]
        assert ou["contract_semantics"] == "ou_90m"
        assert ou["fair_contract_prob"] == pytest.approx(0.55, abs=1e-4)
        assert ou["net_edge"] == pytest.approx(0.09, abs=1e-4)
        assert ou["scoring_eligible"] is True

        adv = by_id["pm-adv"]
        assert adv["contract_semantics"] == "to_advance"
        assert adv["fair_contract_prob"] is not None
        assert adv["fair_prob_ci"] is not None
        assert adv["net_edge"] is not None
        assert adv["scoring_eligible"] is True

        # G2 = Option A: outright stays strictly diagnostic-only
        out = by_id["pm-out"]
        assert out["contract_semantics"] == "outright"
        assert out["net_edge"] is None
        assert out["scoring_eligible"] is False
