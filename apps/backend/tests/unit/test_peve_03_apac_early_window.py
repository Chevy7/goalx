"""PEVE Ticket 03 (Ex-E3): APAC early-window corpus & pre-SaleStop XI expansion."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import leagues
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import (
    srct,
    srct_deep,
    srct_prematch,
    srct_remat,
    srct_shift,
    srct_silver,
)
from goalx_backend.models import MatchCodeInput, Tier
from goalx_backend.rate_limit import default_limiter

CST = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def _wide_rate_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from limits import RateLimitItemPerMinute

    monkeypatch.setattr(srct, "REQUEST_WINDOW", RateLimitItemPerMinute(10**6))


# ---------------------------------------------------------------------------
# Seam 1: Pure APAC league definitions & liquidity tier classification
# ---------------------------------------------------------------------------


def test_apac_early_window_constants_preserve_static_corpus_scope() -> None:
    assert len(leagues.CORPUS_SCOPE_LEAGUES) == 15
    assert len(leagues.LEAGUE_TO_FD) == 11
    for apac in leagues.APAC_EARLY_WINDOW_LEAGUES:
        assert apac not in leagues.CORPUS_SCOPE_LEAGUES
        assert apac not in leagues.LEAGUE_TO_FD

    assert leagues.APAC_EARLY_WINDOW_LEAGUES == (
        "日职联",
        "日职乙",
        "韩K联",
        "澳超",
        "亚冠精英",
    )
    assert leagues.LIVE_EXTENDED_SCOPE_LEAGUES == (
        leagues.CORPUS_SCOPE_LEAGUES + leagues.APAC_EARLY_WINDOW_LEAGUES
    )


@pytest.mark.parametrize(
    ("raw_label", "expected"),
    [
        ("日职联", "日职联"),
        (" 日职 ", "日职联"),
        ("日职乙", "日职乙"),
        ("日乙", "日职乙"),
        ("日职乙附", "日职乙"),
        ("韩K联", "韩K联"),
        ("韩职", "韩K联"),
        ("韩K联冠", "韩K联"),
        ("韩K联降", "韩K联"),
        ("澳超", "澳超"),
        ("澳洲甲", "澳超"),
        ("澳洲甲附", "澳超"),
        ("亚冠精英", "亚冠精英"),
        ("亚冠杯", "亚冠精英"),
        ("英超", None),
        ("瑞典超", None),
        ("日联赛杯", None),
        ("日女职", None),
        ("澳女超", None),
        ("泰乙", None),
    ],
)
def test_apac_early_label_of_normalization(
    raw_label: str, expected: str | None
) -> None:
    assert leagues.apac_early_label_of(raw_label) == expected


def test_classify_competition_liquidity_tier_promotes_apac_only() -> None:
    assert leagues.classify_competition_liquidity_tier("英超") == "tier1"
    assert leagues.classify_competition_liquidity_tier("欧冠") == "tier1"
    assert leagues.classify_competition_liquidity_tier("英冠") == "corpus_secondary"
    assert leagues.classify_competition_liquidity_tier("瑞典超") == "corpus_secondary"
    for label in (
        "日职",
        "日职联",
        "日乙",
        "日职乙",
        "日职乙附",
        "韩职",
        "韩K联",
        "韩K联冠",
        "韩K联降",
        "澳超",
        "澳洲甲",
        "澳洲甲附",
        "亚冠精英",
        "亚冠杯",
    ):
        assert leagues.classify_competition_liquidity_tier(label) == "corpus_secondary"
    assert leagues.classify_competition_liquidity_tier("日联赛杯") == "non_core"
    assert leagues.classify_competition_liquidity_tier("泰乙") == "non_core"


# ---------------------------------------------------------------------------
# Seam 1: Pure pre-SaleStop prematch schedule & feasibility
# ---------------------------------------------------------------------------


def test_pre_salestop_schedule_daytime_j1_and_early_epl() -> None:
    # 13:00 CST J1 with SaleStop = 12:00 CST
    j1_ko = datetime(2026, 12, 26, 13, 0, tzinfo=CST).astimezone(UTC)
    j1_stop = datetime(2026, 12, 26, 12, 0, tzinfo=CST).astimezone(UTC)
    assert srct_prematch.pre_salestop_lineup_feasible(j1_ko, j1_stop) is True
    j1_sched = srct_prematch.pre_salestop_prematch_schedule(j1_ko, j1_stop)
    assert [lead for lead, _ in j1_sched] == [75, 45, 20]
    assert [ts for _, ts in j1_sched] == [
        datetime(2026, 12, 26, 3, 45, tzinfo=UTC),  # 11:45 CST
        datetime(2026, 12, 26, 3, 55, tzinfo=UTC),  # 11:55 CST (clamped)
        datetime(2026, 12, 26, 3, 55, tzinfo=UTC),  # 11:55 CST (clamped)
    ]
    assert all(ts < j1_stop for _, ts in j1_sched)

    # 20:30 CST EPL early with SaleStop = 19:30 CST
    epl_ko = datetime(2026, 12, 26, 20, 30, tzinfo=CST).astimezone(UTC)
    epl_stop = datetime(2026, 12, 26, 19, 30, tzinfo=CST).astimezone(UTC)
    assert srct_prematch.pre_salestop_lineup_feasible(epl_ko, epl_stop) is True
    epl_sched = srct_prematch.pre_salestop_prematch_schedule(epl_ko, epl_stop)
    assert [ts for _, ts in epl_sched] == [
        datetime(2026, 12, 26, 11, 15, tzinfo=UTC),  # 19:15 CST
        datetime(2026, 12, 26, 11, 25, tzinfo=UTC),  # 19:25 CST (clamped)
        datetime(2026, 12, 26, 11, 25, tzinfo=UTC),  # 19:25 CST (clamped)
    ]
    assert all(ts < epl_stop for _, ts in epl_sched)

    # Exact 90m boundary is feasible; 91m gap is not.
    ko_90 = datetime(2026, 12, 26, 23, 30, tzinfo=CST).astimezone(UTC)
    stop_90 = datetime(2026, 12, 26, 22, 0, tzinfo=CST).astimezone(UTC)
    assert srct_prematch.pre_salestop_lineup_feasible(ko_90, stop_90) is True
    sched_90 = srct_prematch.pre_salestop_prematch_schedule(ko_90, stop_90)
    assert all(ts == stop_90 - timedelta(minutes=5) for _, ts in sched_90)

    assert (
        srct_prematch.pre_salestop_lineup_feasible(
            ko_90 + timedelta(minutes=1), stop_90
        )
        is False
    )
    assert (
        srct_prematch.pre_salestop_prematch_schedule(
            ko_90 + timedelta(minutes=1), stop_90
        )
        == ()
    )


def test_pre_salestop_schedule_rejects_overnight_and_inverted_windows() -> None:
    # 03:00 CST match with SaleStop = 22:00 CST previous evening (300m gap).
    night_ko = datetime(2026, 12, 27, 3, 0, tzinfo=CST).astimezone(UTC)
    night_stop = datetime(2026, 12, 26, 22, 0, tzinfo=CST).astimezone(UTC)
    assert srct_prematch.pre_salestop_lineup_feasible(night_ko, night_stop) is False
    assert srct_prematch.pre_salestop_prematch_schedule(night_ko, night_stop) == ()
    assert (
        srct_prematch.due_pre_salestop_prematch_lead(
            night_ko,
            night_stop,
            datetime(2026, 12, 26, 21, 50, tzinfo=CST).astimezone(UTC),
        )
        is None
    )
    assert (
        srct_prematch.due_pre_salestop_prematch_lead(
            night_ko,
            night_stop,
            datetime(2026, 12, 27, 1, 45, tzinfo=CST).astimezone(UTC),
        )
        is None
    )

    # Inverted or zero gap is not feasible.
    assert srct_prematch.pre_salestop_lineup_feasible(night_stop, night_ko) is False
    assert srct_prematch.pre_salestop_lineup_feasible(night_ko, night_ko) is False


@pytest.mark.parametrize(
    ("cst_hm", "expected_lead"),
    [
        ((11, 30), None),  # 90m before kickoff: outside window
        ((11, 35), 75),  # 85m before kickoff: start of 75 window
        ((11, 45), 75),  # exact 75 target
        ((11, 50), 75),  # Ex-E3 anchor: between 75 and clamped 11:55
        ((11, 55), 20),  # exact clamped target before SaleStop
        ((11, 59), 20),  # strictly before SaleStop
        ((12, 0), None),  # at SaleStop: closed
        ((12, 5), None),  # after SaleStop: closed
    ],
)
def test_due_pre_salestop_prematch_lead_boundaries(
    cst_hm: tuple[int, int], expected_lead: int | None
) -> None:
    j1_ko = datetime(2026, 12, 26, 13, 0, tzinfo=CST).astimezone(UTC)
    j1_stop = datetime(2026, 12, 26, 12, 0, tzinfo=CST).astimezone(UTC)
    now_utc = datetime(2026, 12, 26, cst_hm[0], cst_hm[1], tzinfo=CST).astimezone(UTC)
    assert (
        srct_prematch.due_pre_salestop_prematch_lead(j1_ko, j1_stop, now_utc)
        == expected_lead
    )


def test_pre_salestop_helpers_reject_naive_datetimes() -> None:
    naive_ko = datetime(2026, 12, 26, 5, 0)
    naive_stop = datetime(2026, 12, 26, 4, 0)
    naive_now = datetime(2026, 12, 26, 3, 50)
    aware_ko = naive_ko.replace(tzinfo=UTC)
    aware_stop = naive_stop.replace(tzinfo=UTC)

    with pytest.raises(ValueError, match="kickoff_utc"):
        srct_prematch.pre_salestop_lineup_feasible(naive_ko, aware_stop)
    with pytest.raises(ValueError, match="salestop_utc"):
        srct_prematch.pre_salestop_lineup_feasible(aware_ko, naive_stop)
    with pytest.raises(ValueError, match="kickoff_utc"):
        srct_prematch.pre_salestop_prematch_schedule(naive_ko, aware_stop)
    with pytest.raises(ValueError, match="salestop_utc"):
        srct_prematch.pre_salestop_prematch_schedule(aware_ko, naive_stop)
    with pytest.raises(ValueError, match="now_utc"):
        srct_prematch.due_pre_salestop_prematch_lead(aware_ko, aware_stop, naive_now)


# ---------------------------------------------------------------------------
# Seam 2: Capture reason, reclassify_scope, silver normalization & deep build
# ---------------------------------------------------------------------------


def test_capture_reason_and_reclassify_scope_promote_apac_variants(
    tmp_path: Path,
) -> None:
    assert (
        srct_shift.classify_capture_reason("英超", is_listed_sporttery=True)
        == srct_shift.CAPTURE_REASON_CORPUS
    )
    for label in (
        "日职联",
        "日职",
        "日乙",
        "韩K联",
        "韩职",
        "澳超",
        "澳洲甲",
        "亚冠杯",
    ):
        assert (
            srct_shift.classify_capture_reason(label)
            == srct_shift.CAPTURE_REASON_APAC_EARLY
        )
    assert srct_shift.classify_capture_reason("泰乙") is None
    assert (
        srct_shift.classify_capture_reason("泰乙", is_listed_sporttery=True)
        == srct_shift.CAPTURE_REASON_SPORTTERY
    )

    store = CorpusStore(tmp_path / "corpus")
    try:
        for sid, league in (
            ("81001", "澳洲甲"),
            ("81002", "日乙"),
            ("81003", "韩K联冠"),
            ("81004", "泰乙"),
        ):
            store.upsert_shift_match(
                {
                    "sid": sid,
                    "league": league,
                    "home": "主队",
                    "away": "客队",
                    "kickoff_utc": "2026-12-26T05:00:00+00:00",
                    "in_scope": 0,
                    "beats": 1,
                    "last_beat_at": "2026-12-26T02:00:00+00:00",
                }
            )
        reclass = srct_shift.reclassify_scope(store, srct_shift.ShiftStats())
        assert reclass.reclassified == 3
        for sid in ("81001", "81002", "81003"):
            row = store.shift_match(sid)
            assert row is not None
            assert row["in_scope"] == 1
            assert row["capture_reason"] == srct_shift.CAPTURE_REASON_APAC_EARLY
        tail = store.shift_match("81004")
        assert tail is not None
        assert tail["in_scope"] == 0
    finally:
        store.close()


def test_silver_normalizes_apac_labels_and_builds_xg_and_deep(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    try:
        for sid, league in (
            ("82001", "澳洲甲"),
            ("82002", "韩职"),
            ("82003", "日职"),
            ("82004", "亚冠杯"),
            ("82005", "日乙"),
        ):
            store.upsert_shift_match(
                {
                    "sid": sid,
                    "league": league,
                    "home": "主队",
                    "away": "客队",
                    "kickoff_utc": "2026-12-26T05:00:00+00:00",
                    "in_scope": 1,
                    "capture_reason": srct_shift.CAPTURE_REASON_APAC_EARLY,
                    "beats": 1,
                }
            )
        normalized = {
            str(r["sid"]): str(r["league"]) for r in srct_silver.shift_live_rows(store)
        }
        assert normalized == {
            "82001": "澳超",
            "82002": "韩K联",
            "82003": "日职联",
            "82004": "亚冠精英",
            "82005": "日职乙",
        }

        # APAC match_stats partitions under competition=日职联 (not _unknown).
        stats_payload = {
            "techStat": {
                "itemList": [
                    {
                        "kind": "EXPECTED_GOALS",
                        "name": "预期进球",
                        "home": {"value": "1.62"},
                        "away": {"value": "0.94"},
                    }
                ]
            },
            "lineup": {
                "confirmed": True,
                "isPredicted": False,
                "home": {
                    "starters": [{"playerId": i, "name": f"H{i}"} for i in range(1, 12)]
                },
                "away": {
                    "starters": [
                        {"playerId": 100 + i, "name": f"A{i}"} for i in range(1, 12)
                    ]
                },
            },
            "playerTech": {
                "homeTeamDatas": {
                    "playerTechInfo": [
                        {
                            "playerId": 1,
                            "playerName": "H1",
                            "techInfos": [
                                {"infoKind": "Ranking", "infoValue": "7.4"},
                                {"infoKind": "PlayingTime", "infoValue": "90"},
                            ],
                        }
                    ]
                }
            },
        }
        stats_html = (
            f"<html><script>var jsonData = {json.dumps(stats_payload)};</script></html>"
        ).encode()
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.STATS_DATASET, "82003", stats_html, ext=".html"
        )
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.STATS_DATASET,
            [
                {
                    "provider": srct.SRCT_PROVIDER,
                    "dataset": srct.STATS_DATASET,
                    "sid": "82003",
                    "fetched_at": "2026-12-26T07:30:00+00:00",
                    "parser_version": srct.BRONZE_VERSIONS[srct.STATS_DATASET],
                    "raw_sha": store.raw_sha(
                        srct.SRCT_PROVIDER, srct.STATS_DATASET, "82003"
                    ),
                    "payload": {
                        "has_xg": True,
                        "stats": [
                            {
                                "kind": "EXPECTED_GOALS",
                                "name": "预期进球",
                                "home_value": "1.62",
                                "away_value": "0.94",
                            }
                        ],
                    },
                }
            ],
        )
        xg_report = srct_silver.build_xg_observations(store)
        assert xg_report.rows == 1
        assert xg_report.orphan_sids == 0
        xg_part = (
            store.silver_path(srct.SRCT_PROVIDER, srct_silver.XG_DATASET)
            / "season=2026-27"
            / "competition=日职联"
        )
        assert xg_part.is_dir()

        deep_report = srct_deep.build_srct_deep_silver(store)
        assert deep_report.half_stats_rows == 1
        assert deep_report.lineups_rows == 22
        assert deep_report.ratings_rows == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Seam 2: Ex-E3 end-to-end closed loop + identity guard + disk circuit breaker
# ---------------------------------------------------------------------------


def _j1_odds_js() -> bytes:
    return (
        'var matchname_cn="日职";'
        'var hometeam_cn="鹿岛鹿角";'
        'var guestteam_cn="横滨水手";'
        'var MatchTime="2026,12-1,26,05,00,00";'  # 2026-12-26 05:00 UTC = 13:00 CST
        'var ScheduleID="83001";'
        'var game=Array("47|9001|Pinnacle|2.10|3.30|3.40|2.10|3.30|3.40|0|0|0");'
        "var gameDetail=Array();"
    ).encode()


def _full_xi_stats_html() -> bytes:
    payload = {
        "lineup": {
            "confirmed": True,
            "isPredicted": False,
            "home": {
                "starters": [{"playerId": i, "name": f"H{i}"} for i in range(1, 12)]
            },
            "away": {
                "starters": [
                    {"playerId": 100 + i, "name": f"A{i}"} for i in range(1, 12)
                ]
            },
        }
    }
    return (
        f"<html><script>var jsonData = {json.dumps(payload)};</script></html>"
    ).encode()


def test_ex_e3_apac_confirmed_loop_and_unconfirmed_exclusion(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    ko_utc = datetime(2026, 12, 26, 13, 0, tzinfo=CST).astimezone(UTC)
    salestop_utc = datetime(2026, 12, 26, 12, 0, tzinfo=CST).astimezone(UTC)
    now_utc = datetime(2026, 12, 26, 11, 50, tzinfo=CST).astimezone(UTC)
    assert now_utc < salestop_utc

    bd = fx_store.beijing_business_date(ko_utc)
    comp = fx_store.upsert_competition(db, "日职联", tier=Tier.TIER2)
    home = fx_store.upsert_team(db, "鹿岛鹿角")
    away = fx_store.upsert_team(db, "横滨水手")
    other_home = fx_store.upsert_team(db, "浦和红钻")
    other_away = fx_store.upsert_team(db, "神户胜利船")

    confirmed_fid = fx_store.upsert_fixture(
        db, comp, ko_utc.isoformat(timespec="seconds"), home, away
    )
    cand_fid = fx_store.upsert_fixture(
        db, comp, ko_utc.isoformat(timespec="seconds"), other_home, other_away
    )
    for fid, code in ((confirmed_fid, "周六001"), (cand_fid, "周六002")):
        fx_store.upsert_match_code(
            db,
            MatchCodeInput(fixture_id=fid, kind="jingcai", business_date=bd, code=code),
        )
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES (?, 'srct', '83001',"
        " 'manual', 'linked', ?, ?)",
        (
            confirmed_fid,
            now_utc.isoformat(timespec="seconds"),
            now_utc.isoformat(timespec="seconds"),
        ),
    )
    # Unconfirmed ambiguous/candidate MUST NOT enter jc_prematch_candidates.
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES (?, 'srct', NULL,"
        " NULL, 'ambiguous', ?, NULL)",
        (cand_fid, now_utc.isoformat(timespec="seconds")),
    )
    unconfirmed_fid = fx_store.upsert_fixture(
        db,
        comp,
        ko_utc.isoformat(timespec="seconds"),
        fx_store.upsert_team(db, "名古屋鲸八"),
        fx_store.upsert_team(db, "柏太阳神"),
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=unconfirmed_fid,
            kind="jingcai",
            business_date=bd,
            code="周六003",
        ),
    )
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES (?, 'srct', '83003',"
        " 'kickoff_exact', 'linked', ?, NULL)",
        (unconfirmed_fid, now_utc.isoformat(timespec="seconds")),
    )
    db.commit()

    candidates = srct_prematch.jc_prematch_candidates(db, now_utc)
    assert candidates == [("83001", ko_utc)]

    # Run live_shift at 11:50 CST: discovers 83001 (日职 -> 日职联), captures 11+11 XI.
    odds_js = _j1_odds_js()
    stats_html = _full_xi_stats_html()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/basid.js":
            return httpx.Response(200, content=b'var Ba_Soccer="83001";')
        if req.url.path == "/odds/83001.js":
            return httpx.Response(200, content=odds_js)
        if req.url.path == "/asian/83001.aspx":
            return httpx.Response(
                200, content="<html><title>亚指指数</title></html>".encode()
            )
        if req.url.path == "/overdown/83001.aspx":
            return httpx.Response(
                200, content="<html><title>大小指数</title></html>".encode()
            )
        if req.url.path == "/shijian/83001.htm":
            return httpx.Response(200, content=stats_html)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        srct_basid_url="https://live.srct.test/basid.js",
        srct_odds_url="https://live.srct.test/odds/{sid}.js",
        srct_asianodds_url="https://live.srct.test/asian/{sid}.aspx",
        srct_overdown_url="https://live.srct.test/overdown/{sid}.aspx",
        srct_stats_url="https://live.srct.test/shijian/{sid}.htm",
    )
    store = CorpusStore(settings.corpus_root)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            shift_stats = srct_shift.run_shift(
                store,
                settings,
                client,
                now_fn=lambda: now_utc,
                sleeper=lambda _s: None,
                jitter=None,
                rate_limiter=default_limiter(),
                prematch_candidates=candidates,
            )
        row = store.shift_match("83001")
        assert row is not None
        assert row["in_scope"] == 1
        assert row["capture_reason"] == srct_shift.CAPTURE_REASON_APAC_EARLY
        assert shift_stats.prematch_beats == 1
        assert shift_stats.prematch_full_xi == 1
        prematch_rows = store.read_bronze(
            srct.SRCT_PROVIDER, srct_prematch.PREMATCH_DATASET
        )
        assert len(prematch_rows) == 1
        assert prematch_rows[0]["sid"] == "83001"
        assert srct_prematch.lineup_complete(prematch_rows[0]["payload"]) is True
    finally:
        store.close()


def test_prematch_sharp_refresh_hook_and_fault_isolation(tmp_path: Path) -> None:
    ko_utc = datetime(2026, 12, 26, 13, 0, tzinfo=CST).astimezone(UTC)
    now_utc = datetime(2026, 12, 26, 11, 50, tzinfo=CST).astimezone(UTC)
    stats_html = _full_xi_stats_html()

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stats_html)

    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        srct_stats_url="https://live.srct.test/shijian/{sid}.htm",
    )
    store = CorpusStore(settings.corpus_root)
    hook_calls: list[tuple[str, datetime, int, bool]] = []
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            ok_stats = srct_prematch.run_prematch_beats(
                store,
                settings,
                client,
                [("84001", ko_utc)],
                now=now_utc,
                limiter=default_limiter(),
                sleeper=lambda _s: None,
                on_beat_sharp_refresh=lambda sid, ko, lead, full_xi: hook_calls.append(
                    (sid, ko, lead, full_xi)
                ),
            )
            assert ok_stats.beats == 1
            assert ok_stats.sharp_refreshes == 1
            assert hook_calls == [("84001", ko_utc, 75, True)]

            # Hook exception is isolated: snapshot still lands and error is recorded.
            def _boom(_sid: str, _ko: datetime, _lead: int, _full_xi: bool) -> None:
                raise RuntimeError("sharp feed timeout")

            iso_stats = srct_prematch.run_prematch_beats(
                store,
                settings,
                client,
                [("84002", ko_utc)],
                now=now_utc,
                limiter=default_limiter(),
                sleeper=lambda _s: None,
                on_beat_sharp_refresh=_boom,
            )
            assert iso_stats.beats == 1
            assert iso_stats.sharp_refreshes == 0
            assert any(k.endswith(":sharp_refresh") for k in iso_stats.failed)
            assert store.has(
                srct.SRCT_PROVIDER,
                srct_prematch.PREMATCH_DATASET,
                srct_prematch.prematch_key("84002", 75, ko_utc),
            )
    finally:
        store.close()


def test_ex_e3_low_disk_circuit_breaker_defers_full_remat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CorpusStore(tmp_path / "corpus")
    try:

        def _forbid(*_args: object, **_kwargs: object) -> object:
            raise AssertionError("full remat must not execute below 10 GiB free disk")

        monkeypatch.setattr(srct_remat.srct_odds, "build_odds_change_events", _forbid)
        report = srct_remat.run_remat(
            store,
            headroom_fn=lambda: srct_remat.FULL_REMAT_MIN_HEADROOM_BYTES + 1024,
            disk_free_fn=lambda _p: int(9.5 * 1024**3),
        )
        assert report.mode == "deferred"
        assert any(
            item.startswith("full_deferred_low_disk:") for item in report.degraded
        )
    finally:
        store.close()
