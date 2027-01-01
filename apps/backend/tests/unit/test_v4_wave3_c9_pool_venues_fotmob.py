"""Wave 3 Ticket 09 (Ex-C9): pool 98 rollover, reference.venues, FotMob linker."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from goalx_backend import db, tasks
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, venues
from goalx_backend.data import pool as pool_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import weather, zucai_official
from goalx_backend.evaluation import challenge
from goalx_backend.main import create_app
from goalx_backend.models import Tier


def _make_sfc_response(
    *, period_no: str = "27002", pool_balance: str = "18,650,000"
) -> dict[str, object]:
    return {
        "success": True,
        "value": {
            "sfcMatch": {
                "lotteryDrawNum": period_no,
                "lotterySaleEndtime": "2027-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": 1,
                        "infohubMatchId": "1001",
                        "matchName": "英超",
                        "startTime": "2027-01-09 23:00:00",
                        "masterTeamAllName": "阿森纳",
                        "guestTeamAllName": "切尔西",
                    }
                ],
                "lastPoolDraw": {
                    "lotteryDrawNum": "27001",
                    "lotteryDrawTime": "2027-01-05",
                    "totalSaleAmount": "38,500,000",
                    "poolBalanceAfterDraw": pool_balance,
                    "prizeLevelList": [
                        {
                            "prizeLevel": "一等奖",
                            "stakeCount": "2",
                            "stakeAmount": "5,000,000",
                            "totalPrizeamount": "10,000,000",
                        }
                    ],
                },
            }
        },
    }


def _make_bqc_response(period_no: str = "27005") -> dict[str, object]:
    return {
        "success": True,
        "value": {
            "bqcMatch": {
                "lotteryDrawNum": period_no,
                "lotterySaleEndtime": "2027-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": i,
                        "infohubMatchId": str(2000 + i),
                        "matchName": "英超",
                        "startTime": "2027-01-09 23:00:00",
                        "masterTeamAllName": f"主队{i}",
                        "guestTeamAllName": f"客队{i}",
                    }
                    for i in range(1, 7)
                ],
            }
        },
    }


def _make_jqc_response(period_no: str = "27003") -> dict[str, object]:
    return {
        "success": True,
        "value": {
            "jqcMatch": {
                "lotteryDrawNum": period_no,
                "lotterySaleEndtime": "2027-01-09 22:00:00",
                "matchList": [
                    {
                        "matchNum": i,
                        "infohubMatchId": str(3000 + i),
                        "matchName": "德甲",
                        "startTime": "2027-01-09 23:00:00",
                        "masterTeamAllName": f"J主{i}",
                        "guestTeamAllName": f"J客{i}",
                    }
                    for i in range(1, 5)
                ],
            }
        },
    }


def test_pool_98_sync_rollover_carryover_and_manual_protection(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Ex-C9.1: 90/94/98 sync, ¥18.65M rollover carryover, manual override guard."""
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    conn = db.connect(settings.db_path)
    db.migrate(conn)

    def _handler(request: httpx.Request) -> httpx.Response:
        param = request.url.params.get("param", "")
        if param.startswith("90,"):
            return httpx.Response(200, json=_make_sfc_response())
        if param.startswith("94,"):
            return httpx.Response(200, json=_make_jqc_response())
        if param.startswith("98,"):
            return httpx.Response(200, json=_make_bqc_response())
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        stats = zucai_official.sync_current(conn, settings, client)
    assert "27002" in stats.period_nos
    assert "27003" in stats.period_nos
    assert "27005" in stats.period_nos

    pid_14 = pool_store.pool_period_id(conn, "ttt14", "27002")
    pid_98 = pool_store.pool_period_id(conn, "htft6", "27005")
    assert pid_14 is not None
    assert pid_98 is not None
    state_14 = pool_store.pool_state_for_period(conn, pid_14)
    assert state_14 is not None
    assert state_14["rollover_in"] == pytest.approx(18_650_000.0)

    # SalesVolumePrior produces realistic weekend ttt14 estimate boosted by rollover.
    vol = pool_store.estimate_presale_sales_volume(
        "ttt14",
        sales_deadline_utc="2027-01-09T14:00:00+00:00",
        rollover_in=18_650_000.0,
    )
    assert vol.low_yuan < vol.median_yuan < vol.high_yuan
    assert vol.median_yuan > 42_000_000.0

    # Pre-sale API activation (Ex-C9.1): 14 matches + public shares -> active & EV
    pool_store.replace_pool_matches(
        conn,
        pid_14,
        [
            pool_store.PoolMatchInput(
                match_seq=i,
                source_match_id=f"10{i:02d}",
                league="英超",
                kickoff_utc="2027-01-09T15:00:00+00:00",
                home_team=f"主队{i}",
                away_team=f"客队{i}",
                euro_odds=(2.0, 3.3, 3.7),
            )
            for i in range(1, 15)
        ],
    )
    pool_store.insert_public_shares(
        conn,
        pid_14,
        [
            pool_store.PoolShareInput(
                match_seq=i, shares={"3": 0.48, "1": 0.28, "0": 0.24}
            )
            for i in range(1, 15)
        ],
        origin="estimated",
        source="snap",
        captured_at="2027-01-01T00:00:00+00:00",
    )
    conn.commit()
    with TestClient(create_app(settings)) as api_client:
        detail = api_client.get("/api/v1/pool/periods/27002")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["pool_regime"] == "active"
        assert body["effective_return_ratio"] > 1.0
        assert body["sales_volume_prior"]["median_yuan"] == pytest.approx(
            42_042_600.0, rel=0.05
        )
        ev_resp = api_client.post(
            "/api/v1/pool/evaluate-slip",
            json={
                "period_no": "27002",
                "market_code": "ttt14",
                "picks": {str(i): ["3"] for i in range(1, 15)},
            },
        )
        assert ev_resp.status_code == 200, ev_resp.text
        ev_body = ev_resp.json()
        assert ev_body["valuation_model"] == "actuarial"
        assert ev_body["fund_1_base"] > 35_000_000.0

        # Manual override via POST /api/v1/pool-states must survive sync_current.
        override = api_client.post(
            "/api/v1/pool-states",
            json={
                "period_no": "27002",
                "market_code": "ttt14",
                "rollover_in": 25_000_000.0,
                "source": "manual",
            },
        )
        assert override.status_code == 201, override.text
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        zucai_official.sync_current(conn, settings, client)
    state_after = pool_store.pool_state_for_period(conn, pid_14)
    assert state_after is not None
    assert state_after["rollover_in"] == pytest.approx(25_000_000.0)

    # Fault isolation: game 98 failure does not break 90/94 sync.
    def _handler_bqc_down(request: httpx.Request) -> httpx.Response:
        param = request.url.params.get("param", "")
        if param.startswith("98,"):
            return httpx.Response(503)
        return _handler(request)

    with httpx.Client(transport=httpx.MockTransport(_handler_bqc_down)) as client:
        stats_iso = zucai_official.sync_current(conn, settings, client)
    assert "27002" in stats_iso.period_nos
    assert "27003" in stats_iso.period_nos
    assert "bqc" in stats_iso.empty_markets
    conn.close()


