"""Ticket 11 (Ex-V4-10) TDD suite: cid177 fixes, diag, APAC split, disk attribution."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import duckdb
import httpx
import pyarrow.parquet as pq
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import (
    cid177_diagnosis,
    decision_supply,
    decision_window,
    mapping,
    research_ledger,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_market, srct_odds, srct_shift
from goalx_backend.evaluation import research_audit
from goalx_backend.odds_math import shin_implied
from goalx_backend.storage_layout import StorageLayout


def test_fix_a_single_digit_js_date_match_time_and_stated_change() -> None:
    # 09:58:05 UTC = 17:58:05 CST (APAC daytime match with 1-digit hour/sec)
    assert srct_shift.parse_match_time("2026,12-1,30,9,58,5") == datetime(
        2026, 12, 30, 9, 58, 5, tzinfo=UTC
    )
    assert srct_shift.parse_match_time("2026,01-1,5,0,5,0") == datetime(
        2026, 1, 5, 0, 5, 0, tzinfo=UTC
    )
    assert srct_shift.parse_match_time("2026,12-1,30,24,0,0") is None

    fields = [""] * 21
    fields[20] = "2026,12-1,30,9,58,5"
    expected_ms = int(datetime(2026, 12, 30, 9, 58, 5, tzinfo=UTC).timestamp() * 1000)
    assert srct_odds.stated_last_change_ms(fields) == expected_ms

    fields_zero = [""] * 21
    fields_zero[20] = "2026,12-1,30,0,5,9"
    expected_zero_ms = int(
        datetime(2026, 12, 30, 0, 5, 9, tzinfo=UTC).timestamp() * 1000
    )
    assert srct_odds.stated_last_change_ms(fields_zero) == expected_zero_ms

    bf_js = (
        'var A=Array(1);var matchdate="12月30日";'
        'A[1]="9001111^#FF6699^日职联^日职联^^主A^主A^^客A^客A^^17:58^'
        '2026,11,30,9,58,5^周三001^0^0^^^0^0^0"'
    ).encode()
    inspection = srct_shift.inspect_bfdata_payload(bf_js)
    assert inspection.valid_structure is True
    assert "周三001" in inspection.coded
    assert inspection.coded["周三001"][0].sid == "9001111"


def _seed_fixture(
    db: sqlite3.Connection,
    *,
    fid: int,
    competition: str,
    home: str,
    away: str,
    kickoff_utc: str,
    business_date: str | None = None,
) -> None:
    now_iso = "2026-12-30T00:00:00+00:00"
    db.execute(
        "INSERT OR IGNORE INTO competitions(id, name, created_at) VALUES (?, ?, ?)",
        (100 + fid, competition, now_iso),
    )
    comp_id = db.execute(
        "SELECT id FROM competitions WHERE name = ?", (competition,)
    ).fetchone()[0]
    db.execute(
        "INSERT OR IGNORE INTO teams(id, canonical_name, created_at) VALUES (?, ?, ?)",
        (2000 + fid * 2, home, now_iso),
    )
    db.execute(
        "INSERT OR IGNORE INTO teams(id, canonical_name, created_at) VALUES (?, ?, ?)",
        (2000 + fid * 2 + 1, away, now_iso),
    )
    db.execute(
        """
        INSERT INTO fixtures
            (id, competition_id, kickoff_utc, home_team_id, away_team_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (fid, comp_id, kickoff_utc, 2000 + fid * 2, 2000 + fid * 2 + 1),
    )
    if business_date is not None:
        db.execute(
            """
            INSERT OR IGNORE INTO match_codes
                (fixture_id, kind, business_date, code, source_match_id)
            VALUES (?, 'jingcai', ?, ?, ?)
            """,
            (fid, business_date, f"周三{fid:03d}", f"mid-{fid}"),
        )
    db.commit()


