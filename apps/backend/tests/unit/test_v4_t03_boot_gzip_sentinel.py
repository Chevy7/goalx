"""Tests for v4 Ticket 03: pool summary/pagination, GZip/SSE, sentinel cache."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.db import connect, connect_research, migrate
from goalx_backend.main import create_app


def _make_app_client(tmp_path: Path) -> tuple[TestClient, Settings]:
    db_path = tmp_path / "workstation.sqlite"
    research_db_path = tmp_path / "reference.sqlite"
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


def _seed_pool_period(
    settings: Settings,
    *,
    period_no: str,
    market_code: str = "ttt14",
    kickoff_utc: str | None,
    sales_amount: float | None = 1_000_000.0,
    rollover_in: float | None = 500_000.0,
    prize_tiers: dict[str, object] | None = None,
) -> int:
    conn = connect(settings.db_path)
    cur = conn.execute(
        """
        INSERT INTO pool_periods (market_code, period_no, sales_deadline)
        VALUES (?, ?, ?)
        """,
        (market_code, period_no, kickoff_utc),
    )
    period_id = int(cur.lastrowid)
    if kickoff_utc is not None:
        conn.execute(
            """
            INSERT INTO pool_matches (
                pool_period_id, match_seq, source_match_id, league, kickoff_utc,
                home_team, away_team, euro_odds_h, euro_odds_d, euro_odds_a
            ) VALUES (?, 1, ?, '英超', ?, '阿森纳', '切尔西', 1.8, 3.6, 4.2)
            """,
            (period_id, f"sm-{period_no}-1", kickoff_utc),
        )
        conn.execute(
            """
            INSERT INTO public_shares (
                pool_period_id, match_seq, selection_code, share,
                origin, source, captured_at
            ) VALUES (
                ?, 1, '3', 0.55,
                'estimated', 'sporttery', '2026-12-29T00:00:00+00:00'
            )
            """,
            (period_id,),
        )
    if sales_amount is not None or rollover_in is not None or prize_tiers is not None:
        conn.execute(
            """
            INSERT INTO pool_states (
                pool_period_id, sales_amount, rollover_in, prize_tiers, published_at
            ) VALUES (?, ?, ?, ?, '2026-12-29T01:00:00+00:00')
            """,
            (
                period_id,
                sales_amount,
                rollover_in,
                json.dumps(prize_tiers, ensure_ascii=False)
                if prize_tiers is not None
                else None,
            ),
        )
    conn.commit()
    conn.close()
    return period_id


def test_pool_periods_summary_pagination_status_and_search(tmp_path: Path) -> None:
    client, settings = _make_app_client(tmp_path)
    now = datetime.now(UTC)
    future_iso = (now + timedelta(days=2)).isoformat(timespec="seconds")
    past_iso = (now - timedelta(days=5)).isoformat(timespec="seconds")

    # Seed 24001 (large prize_tiers), another finished, one on_sale, one unknown.
    big_tiers = {
        "source": "official",
        "bonus_yuan": 2_000_000.0,
        "blob": "x" * 20_000,
    }
    _seed_pool_period(
        settings,
        period_no="24001",
        kickoff_utc=past_iso,
        sales_amount=3_000_000.0,
        rollover_in=1_200_000.0,
        prize_tiers=big_tiers,
    )
    _seed_pool_period(
        settings,
        period_no="26100",
        kickoff_utc=past_iso,
        sales_amount=2_000_000.0,
        rollover_in=100_000.0,
        prize_tiers={"source": "agent"},
    )
    _seed_pool_period(
        settings,
        period_no="26101",
        kickoff_utc=future_iso,
        sales_amount=5_000_000.0,
        rollover_in=8_000_000.0,
        prize_tiers={
            "source": "official",
            "bonus_yuan": 500_000.0,
            "blob": "y" * 20_000,
        },
    )
    _seed_pool_period(
        settings,
        period_no="26102",
        kickoff_utc=None,
        sales_amount=None,
        rollover_in=None,
        prize_tiers=None,
    )

    # Omitted params keep backward compatibility (all 4 desc, prize_tiers expanded).
    resp_all = client.get("/api/v1/pool/periods")
    assert resp_all.status_code == 200
    all_rows = resp_all.json()
    assert [r["period_no"] for r in all_rows] == ["26102", "26101", "26100", "24001"]
    assert all_rows[1]["state"]["prize_tiers"]["blob"] == "y" * 20_000
    assert all_rows[1]["match_count"] == 1
    assert all_rows[1]["shares_captured_at"] == "2026-12-29T00:00:00+00:00"

    # Lightweight on-sale boot summary (< 10 KB, skips prize_tiers expansion).
    resp_boot = client.get(
        "/api/v1/pool/periods",
        params={"status": "on_sale", "limit": 1, "summary_only": True},
    )
    assert resp_boot.status_code == 200
    assert len(resp_boot.content) < 10_240
    boot_rows = resp_boot.json()
    assert len(boot_rows) == 1
    active = boot_rows[0]
    assert active["period_no"] == "26101"
    assert active["status"] == "on_sale"
    assert active["state"]["prize_tiers"] is None
    assert active["state"]["rollover_in"] == 8_000_000.0
    assert active["state"]["sales_amount"] == 5_000_000.0
    assert active["state"]["source"] == "official"
    assert active["bonus_yuan"] == 500_000.0
    assert active["pool_regime"] == "active"
    assert active["effective_return_ratio"] is not None

    # Pagination offset & status=finished
    resp_fin = client.get(
        "/api/v1/pool/periods",
        params={"status": "finished", "limit": 1, "offset": 1, "summary_only": True},
    )
    assert resp_fin.status_code == 200
    assert [r["period_no"] for r in resp_fin.json()] == ["24001"]

    # status=unknown
    resp_unk = client.get("/api/v1/pool/periods", params={"status": "unknown"})
    assert resp_unk.status_code == 200
    assert [r["period_no"] for r in resp_unk.json()] == ["26102"]

    # Historical substring search reaches 24001 (and escapes SQL LIKE wildcards)
    resp_q = client.get("/api/v1/pool/periods", params={"q": "24001"})
    assert resp_q.status_code == 200
    assert [r["period_no"] for r in resp_q.json()] == ["24001"]

    resp_pct = client.get("/api/v1/pool/periods", params={"q": "%"})
    assert resp_pct.status_code == 200
    assert resp_pct.json() == []


def test_gzip_compresses_large_json_and_exempts_sse_endpoints(tmp_path: Path) -> None:
    from fastapi.responses import StreamingResponse

    client, settings = _make_app_client(tmp_path)
    now = datetime.now(UTC)
    past_iso = (now - timedelta(days=2)).isoformat(timespec="seconds")
    _seed_pool_period(
        settings,
        period_no="26200",
        kickoff_utc=past_iso,
        prize_tiers={"source": "official", "blob": "a" * 8000},
    )

    # Large JSON (>= 1 KiB) with Accept-Encoding: gzip -> Content-Encoding: gzip
    resp_gz = client.get(
        "/api/v1/pool/periods",
        headers={"Accept-Encoding": "gzip"},
    )
    assert resp_gz.status_code == 200
    assert resp_gz.headers.get("content-encoding") == "gzip"
    assert resp_gz.json()[0]["period_no"] == "26200"

    # Small JSON (< 1 KiB) -> not gzipped
    resp_small = client.get("/healthz", headers={"Accept-Encoding": "gzip"})
    assert resp_small.status_code == 200
    assert resp_small.headers.get("content-encoding") is None

    # Register a synthetic SSE endpoint on the test app (> 1 KiB) and verify no gzip
    app = client.app
    assert app is not None

    @app.get("/api/v1/test-stream")
    def _stream() -> StreamingResponse:
        async def _gen():
            yield "data: " + ("x" * 2048) + "\n\n"

        return StreamingResponse(_gen(), media_type="text/event-stream")

    resp_sse = client.get("/api/v1/test-stream", headers={"Accept-Encoding": "gzip"})
    assert resp_sse.status_code == 200
    assert resp_sse.headers.get("content-encoding") is None
    assert "text/event-stream" in resp_sse.headers.get("content-type", "")

    # Non-/ask SSE route with Accept: */* + gzip is never compressed
    resp_sse_any = client.get(
        "/api/v1/test-stream",
        headers={"Accept": "*/*", "Accept-Encoding": "gzip"},
    )
    assert resp_sse_any.status_code == 200
    assert resp_sse_any.headers.get("content-encoding") is None
    assert "text/event-stream" in resp_sse_any.headers.get("content-type", "")

    # Request with Accept: text/event-stream on a /ask path is bypassed pre-GZip
    resp_accept = client.get(
        "/api/v1/pool/periods",
        headers={"Accept-Encoding": "gzip", "Accept": "text/event-stream"},
    )
    assert resp_accept.status_code == 200
    assert resp_accept.headers.get("content-encoding") is None


def test_ops_sentinel_watermark_cache_hit_and_invalidation(
    tmp_path: Path, monkeypatch
) -> None:
    from goalx_backend.data import jc_srct_identity, ops_sentinel

    client, settings = _make_app_client(tmp_path)
    ops_sentinel.reset_sentinel_cache()

    calls = 0
    real_queue = jc_srct_identity.list_adjudication_queue

    def _counting_queue(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_queue(*args, **kwargs)

    monkeypatch.setattr(jc_srct_identity, "list_adjudication_queue", _counting_queue)

    # First call: cold miss computes adjudication count once
    r1 = client.get("/api/v1/ops/sentinel")
    assert r1.status_code == 200
    assert r1.json()["pending_adjudications"] == 0
    assert calls == 1

    # Second call with identical watermarks: hits cache, does NOT re-scan catalog
    r2 = client.get("/api/v1/ops/sentinel")
    assert r2.status_code == 200
    assert r2.json()["pending_adjudications"] == 0
    assert calls == 1

    # Direct insert into jc_srct_catalog (without touching state) invalidates cache.
    rconn = connect_research(settings.research_db_path)
    rconn.execute(
        """
        INSERT INTO jc_srct_catalog (
            jc_match_id, sid, league_jc, league_srct, season,
            home_jc, away_jc, home_srct, away_srct,
            last_change_date, kickoff_date, method, tier, status, cause,
            score_check, strict, meta, built_at, confirmed_at
        ) VALUES (?, NULL, '英超', '英超', '2026-2027',
                  '阿森纳', '切尔西', NULL, NULL,
                  '2026-12-29', '2026-12-29', 'direct', 't1', 'miss', 'name_unresolved',
                  NULL, 0, '{}', '2026-12-29T10:00:00+00:00', NULL)
        """,
        ("jc-miss-001",),
    )
    rconn.commit()
    rconn.close()

    r3 = client.get("/api/v1/ops/sentinel")
    assert r3.status_code == 200
    assert r3.json()["pending_adjudications"] == 1
    assert calls == 2

    # Appending an adjudication row invalidates cache and resolves count -> 0.
    rconn = connect_research(settings.research_db_path)
    rconn.execute(
        """
        INSERT INTO jc_identity_adjudications (
            subject, kind, decision, sid, reason, evidence_ref, decided_by, decided_at
        ) VALUES (
            'jc-miss-001', 'catalog_link', 'defer', NULL,
            '待复核', 'ops-test', 'tester', '2026-12-29T11:00:00+00:00'
        )
        """
    )
    rconn.commit()
    rconn.close()

    r4 = client.get("/api/v1/ops/sentinel")
    assert r4.status_code == 200
    assert r4.json()["pending_adjudications"] == 0
    assert calls == 3

    # Fresh dynamic surfaces (build_publications) are ALWAYS merged even on cache hit
    conn = connect(settings.db_path)
    conn.execute(
        """
        INSERT INTO build_publications (dataset, status, ran_at, note, inputs, backlog)
        VALUES (
            'srct_silver_remat', 'failed', '2026-12-29T12:00:00+00:00',
            'boom', '{}', '{}'
        )
        """
    )
    conn.commit()
    conn.close()

    r5 = client.get("/api/v1/ops/sentinel")
    assert r5.status_code == 200
    assert r5.json()["overall_status"] == "alert"
    assert r5.json()["pending_adjudications"] == 0
    assert calls == 3


def test_ops_sentinel_watermark_detects_inplace_updates(
    tmp_path: Path, monkeypatch
) -> None:
    from goalx_backend.data import jc_srct_identity, ops_sentinel

    client, settings = _make_app_client(tmp_path)
    ops_sentinel.reset_sentinel_cache()

    calls = 0
    real_queue = jc_srct_identity.list_adjudication_queue

    def _counting_queue(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_queue(*args, **kwargs)

    monkeypatch.setattr(jc_srct_identity, "list_adjudication_queue", _counting_queue)

    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 1

    # Insert & in-place UPDATE team_aliases alias string.
    from goalx_backend.data import fixtures as fx_store

    conn = connect(settings.db_path)
    team_id = fx_store.upsert_team(conn, "阿森纳")
    conn.execute(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, 'manual', 'ARS')",
        (team_id,),
    )
    conn.commit()
    conn.close()
    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 2

    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE team_aliases SET alias = 'Arsenal' WHERE team_id = ?", (team_id,)
    )
    conn.commit()
    conn.close()
    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 3

    # Insert & in-place UPDATE fixtures kickoff_utc.
    comp_id = fx_store.upsert_competition(conn_tmp := connect(settings.db_path), "英超")
    away_id = fx_store.upsert_team(conn_tmp, "切尔西")
    fx_id = fx_store.upsert_fixture(
        conn_tmp, comp_id, "2026-12-30T15:00:00+00:00", team_id, away_id
    )
    conn_tmp.execute(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, status, method,
            confirmed_at, mapped_at
        ) VALUES (?, 'srct', '12345', 'linked', 'manual',
                  '2026-12-29T10:00:00+00:00', '2026-12-29T10:00:00+00:00')
        """,
        (fx_id,),
    )
    conn_tmp.commit()
    conn_tmp.close()
    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 4

    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE source_match_links SET source_match_id = '999999' WHERE fixture_id = ?",
        (fx_id,),
    )
    conn.commit()
    conn.close()
    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 5

    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE fixtures SET kickoff_utc = '2026-12-30T18:00:00+00:00' WHERE id = ?",
        (fx_id,),
    )
    conn.commit()
    conn.close()
    assert client.get("/api/v1/ops/sentinel").status_code == 200
    assert calls == 6


def test_attribution_reuses_live_today_cache(tmp_path: Path, monkeypatch) -> None:
    from goalx_backend.api import fixtures as fixtures_api
    from goalx_backend.data import today

    client, _settings = _make_app_client(tmp_path)
    today.reset_live_today_cache()

    build_calls = 0
    real_build = fixtures_api.build_today_view

    def _counting_build(*args, **kwargs):
        nonlocal build_calls
        build_calls += 1
        return real_build(*args, **kwargs)

    monkeypatch.setattr(fixtures_api, "build_today_view", _counting_build)

    # First call: /fixtures/today populates cache
    r1 = client.get("/api/v1/fixtures/today", params={"days": 1})
    assert r1.status_code == 200
    assert build_calls == 1

    # Second call: /fixtures/today/attribution reuses the live snapshot cache!
    r2 = client.get("/api/v1/fixtures/today/attribution", params={"days": 1})
    assert r2.status_code == 200
    assert build_calls == 1

    # Explicit as_of MUST bypass live snapshot cache
    r3 = client.get(
        "/api/v1/fixtures/today/attribution",
        params={"days": 1, "as_of": "2026-12-29T11:00:00Z"},
    )
    assert r3.status_code == 200
    assert build_calls == 2