def test_reference_venues_unified_registry_and_archive_extract(
    tmp_path: Path,
) -> None:
    """Ex-C9.2: reference.venues seeded, deduplicated, zero-network archive scan."""
    conn = db.connect(tmp_path / "goalx.db")
    db.migrate(conn)
    count = conn.execute("SELECT COUNT(*) FROM venues").fetchone()[0]
    assert count == len(venues.CANONICAL_VENUES)
    assert len(weather.STADIUM_REGISTRY) == len(venues.CANONICAL_VENUES)

    rec = venues.resolve_venue("阿森纳", conn=conn)
    assert rec is not None
    assert rec.venue_id == "emirates"
    assert rec.stadium_cluster

    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    hid = fx_store.upsert_team(conn, "阿森纳")
    aid = fx_store.upsert_team(conn, "切尔西")
    fid = fx_store.upsert_fixture(conn, comp_id, "2027-01-10T15:00:00+00:00", hid, aid)
    assert venues.resolve_fixture_stadium_cluster(conn, fid) == rec.stadium_cluster

    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(
        "srct",
        "match_detail",
        [
            {
                "provider": "srct",
                "dataset": "match_detail",
                "sid": "1",
                "fetched_at": "2027-01-01T00:00:00+00:00",
                "parser_version": "v1",
                "raw_sha": "a" * 64,
                "payload": {"venue": "Emirates Stadium"},
            },
            {
                "provider": "srct",
                "dataset": "match_detail",
                "sid": "2",
                "fetched_at": "2027-01-01T00:00:00+00:00",
                "parser_version": "v1",
                "raw_sha": "b" * 64,
                "payload": {"venue": "Unknown Park"},
            },
        ],
    )
    rep = venues.extract_venues_from_srct_archive(store, conn)
    assert rep == {"unique_labels": 2, "matched": 1, "unmatched": 1}

    # Pre-match bronze dataset is also scanned via O(1) index lookup.
    store.append_bronze(
        "srct",
        "match_detail_prematch",
        [
            {
                "provider": "srct",
                "dataset": "match_detail_prematch",
                "sid": "3",
                "fetched_at": "2027-01-01T00:00:00+00:00",
                "parser_version": "v1",
                "raw_sha": "c" * 64,
                "payload": {"meta": {"venue": "皮斯胡安球场"}},
            }
        ],
    )
    rep_both = venues.extract_venues_from_srct_archive(store, conn)
    assert rep_both == {"unique_labels": 3, "matched": 2, "unmatched": 1}

    # Chinese stadium aliases resolve cleanly with zero normalized key collisions.
    seen_keys: dict[str, str] = {}
    for item in venues.CANONICAL_VENUES:
        for key in (item.venue_id, item.name, *item.aliases):
            norm = key.strip().lower()
            assert norm not in seen_keys or seen_keys[norm] == item.venue_id, (
                f"alias collision on {norm!r}: {seen_keys[norm]} vs {item.venue_id}"
            )
            seen_keys[norm] = item.venue_id

    for label, expected_id in (
        ("酋长球场", "emirates"),
        ("朱塞佩·梅阿查球场", "san_siro"),
        ("阿姆斯特丹競技場", "johan_cruijff"),
        ("法兰基球场", "artemio_franchi"),
        ("皮斯胡安球场", "sanchez_pizjuan"),
    ):
        hit = venues.resolve_venue(label, conn=conn)
        assert hit is not None
        assert hit.venue_id == expected_id

    # seed_canonical_venues updates stale registry rows but preserves manual rows.
    conn.execute("UPDATE venues SET aliases_json = '[]' WHERE venue_id = 'emirates'")
    conn.execute(
        "UPDATE venues SET source = 'manual', aliases_json = '[\"custom-keep\"]' "
        "WHERE venue_id = 'anfield'"
    )
    venues.seed_canonical_venues(conn)
    emirates_aliases = conn.execute(
        "SELECT aliases_json FROM venues WHERE venue_id = 'emirates'"
    ).fetchone()[0]
    anfield_aliases = conn.execute(
        "SELECT aliases_json FROM venues WHERE venue_id = 'anfield'"
    ).fetchone()[0]
    assert "酋长球场" in emirates_aliases
    assert anfield_aliases == '["custom-keep"]'

    store.close()
    conn.close()