def test_fix_b_competition_verdict_and_live_drift_tolerance(
    db: sqlite3.Connection,
) -> None:
    # Non-CorpusScope-15 APAC & cup competitions recognized via JC_LEAGUE_TO_CATALOG
    assert mapping.competition_verdict("日职", "日职联") == "same"
    assert mapping.competition_verdict("韩职", "韩K联") == "same"
    assert mapping.competition_verdict("澳超", "澳洲甲") == "same"
    assert mapping.competition_verdict("亚冠精英", "亚冠杯") == "same"
    assert mapping.competition_verdict("英联赛杯", "英联杯") == "same"
    assert mapping.competition_verdict("日职", "日职") == "same"
    assert mapping.competition_verdict("英联赛杯", "英超") == "conflict"
    assert mapping.competition_verdict("未知甲", "未知乙") == "unknown"

    ko_utc = "2026-12-30T08:00:00+00:00"  # 16:00 CST
    _seed_fixture(
        db,
        fid=11,
        competition="日职",
        home="横滨水手",
        away="川崎前锋",
        kickoff_utc=ko_utc,
        business_date="2026-12-30",
    )
    # 10m drift (600s) allowed for live_shift links
    facts_ok = [
        "横滨水手",
        "川崎前锋",
        "2026-12-30T16:10:00",  # +600s CST naive
        "横滨水手",
        "川崎前锋",
        "日职",
        "日职联",
    ]
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status,
             meta, mapped_at, confirmed_at)
        VALUES (11, 'srct', '9911', 'primary_key', 'linked', ?, ?, ?)
        """,
        (
            json.dumps(
                {"origin": mapping.ORIGIN_LIVE_SHIFT, "confirmed_facts": facts_ok},
                ensure_ascii=False,
            ),
            "2026-12-30T01:00:00+00:00",
            "2026-12-30T01:00:00+00:00",
        ),
    )
    db.commit()
    assert mapping.decision_teams(db, 11) == ("横滨水手", "川崎前锋", "日职联")
    assert mapping.is_live_shift_link(db, 11) is True

    # 601s drift rejected even for live_shift links
    facts_bad = list(facts_ok)
    facts_bad[2] = "2026-12-30T16:10:01"
    db.execute(
        "UPDATE source_match_links SET meta = ? WHERE fixture_id = 11",
        (
            json.dumps(
                {"origin": mapping.ORIGIN_LIVE_SHIFT, "confirmed_facts": facts_bad},
                ensure_ascii=False,
            ),
        ),
    )
    db.commit()
    assert mapping.decision_teams(db, 11) is None


def test_fix_b_collector_accepts_live_drift_within_10m(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    from goalx_backend.data.ingest import srct_decision
    from goalx_backend.rate_limit import default_limiter

    # Also assert 601s drift rejected in decision_teams on fixture 11
    facts_bad = [
        "横滨水手",
        "川崎前锋",
        "2026-12-30T16:10:01",
        "横滨水手",
        "川崎前锋",
        "日职",
        "日职联",
    ]
    ko_utc = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)  # 16:00 CST
    now = datetime(2026, 12, 30, 6, 0, tzinfo=UTC)
    _seed_fixture(
        db,
        fid=12,
        competition="日职",
        home="横滨水手",
        away="川崎前锋",
        kickoff_utc=ko_utc.isoformat(),
        business_date="2026-12-30",
    )
    facts = [
        "横滨水手",
        "川崎前锋",
        "2026-12-30T16:08:00",  # +8m drift
        "横滨水手",
        "川崎前锋",
        "日职",
        "日职联",
    ]
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status,
             meta, mapped_at, confirmed_at)
        VALUES (12, 'srct', '9912', 'primary_key', 'linked', ?, ?, ?)
        """,
        (
            json.dumps(
                {"origin": mapping.ORIGIN_LIVE_SHIFT, "confirmed_facts": facts},
                ensure_ascii=False,
            ),
            (now - timedelta(hours=1)).isoformat(),
            (now - timedelta(hours=1)).isoformat(),
        ),
    )
    db.commit()

    def make_js(match_time: str) -> bytes:
        return (
            f'var ScheduleID=9912;var matchname_cn="日职联";'
            f'var hometeam_cn="横滨水手";var guestteam_cn="川崎前锋";'
            f'var MatchTime="{match_time}";'
            f'game=Array("177|1|Pinnacle|2.0|3.3|3.6|0|0|0|0|2.05|3.25|3.55|0|0|0|0|0|0|0|2026,12-1,30,5,55,0");'
            f"gameDetail=Array();"
        ).encode()

    teams = mapping.decision_teams(db, 12)
    assert teams == ("横滨水手", "川崎前锋", "日职联")
    plan = decision_supply.Target(
        fid=12,
        sid="9912",
        confirmed_at=now - timedelta(hours=1),
        kickoff=ko_utc,
        cutoff=now + timedelta(minutes=30),
        teams=teams,
    )
    store = CorpusStore(tmp_path / "corpus")
    try:
        col_ok = srct_decision.Collector(
            db,
            store,
            {srct.ODDS_DATASET: lambda _sid: make_js("2026,12-1,30,8,8,0")},
            default_limiter(),
            None,
            srct.NightBudget(request_cap=10),
            lambda _s: None,
            lambda: now,
            srct_shift.parse_match_time,
        )
        assert col_ok._take(plan, "1x2") == "published"

        col_bad = srct_decision.Collector(
            db,
            store,
            {srct.ODDS_DATASET: lambda _sid: make_js("2026,12-1,30,8,10,1")},
            default_limiter(),
            None,
            srct.NightBudget(request_cap=10),
            lambda _s: None,
            lambda: now,
            srct_shift.parse_match_time,
        )
        assert col_bad._take(plan, "1x2") == "changed_fixture"

        db.execute(
            "UPDATE source_match_links SET meta = ? WHERE fixture_id = 12",
            (
                json.dumps(
                    {"origin": mapping.ORIGIN_LIVE_SHIFT, "confirmed_facts": facts_bad},
                    ensure_ascii=False,
                ),
            ),
        )
        db.commit()
        assert mapping.decision_teams(db, 12) is None
    finally:
        store.close()


