"""Ticket 13 (D-2 / Rule R2 / Rule R3): sharp AH anchor, 24/7 dynamic scope."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from goalx_backend import datasets, schedules
from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_odds, srct_prematch, srct_shift
from goalx_backend.rate_limit import default_limiter


def test_sharp_ah_anchor_cascade_and_never_cid8() -> None:
    # cid47 Pinnacle wins over cid3, cid31, and soft cid8.
    bm, tier, q = srct_odds.select_sharp_ah_anchor(
        {"8": {"c": -0.5}, "31": {"c": -0.5}, "3": {"c": -0.25}, "47": {"c": -0.75}}
    )
    assert bm == "srct:ah:47"
    assert tier == "pinnacle"
    assert q == {"c": -0.75}

    # Missing cid47 falls back to cid3 Crown.
    bm3, tier3, q3 = srct_odds.select_sharp_ah_anchor(
        {"8": {"c": -0.5}, "3": {"c": -0.25}, "31": {"c": -0.5}}
    )
    assert bm3 == "srct:ah:3"
    assert tier3 == "crown_fallback"
    assert q3 == {"c": -0.25}

    # Missing cid47 and cid3 falls back to cid31 Sbobet.
    bm31, tier31, q31 = srct_odds.select_sharp_ah_anchor(
        {"8": {"c": -0.5}, "31": {"c": -0.5}}
    )
    assert bm31 == "srct:ah:31"
    assert tier31 == "sbobet_fallback"
    assert q31 == {"c": -0.5}

    # Soft book cid8 alone MUST return no_sharp_ah_anchor!
    bm_none, tier_none, q_none = srct_odds.select_sharp_ah_anchor(
        {"8": {"c": -0.5}, "1": {"c": -0.5}}
    )
    assert bm_none is None
    assert tier_none == srct_odds.NO_SHARP_AH_ANCHOR
    assert q_none is None

    # Empty dict entry must NOT masquerade as a valid anchor.
    bm_emp, tier_emp, q_emp = srct_odds.select_sharp_ah_anchor(
        {"47": {}, "3": {"c": -0.25}}
    )
    assert bm_emp == "srct:ah:3"
    assert tier_emp == "crown_fallback"
    assert q_emp == {"c": -0.25}


def test_parse_half_ah_quotes_edge_cases() -> None:
    import pytest

    html = (
        "<HTML><BODY><TABLE>"
        "<TR><TD>半场</TD><TD>0.92</TD><TD>半球</TD>"
        "<TD>0.96</TD><TD>10-01 18:00</TD></TR>"
        "<TR><TD>Brighton</TD><TD>0.90</TD><TD>平手</TD>"
        "<TD>0.98</TD><TD>10-01 18:00</TD></TR>"
        "<TR><TD>HT 1st</TD><TD>0.88</TD><TD>一球</TD>"
        "<TD>1.00</TD><TD>10-01 18:05</TD></TR>"
        "</TABLE></BODY></HTML>"
    ).encode()
    quotes = srct.parse_half_ah_quotes(html)
    assert [q["label"] for q in quotes] == ["半场", "HT 1st"]
    with pytest.raises(srct.SrctContentError):
        srct.parse_half_ah_quotes(b"<html>error_404.gif</html>")


def test_collect_sharp_ah_detail_open_and_skip_gate(tmp_path: Path) -> None:
    html = (
        "<html><table><tr><td>半场</td><td>0.90</td><td>半球</td>"
        "<td>0.98</td><td>10-01 18:00</td></tr></table></html>"
    ).encode()
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, content=html)

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        srct_sharp_ah_detail_url="https://vip.srct.test/ah/{sid}?cid={cid}",
    )
    store = CorpusStore(settings.corpus_root)
    stats = srct_shift.ShiftStats()
    budget = srct.NightBudget(request_cap=10)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            # Closed book (cid47 not in open_cids) => zero requests!
            skipped = srct_shift.collect_sharp_ah_detail(
                store,
                settings,
                client,
                "99001",
                open_cids=frozenset({"8", "3"}),
                stats=stats,
                limiter=default_limiter(),
                sleeper=lambda _s: None,
                budget=budget,
            )
            assert skipped is False
            assert seen == []
            # Open book (cid47 present) => fetches & persists raw + bronze.
            fetched = srct_shift.collect_sharp_ah_detail(
                store,
                settings,
                client,
                "99001",
                open_cids=frozenset({"47", "3"}),
                stats=stats,
                limiter=default_limiter(),
                sleeper=lambda _s: None,
                budget=budget,
            )
            assert fetched is True
            assert len(seen) == 1
            rows = store.read_bronze(srct.SRCT_PROVIDER, srct.SHARP_AH_DETAIL_DATASET)
            assert len(rows) == 1
            assert rows[0]["payload"]["cid"] == "47"
            assert len(rows[0]["payload"]["half_quotes"]) == 1
    finally:
        store.close()


def test_jc_listed_sporttery_sids_beyond_85m_and_signal_guard(
    db: object,
) -> None:
    import sqlite3

    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.evaluation import signal_attribution
    from goalx_backend.models import MatchCodeInput, Tier

    assert isinstance(db, sqlite3.Connection)
    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    bd = fx_store.beijing_business_date(now + timedelta(hours=16))
    comp = fx_store.upsert_competition(db, "日职联", tier=Tier.TIER2)
    home = fx_store.upsert_team(db, "东京FC")
    away = fx_store.upsert_team(db, "横滨水手")
    ko = (now + timedelta(hours=16)).isoformat(timespec="seconds")
    fid = fx_store.upsert_fixture(db, comp, ko, home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid, kind="jingcai", business_date=bd, code="周六001"
        ),
    )
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES (?, 'srct', '88001',"
        " 'primary_key', 'linked', ?, ?)",
        (fid, now.isoformat(timespec="seconds"), now.isoformat(timespec="seconds")),
    )
    assert srct_prematch.jc_prematch_candidates(db, now) == []
    assert "88001" in srct_prematch.jc_listed_sporttery_sids(db, now)

    # signal_attribution must NOT subtract Crown 24h water from Pinnacle close water.
    gold_mismatch = {
        "q24hah_line": -0.5,
        "q24hah_home_water": 0.90,
        "q24hah_away_water": 0.90,
        "ah_anchor_close_line": -0.5,
        "ah_anchor_close_home_water": 0.80,
        "ah_anchor_close_away_water": 0.98,
        "ah_slice_anchor_bookmaker_id": "srct:ah:3",
        "ah_anchor_bookmaker_id": "srct:ah:47",
    }
    assert "late_move_ah_home" not in signal_attribution.features_of(gold_mismatch)
    gold_match = {**gold_mismatch, "ah_slice_anchor_bookmaker_id": "srct:ah:47"}
    assert "late_move_ah_home" in signal_attribution.features_of(gold_match)


def test_prematch_invalid_stats_url_and_capture_reason_backfill(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    ko = now + timedelta(minutes=75)
    settings = Settings(
        _env_file=None, corpus_root=tmp_path / "corpus", srct_stats_url=""
    )
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client() as client:
            stats = srct_prematch.run_prematch_beats(
                store,
                settings,
                client,
                [("77111", ko)],
                now=now,
                limiter=default_limiter(),
                sleeper=lambda _s: None,
            )
        assert stats.beats == 0
        assert srct_prematch.prematch_key("77111", 75, ko) in stats.failed

        # Legacy in_scope=1 row with empty capture_reason gets backfilled.
        store.upsert_shift_match(
            {
                "sid": "77222",
                "league": "英超",
                "home": "A",
                "away": "B",
                "kickoff_utc": ko.isoformat(),
                "in_scope": 1,
                "capture_reason": "",
                "beats": 1,
                "last_beat_at": now.isoformat(),
            }
        )
        srct_shift.reclassify_scope(store, srct_shift.ShiftStats())
        row = store.shift_match("77222")
        assert row is not None
        assert row["capture_reason"] == srct_shift.CAPTURE_REASON_CORPUS
    finally:
        store.close()


def test_sharp_ah_detail_fetch_and_half_quotes() -> None:
    html = (
        "<html><body><table>"
        "<tr><td>半场</td><td>0.92</td><td>半球</td>"
        "<td>0.96</td><td>10-01 18:00</td></tr>"
        "<tr><td>全场</td><td>0.90</td><td>一球</td>"
        "<td>0.98</td><td>10-01 18:00</td></tr>"
        "</table></body></html>"
    ).encode()
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, content=html)

    settings = Settings(
        _env_file=None,
        srct_sharp_ah_detail_url="https://vip.srct.test/ah/{sid}?cid={cid}",
        srct_odds_referer="https://vip.srct.test/list/{sid}.htm",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        body = srct.fetch_sharp_ah_detail(client, settings, "2880100")
    assert seen[0].url.path == "/ah/2880100"
    assert seen[0].url.params["cid"] == "47"
    quotes = srct.parse_half_ah_quotes(body)
    assert len(quotes) == 1
    assert quotes[0]["label"] == "半场"
    assert quotes[0]["line_raw"] == "半球"


def test_dynamic_capture_reason_and_static_denominator_isolation() -> None:
    # Static 15-league CorpusScope stays corpus_scope even when also listed.
    assert (
        srct_shift.classify_capture_reason("英超", is_listed_sporttery=True)
        == srct_shift.CAPTURE_REASON_CORPUS
    )
    # APAC early-window leagues (Ticket 03) enter apac_early_window directly.
    assert (
        srct_shift.classify_capture_reason("日职联", is_listed_sporttery=True)
        == srct_shift.CAPTURE_REASON_APAC_EARLY
    )
    assert (
        srct_shift.classify_capture_reason("日乙")
        == srct_shift.CAPTURE_REASON_APAC_EARLY
    )
    # Non-15 / non-APAC leagues listed on Sporttery/Pool/Polymarket expand dynamically.
    assert (
        srct_shift.classify_capture_reason("巴西甲", is_listed_sporttery=True)
        == srct_shift.CAPTURE_REASON_SPORTTERY
    )
    assert (
        srct_shift.classify_capture_reason("巴西甲", is_listed_pool=True)
        == srct_shift.CAPTURE_REASON_POOL
    )
    assert (
        srct_shift.classify_capture_reason("巴西甲", is_listed_polymarket=True)
        == srct_shift.CAPTURE_REASON_POLYMARKET
    )
    # Unlisted tail league stays out of scope.
    assert srct_shift.classify_capture_reason("泰乙") is None


def test_24x7_shift_default_no_quiet_window_and_prematch_beats(tmp_path: Path) -> None:
    # 02:30 CST (18:30 UTC previous day) is inside legacy 01:00-08:00 window,
    # yet default run_shift runs 24/7 (Rule R3) without window_closed!
    now_0230_cst = datetime(2026, 12, 24, 18, 30, tzinfo=UTC)
    kickoff_0345_cst = now_0230_cst + timedelta(minutes=75)
    assert srct_prematch.due_prematch_lead(kickoff_0345_cst, now_0230_cst) == 75
    assert (
        srct_prematch.due_prematch_lead(
            kickoff_0345_cst, kickoff_0345_cst - timedelta(minutes=45)
        )
        == 45
    )
    assert (
        srct_prematch.due_prematch_lead(
            kickoff_0345_cst, kickoff_0345_cst - timedelta(minutes=20)
        )
        == 20
    )

    stats_payload = {
        "lineup": {
            "home": {"starters": [{"playerId": i, "name": f"H{i}"} for i in range(11)]},
            "away": {
                "starters": [{"playerId": 100 + i, "name": f"A{i}"} for i in range(11)]
            },
        }
    }
    stats_html = (
        f"<html><script>var jsonData = {json.dumps(stats_payload)};</script></html>"
    ).encode()
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path.startswith("/shijian/"):
            return httpx.Response(200, content=stats_html)
        if req.url.path == "/basid.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";')
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        srct_basid_url="https://live.srct.test/basid.js",
        srct_stats_url="https://live.srct.test/shijian/{sid}.htm",
    )
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            shift_stats = srct_shift.run_shift(
                store,
                settings,
                client,
                now_fn=lambda: now_0230_cst,
                sleeper=lambda _s: None,
                jitter=None,
                rate_limiter=default_limiter(),
                prematch_candidates=[("99001", kickoff_0345_cst)],
            )
    finally:
        store.close()
    assert shift_stats.stopped is None
    assert shift_stats.prematch_beats == 1
    assert shift_stats.prematch_full_xi == 1
    assert "/shijian/99001.htm" in seen


def test_d2_routine_llm_and_guardian_stopped_and_shift_24x7() -> None:
    assert "scout-line" in datasets.dead_names()
    assert "guardian-sync" in datasets.dead_names()
    assert "scout-line" not in schedules.RESUME_DEPLOYMENTS
    assert "guardian-sync" not in schedules.RESUME_DEPLOYMENTS
    by_name = {spec.name: spec for spec in datasets.DATASETS}
    assert by_name["srct-shift"].cron == "*/15 * * * *"


def test_reclassify_scope_expands_listed_sporttery_with_capture_reason(
    tmp_path: Path,
) -> None:
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.upsert_shift_match(
            {
                "sid": "77001",
                "league": "巴西甲",
                "home": "帕尔梅拉斯",
                "away": "弗拉门戈",
                "kickoff_utc": "2026-12-26T10:00:00+00:00",
                "in_scope": 0,
                "beats": 1,
                "last_beat_at": "2026-12-25T10:00:00+00:00",
            }
        )
        store.upsert_shift_match(
            {
                "sid": "77002",
                "league": "泰乙",
                "home": "曼谷甲",
                "away": "清迈乙",
                "kickoff_utc": "2026-12-26T10:00:00+00:00",
                "in_scope": 0,
                "beats": 1,
                "last_beat_at": "2026-12-25T10:00:00+00:00",
            }
        )
        stats = srct_shift.ShiftStats()
        res = srct_shift.reclassify_scope(
            store, stats, listed_sporttery_sids=frozenset({"77001"})
        )
        assert res.reclassified == 1
        r1 = store.shift_match("77001")
        r2 = store.shift_match("77002")
        assert r1 is not None
        assert r1["in_scope"] == 1
        assert r1["capture_reason"] == srct_shift.CAPTURE_REASON_SPORTTERY
        assert r2 is not None
        assert r2["in_scope"] == 0
    finally:
        store.close()