def test_fotmob_schedule_auto_linker_and_research_endogenous(tmp_path: Path) -> None:
    """Ex-C9.2: srct_en ±10m auto-link, ambiguous quarantine, /research endogenous."""
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "rs.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    conn = db.connect(settings.db_path)
    db.migrate(conn)
    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    hid = fx_store.upsert_team(conn, "阿森纳")
    aid = fx_store.upsert_team(conn, "切尔西")
    fid = fx_store.upsert_fixture(conn, comp_id, "2027-01-10T15:00:00+00:00", hid, aid)
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'srct_en', ?)",
        (hid, "Arsenal"),
    )
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'srct_en', ?)",
        (aid, "Chelsea"),
    )
    conn.commit()

    # End-to-end tasks.fotmob_sync auto-discovers link and fetches Silver lineups.
    def _fm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/matches"):
            return httpx.Response(
                200,
                json={
                    "leagues": [
                        {
                            "matches": [
                                {
                                    "id": "fm-9001",
                                    "home": {"name": "Arsenal"},
                                    "away": {"name": "Chelsea"},
                                    "status": {"utcTime": "2027-01-10T15:05:00Z"},
                                }
                            ]
                        }
                    ]
                },
            )
        if request.url.path.endswith("/matchDetails"):
            return httpx.Response(
                200,
                json={
                    "general": {"matchTimeUTC": "2027-01-10T15:00:00Z"},
                    "content": {
                        "lineup": {
                            "confirmed": False,
                            "homeTeam": {
                                "id": 9825,
                                "isPredicted": True,
                                "starters": [
                                    {"id": 1, "name": "Saka", "position": "RW"}
                                ],
                                "unavailable": [
                                    {
                                        "id": 2,
                                        "name": "Jesus",
                                        "unavailability": {"type": "injury"},
                                    }
                                ],
                            },
                            "awayTeam": {"id": 8455, "isPredicted": True},
                        }
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_fm_handler)) as fm_client:
        sync_out = tasks.fotmob_sync(
            settings=settings,
            client=fm_client,
            now=datetime(2027, 1, 10, 12, 0, tzinfo=UTC),
        )
    assert sync_out["auto_link"]["linked"] == 1
    assert sync_out["silver"]["lineup_rows"] == 1
    assert sync_out["silver"]["injury_rows"] == 1
    row = conn.execute(
        "SELECT source_match_id, status, method FROM source_match_links "
        "WHERE fixture_id = ? AND source = 'fotmob'",
        (fid,),
    ).fetchone()
    assert tuple(row) == ("fm-9001", "linked", "kickoff_exact")

    # Second fixture with 2 colliding candidates inside ±10m -> ambiguous
    hid2 = fx_store.upsert_team(conn, "曼城")
    aid2 = fx_store.upsert_team(conn, "利物浦")
    fid2 = fx_store.upsert_fixture(
        conn, comp_id, "2027-01-11T15:00:00+00:00", hid2, aid2
    )
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'srct_en', ?)",
        (hid2, "Man City"),
    )
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'srct_en', ?)",
        (aid2, "Liverpool"),
    )
    conn.commit()
    amb_st = mapping.auto_link_fotmob_schedule(
        conn,
        [
            {
                "id": "fm-a",
                "home_name": "Man City",
                "away_name": "Liverpool",
                "kickoff_utc": "2027-01-11T15:02:00Z",
            },
            {
                "id": "fm-b",
                "home_name": "Man City",
                "away_name": "Liverpool",
                "kickoff_utc": "2027-01-11T15:04:00Z",
            },
        ],
        tolerance_minutes=10,
    )
    assert amb_st["ambiguous"] == 1
    row2 = conn.execute(
        "SELECT source_match_id, status FROM source_match_links "
        "WHERE fixture_id = ? AND source = 'fotmob'",
        (fid2,),
    ).fetchone()
    assert tuple(row2) == (None, "ambiguous")
    conn.close()

    # /research surfaces endogenous_features (venue_name + stadium_cluster)
    with TestClient(create_app(settings)) as client:
        resp = client.get(f"/api/v1/fixtures/{fid}/research")
        assert resp.status_code == 200
        ef = resp.json()["endogenous_features"]
        assert ef is not None
        assert ef["venue_name"] == "Emirates Stadium"
        assert ef["stadium_cluster"]

    # challenge.assessment opt-in endogenous challenger toggle
    rep = challenge.assessment({}, {}, include_endogenous_challenger=True)
    assert rep["endogenous_challenger_enabled"] is True
    assert datetime(2027, 1, 10, tzinfo=UTC).year == 2027