def test_fix_c_calendar_covers_plus_2d_onsale_board(db: sqlite3.Connection) -> None:
    now = datetime(2026, 12, 30, 8, 25, tzinfo=UTC)  # 16:25 CST (due cut 16:30 CST)
    ko_d2 = datetime(2027, 1, 1, 6, 0, tzinfo=UTC)  # +2d business date 2027-01-01
    _seed_fixture(
        db,
        fid=21,
        competition="日职",
        home="主队D2",
        away="客队D2",
        kickoff_utc=ko_d2.isoformat(),
        business_date="2027-01-01",
    )
    # Confirm calendar queries business_dates covering 0, 1, 2 (days=3 board)
    captured_args: dict[str, object] = {}
    orig = decision_supply.fixtures.jc_board_rows_in_horizon

    def spy(conn: sqlite3.Connection, **kwargs: object) -> list[sqlite3.Row]:
        captured_args.update(kwargs)
        return orig(conn, **kwargs)  # type: ignore[arg-type]

    with patch.object(
        decision_supply.fixtures, "jc_board_rows_in_horizon", side_effect=spy
    ):
        decision_supply.calendar(db, now)
    assert captured_args["business_dates"] == ("2026-12-30", "2026-12-31", "2027-01-01")


def test_fix_d_shift_readvances_unfinished_known_gap_filled_sid(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 14, 10, tzinfo=UTC)  # 22:10 CST (pm daily slot)
    kickoff = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    settings = Settings(
        _env_file=None,
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        srct_basid_url="https://srct.test/basid/BaSID.js",
        srct_odds_url="https://srct.test/odds/{sid}.js",
        srct_asianodds_url="https://srct.test/asian/{sid}",
        srct_overdown_url="https://srct.test/overdown/{sid}",
        srct_bfdata_url="https://srct.test/bfdata_ut.js",
    )
    store = CorpusStore(settings.corpus_root)
    # Seed a gap-filled in-scope unfinished match already in srct_shift_matches
    store.upsert_shift_match(
        {
            "sid": "777001",
            "league": "英超",
            "home": "主队G",
            "away": "客队G",
            "kickoff_utc": kickoff.isoformat(),
            "in_scope": 1,
            "capture_reason": srct_shift.CAPTURE_REASON_CORPUS,
            "beats": 1,
            "last_beat_at": "2026-12-30T03:00:00+00:00",
        }
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/basid/BaSID.js":
            # 777001 is ABSENT from Ba_Soccer!
            return httpx.Response(200, content=b'var Ba_Soccer="";')
        if request.url.path == "/odds/777001.js":
            js = (
                'var matchname_cn="英超";var scheduleId="777001";'
                'var hometeam_cn="主队G";var guestteam_cn="客队G";'
                'var MatchTime="2026,12-1,31,10,0,0";'
                "game=Array();gameDetail=Array();"
            )
            return httpx.Response(200, content=js.encode())
        return httpx.Response(200, content=b"var A=Array(0);")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        stats = srct_shift.run_shift(
            store,
            settings,
            client,
            now_fn=lambda: now,
            rate_limiter=srct.default_limiter()
            if hasattr(srct, "default_limiter")
            else None,
            sleeper=lambda _s: None,
        )
    store.close()
    assert "/odds/777001.js" in requested
    assert stats.daily_beats == 1


def test_fix_e_market_quote_uses_live_shift_rows_with_phase_pre(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    ko_utc = "2026-12-31T08:00:00+00:00"
    store.upsert_shift_match(
        {
            "sid": "888001",
            "league": "英超",
            "home": "主队L",
            "away": "客队L",
            "kickoff_utc": ko_utc,
            "in_scope": 1,
            "capture_reason": srct_shift.CAPTURE_REASON_CORPUS,
            "beats": 1,
            "last_beat_at": "2026-12-30T08:00:00+00:00",
        }
    )
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ASIANODDS_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.ASIANODDS_DATASET,
                "sid": "888001",
                "fetched_at": "2026-12-30T08:00:00+00:00",
                "parser_version": srct.BRONZE_VERSIONS[srct.ASIANODDS_DATASET],
                "payload": {
                    "books": [
                        {
                            "cid": 47,
                            "multi": "盘1",
                            "initial": {
                                "line": "半球",
                                "home_water": 0.90,
                                "away_water": 0.95,
                            },
                            "latest": {
                                "line": "半球",
                                "home_water": 0.92,
                                "away_water": 0.93,
                            },
                            "close": {
                                "line": "半球",
                                "home_water": 0.92,
                                "away_water": 0.93,
                            },
                        }
                    ]
                },
            }
        ],
    )
    report = srct_market.build_market_quotes(store)
    store.close()
    assert report.orphan_sids == 0
    parts = list(
        (store.root / "silver" / "srct" / srct_market.MARKET_DATASET).glob(
            "**/data.parquet"
        )
    )
    assert len(parts) == 1
    assert "_unknown" not in str(parts[0])
    rows = pq.read_table(parts[0]).to_pylist()
    assert len(rows) == 1
    assert rows[0]["bookmaker_id"] == "srct:ah:47"
    assert rows[0]["latest_phase"] == "pre"
    assert rows[0]["kickoff"] is not None


def test_fix_f_draw_results_sync_preserves_plus_2d_live_shift_link(
    db: sqlite3.Connection,
) -> None:
    today = date.fromisoformat(mapping.fx_store.beijing_business_date())
    plus_2d = (today + timedelta(days=2)).isoformat()
    ko_utc = f"{plus_2d}T12:00:00+00:00"
    _seed_fixture(
        db,
        fid=31,
        competition="日职",
        home="主队2D",
        away="客队2D",
        kickoff_utc=ko_utc,
        business_date=plus_2d,
    )
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status,
             meta, mapped_at, confirmed_at)
        VALUES (31, 'srct', '666031', 'kickoff_exact', 'linked', ?, ?, ?)
        """,
        (
            json.dumps({"origin": mapping.ORIGIN_LIVE_SHIFT}),
            "2026-12-30T01:00:00+00:00",
            "2026-12-30T01:00:00+00:00",
        ),
    )
    db.commit()

    con = duckdb.connect()
    con.execute(
        "CREATE TABLE fixture_universe(sid VARCHAR, league VARCHAR, "
        "kickoff TIMESTAMP, home VARCHAR, away VARCHAR, home_goals INTEGER, "
        "away_goals INTEGER, stage VARCHAR)"
    )
    # Empty day-page universe? Add 1 unrelated row so universe isn't empty
    con.execute(
        "INSERT INTO fixture_universe VALUES "
        "('1000', '英超', TIMESTAMP '2026-12-20 20:00:00', 'X', 'Y', 1, 0, '常规')"
    )
    try:
        # Simulate draw_results_sync: live_rows=None (checkpoint unknown)
        mapping.sync_fixture_links(db, con, live_rows=None)
    finally:
        con.close()

    link = db.execute(
        "SELECT source_match_id, status, confirmed_at "
        "FROM source_match_links WHERE fixture_id = 31"
    ).fetchone()
    assert link is not None
    assert link["source_match_id"] == "666031"
    assert link["status"] == "linked"
    assert link["confirmed_at"] is not None


def test_five_link_cid177_diagnosis_all_causes_and_propline_excluded(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
    cases = [
        ("ok", "confirmed", "501", True, True, True, True, now - timedelta(minutes=10)),
        (
            "unlinked",
            "unlinked",
            None,
            False,
            False,
            False,
            False,
            None,
        ),
        (
            "raw_missing_cid",
            "confirmed",
            "503",
            True,
            False,
            False,
            True,
            None,
        ),
        (
            "incomplete_three_way",
            "confirmed",
            "504",
            True,
            True,
            False,
            True,
            now - timedelta(minutes=5),
        ),
        (
            "silver_unmaterialized",
            "confirmed",
            "505",
            True,
            True,
            True,
            False,
            now - timedelta(minutes=5),
        ),
        (
            "stale_at_cutoff",
            "confirmed",
            "506",
            True,
            True,
            True,
            True,
            now - timedelta(minutes=45),
        ),
    ]
    for idx, (
        expected,
        link_state,
        sid,
        raw_present,
        raw_has_cid,
        three_way,
        silver_ok,
        obs_at,
    ) in enumerate(cases, start=1):
        res = cid177_diagnosis.classify_fixture_supply(
            fixture_id=idx,
            competition="英超",
            sid=sid,
            link_state=link_state,
            raw_present=raw_present,
            raw_has_cid=raw_has_cid,
            three_way_complete=three_way,
            silver_materialized=silver_ok,
            quote_observed_at=obs_at,
            as_of=now,
            propline_sentinel_present=(expected == "raw_missing_cid"),
        )
        assert res.first_cause == expected

    # End-to-end: propline:pinnacle must NOT count toward Source T primary denominator
    _seed_fixture(
        db,
        fid=41,
        competition="英超",
        home="主PP",
        away="客PP",
        kickoff_utc=(now + timedelta(hours=2)).isoformat(),
    )
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status,
             mapped_at, confirmed_at)
        VALUES (41, 'srct', '9941', 'manual', 'linked', ?, ?)
        """,
        (now.isoformat(), now.isoformat()),
    )
    obs_id = db.execute(
        """
        INSERT INTO quote_observations
            (source, observed_at, parse_version, raw_sha256, created_at)
        VALUES ('propline', ?, 'v1', ?, ?)
        """,
        (now.isoformat(), "a" * 64, now.isoformat()),
    ).lastrowid
    db.executemany(
        """
        INSERT INTO odds_snapshots
            (fixture_id, market_code, selection_code, source, odds,
             observed_at, captured_at, created_at, observation_id)
        VALUES (41, 'had', ?, 'propline:pinnacle', ?, ?, ?, ?, ?)
        """,
        [
            (sel, odds, now.isoformat(), now.isoformat(), now.isoformat(), obs_id)
            for sel, odds in zip("hda", (2.1, 3.3, 3.5), strict=True)
        ],
    )
    db.commit()
    report = cid177_diagnosis.diagnose_onsale_cid177(db, now=now)
    assert report["propline_excluded_from_denominator"] is True
    assert report["primary_ok_n"] == 0
    assert report["primary_ok_pct"] == 0.0
    assert report["propline_sentinel_n"] == 1
    assert report["cause_counts"] == {"raw_missing_cid": 1}


def test_cross_calibrate_requires_dev_ledger_and_uses_shin(tmp_path: Path) -> None:
    journal = tmp_path / "ledger.sqlite"
    with research_ledger.ledger(journal, create=True) as lj:
        lj.append(
            [
                research_ledger.Entry(
                    "touch", "dev1", "M0", ("sid:1", "sid:2"), "historical"
                )
            ]
        )
        access = lj.access()
        # Same quotes for cid3 -> 0.00pp diff; slightly wider for cid8
        samples = [
            {
                "entity_id": "sid:1",
                "quotes": {
                    "177": (2.10, 3.40, 3.60),
                    "3": (2.10, 3.40, 3.60),
                    "8": (2.40, 3.30, 2.95),
                },
            },
            {
                "entity_id": "sid:2",
                "quotes": {
                    "177": (1.80, 3.60, 4.50),
                    "3": (1.81, 3.59, 4.48),
                    "8": (2.05, 3.40, 3.60),
                },
            },
        ]
        res = cid177_diagnosis.cross_calibrate_candidate_anchors(
            samples, access=access, candidate_cids=("3", "8"), threshold_pp=0.5
        )
        assert res["whitelist_modified"] is False
        by_cid = {c["cid"]: c for c in res["candidates"]}
        assert by_cid["3"]["overlap_n"] == 2
        assert by_cid["3"]["within_threshold"] is True
        assert by_cid["3"]["mae_pp"] < 0.5
        assert by_cid["8"]["within_threshold"] is False
        # Independent check against odds_math.shin_implied on sample 2
        p177 = shin_implied((1.80, 3.60, 4.50))
        p3 = shin_implied((1.81, 3.59, 4.48))
        expected_s2_mae = (
            sum(abs(a - b) for a, b in zip(p3, p177, strict=True)) / 3 * 100
        )
        assert by_cid["3"]["mae_pp"] == pytest.approx(expected_s2_mae / 2, abs=1e-3)

        # Untouched/holdout entity fails closed
        with pytest.raises(PermissionError):
            cid177_diagnosis.cross_calibrate_candidate_anchors(
                [{"entity_id": "sid:holdout", "quotes": {"177": (2.0, 3.2, 3.8)}}],
                access=access,
                candidate_cids=("3",),
            )


def test_daytime_apac_vs_overnight_eu_pre_salestop_split() -> None:
    # 15:00 CST = 07:00 UTC -> effective_salestop 14:00 CST < 22:00 CST (daytime APAC)
    apac_ko = datetime(2026, 12, 30, 7, 0, tzinfo=UTC)
    # 03:00 CST next day = 19:00 UTC -> effective_salestop 22:00 CST truncated (EU)
    eu_ko = datetime(2026, 12, 30, 19, 0, tzinfo=UTC)

    apac_info = decision_window.classify_salestop_window(apac_ko, "日职")
    assert apac_info.is_daytime_apac is True
    assert apac_info.is_highlighted_apac is True
    assert apac_info.window_bucket == "daytime_apac"

    eu_info = decision_window.classify_salestop_window(eu_ko, "英超")
    assert eu_info.is_daytime_apac is False
    assert eu_info.is_highlighted_apac is False
    assert eu_info.window_bucket == "overnight_european"

    split = decision_window.pre_salestop_joint_supply_split(
        [
            {
                "kickoff_utc": apac_ko,
                "competition": "日职",
                "raw_11v11_starters": True,
                "mapped_22_22_confirmed": True,
                "player_impact_non_null": True,
                "hhad_int_line_and_sharp_ah": True,
            },
            {
                "kickoff_utc": datetime(2026, 12, 30, 8, 30, tzinfo=UTC),
                "competition": "澳超",
                "raw_11v11_starters": True,
                "mapped_22_22_confirmed": False,
                "player_impact_non_null": False,
                "hhad_int_line_and_sharp_ah": True,
            },
            {
                "kickoff_utc": eu_ko,
                "competition": "英超",
                "raw_11v11_starters": False,
                "mapped_22_22_confirmed": False,
                "player_impact_non_null": False,
                "hhad_int_line_and_sharp_ah": False,
            },
        ]
    )
    apac = split["daytime_apac"]
    eu = split["overnight_european"]
    assert apac["fixtures_n"] == 2
    assert apac["raw_11v11_starters_pct"] == 100.0
    assert apac["mapped_22_22_lineup_confirmed_pct"] == 50.0
    assert apac["srct_player_impact_non_null_pct"] == 50.0
    assert apac["hhad_integer_line_and_sharp_ah_joint_pct"] == 100.0
    assert eu["fixtures_n"] == 1
    assert eu["raw_11v11_starters_pct"] == 0.0
    assert set(split["highlighted_apac_competitions"]) == {"日职", "澳超"}


def test_read_only_disk_byte_attribution_deduplicates_nested_paths(
    tmp_path: Path,
) -> None:
    root = tmp_path / "goalx-data"
    lake = root / "lake"
    for rel, size in [
        ("workstation/workstation.sqlite", 1000),
        ("reference/reference.sqlite", 2000),
        ("catalog/catalog.sqlite", 3000),
        ("lake/raw/a.js", 4000),
        ("lake/bronze/b.gz", 5000),
        ("lake/silver/c.parquet", 6000),
        ("lake/gold/d.parquet", 7000),
        ("runtime/lock", 500),
        ("backups/bk.sqlite", 8000),
    ]:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)

    report = research_audit.inventory(
        StorageLayout(root, lake, backup_dir=root / "backups"), disk_warning_gib=15.0
    )
    attr = report["volume_attribution"]
    assert attr["read_only"] is True
    assert attr["auto_delete"] is False
    domains = attr["domain_bytes"]
    assert domains["workstation"] == 1000
    assert domains["reference"] == 2000
    assert domains["catalog"] == 3000
    assert domains["lake/raw"] == 4000
    assert domains["lake/bronze"] == 5000
    assert domains["lake/silver+gold"] == 13000
    assert domains["runtime"] == 500
    assert domains["backups"] == 8000
    assert attr["goalx_total_bytes"] == 36500
    assert (
        attr["full_remat_breaker_headroom_bytes"]
        == attr["volume_free_bytes"] - 10 * 1024**3
    )
    assert attr["alert_headroom_bytes"] == attr["volume_free_bytes"] - 15 * 1024**3
    assert attr["non_goalx_volume_used_bytes"] == max(
        0, attr["volume_used_bytes"] - attr["goalx_total_bytes"]
    )
    # 100% read-only: files untouched
    assert (root / "workstation/workstation.sqlite").stat().st_size == 1000
