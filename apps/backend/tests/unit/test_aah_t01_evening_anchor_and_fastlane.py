"""Ticket 01 (Ex-A1) Seam 1 & Seam 2 tests: evening anchor & pre-SaleStop fast-lane."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from apscheduler.triggers.cron import CronTrigger

from goalx_backend import datasets, rate_limit, schedules, tasks
from goalx_backend.api import ops as ops_api
from goalx_backend.config import Settings
from goalx_backend.data import decision_supply as ds
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct_shift
from goalx_backend.evaluation.baseline_freeze import (
    STRICT_RECORDED,
    effective_cutoff,
    eu_evidence,
    freeze_anchor_baselines,
    replay_eu_consensus,
)
from goalx_backend.markets import SELECTIONS
from goalx_backend.models import MatchCodeInput, SaleStatusInput, SnapshotInput, Tier

BEIJING = ZoneInfo("Asia/Shanghai")


def _cron_times_on_day(cron: str, day_iso: str) -> list[str]:
    tz = BEIJING
    trigger = CronTrigger.from_crontab(cron, timezone=tz)
    cursor = datetime.fromisoformat(f"{day_iso}T00:00:00").replace(
        tzinfo=tz
    ) - timedelta(seconds=1)
    end = datetime.fromisoformat(f"{day_iso}T23:59:59").replace(tzinfo=tz)
    hits: list[str] = []
    prev: datetime | None = None
    for _ in range(500):
        nxt = trigger.get_next_fire_time(prev, cursor)
        if nxt is None or nxt > end:
            break
        hits.append(nxt.strftime("%H:%M"))
        prev = nxt
        cursor = nxt + timedelta(seconds=1)
    return hits


def test_evening_baseline_freeze_split_and_official_capture_coverage() -> None:
    jobs = schedules.build_jobs()

    # Baseline freeze split: daytime 12:33/16:33, evening 21:03 (never 21:33).
    assert _cron_times_on_day(jobs["baseline-freeze"].cron, "2026-12-31") == [
        "12:33",
        "16:33",
    ]
    assert "baseline-freeze-evening" in jobs
    evening_bf = jobs["baseline-freeze-evening"]
    assert evening_bf.name == "protocol-v1-evening"
    assert evening_bf.job_name == "baseline-freeze"
    assert evening_bf.timezone == "Asia/Shanghai"
    assert evening_bf.catchup is False
    assert _cron_times_on_day(evening_bf.cron, "2026-12-31") == ["21:03"]
    assert "baseline-freeze-evening" in schedules.RESUME_DEPLOYMENTS

    # Official Jingcai capture windows cover 12:30, 16:30, and 21:00.
    window_times = sorted(
        {
            hhmm
            for key, job in jobs.items()
            if key.startswith("daily-capture-window")
            for hhmm in _cron_times_on_day(job.cron, "2026-12-31")
        }
    )
    assert window_times == ["12:30", "16:30", "21:00"]
    evening_cap = jobs["daily-capture-window-evening"]
    assert evening_cap.name == "protocol-v1-window-evening"
    assert evening_cap.job_name == "daily-capture"
    assert evening_cap.timezone == "Asia/Shanghai"
    assert evening_cap.catchup is False
    assert "daily-capture-window-evening" in schedules.RESUME_DEPLOYMENTS
    assert (
        "daily-capture-window-evening"
        in ops_api._RECOVERY_SCHEDULER_OVERLAPS["ingest_jingcai"]
    )


def test_evening_anchor_2103_not_capped_and_strict_replay_recorded(
    db: sqlite3.Connection,
) -> None:
    business_date = "2026-12-31"
    fire_bj = datetime(2026, 12, 31, 21, 3, 0, tzinfo=BEIJING)
    cutoff_iso = effective_cutoff("21:00", business_date, fire_bj)
    grace_cap_iso = (
        datetime(2026, 12, 31, 21, 30, 0, tzinfo=BEIJING)
        .astimezone(UTC)
        .isoformat(timespec="seconds")
    )

    assert cutoff_iso == fire_bj.astimezone(UTC).isoformat(timespec="seconds")
    assert cutoff_iso < grace_cap_iso

    comp = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home = fx_store.upsert_team(db, "晚锚主队")
    away = fx_store.upsert_team(db, "晚锚客队")
    ko_iso = "2027-01-01T00:00:00+00:00"
    fid = fx_store.upsert_fixture(db, comp, ko_iso, home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=business_date,
            code="周四001",
        ),
    )
    obs_2100 = (
        datetime(2026, 12, 31, 21, 0, 4, tzinfo=BEIJING).astimezone(UTC).isoformat()
    )
    for sel, odds in zip(SELECTIONS, (2.0, 3.4, 3.6), strict=True):
        fx_store.insert_odds_snapshot(
            db,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="sporttery",
                odds=odds,
                captured_at=obs_2100,
                observed_at=obs_2100,
            ),
        )
    fx_store.append_sale_status(
        db,
        SaleStatusInput(
            fixture_id=fid,
            market_code=None,
            sale_state="on_sale",
            observed_at=obs_2100,
        ),
    )
    # Seed confirmed Source T link & eu_consensus evidence matching 21:03 read window.
    sid = "9001001"
    mapping.link_fixture_sid(
        db,
        fid,
        sid,
        method="primary_key",
        meta={
            mapping.CONFIRMED_FACTS: [
                "晚锚主队",
                "晚锚客队",
                "2027-01-01T08:00:00",
                "晚锚主队",
                "晚锚客队",
                "英超",
                "英超",
            ]
        },
        now=obs_2100,
    )
    db.commit()

    stats = freeze_anchor_baselines(
        db,
        anchor_label="21:00",
        cutoff_at=cutoff_iso,
        business_date=business_date,
    )
    assert stats.jc_frozen == 1

    # Verify JC observed age at 21:03 freeze is ~3 minutes (21:00:04 -> 21:03:00).
    jc_row = db.execute(
        """
        SELECT cutoff_at, observed_at FROM market_baseline_snapshots
        WHERE fixture_id = ? AND anchor_label = '21:00' AND source = 'jc_official'
        """,
        (fid,),
    ).fetchone()
    assert jc_row["cutoff_at"] == cutoff_iso
    obs_map = json.loads(str(jc_row["observed_at"]))
    age = datetime.fromisoformat(cutoff_iso) - datetime.fromisoformat(obs_map["h"])
    assert timedelta(minutes=2) <= age <= timedelta(minutes=3)

    # Verify eu_consensus recorded at 21:03:05 produces strict_replay == "recorded".
    from goalx_backend.data import quote_evidence

    identity = mapping.srct_identity(db, fid, as_of=cutoff_iso)
    rows = quote_evidence.rows_of_books(
        {
            "srct:1x2:177": (2.05, 3.45, 3.55, obs_2100, obs_2100),
            "srct:1x2:115": (2.08, 3.40, 3.50, obs_2100, obs_2100),
            "srct:1x2:281": (2.02, 3.50, 3.60, obs_2100, obs_2100),
        }
    )
    probs = quote_evidence.eu_consensus_asof(db, fid, cutoff_iso, sid=sid, rows=rows)
    assert probs is not None
    evidence = eu_evidence(identity, rows)
    db.execute(
        """
        INSERT INTO market_baseline_snapshots
        (business_date, fixture_id, anchor_label, cutoff_at, source, market,
         prices, observed_at, sale_state, created_at, evidence)
        VALUES (?, ?, '21:00', ?, 'eu_consensus', 'had', ?, NULL, 'on_sale', ?, ?)
        """,
        (
            business_date,
            fid,
            cutoff_iso,
            json.dumps(probs, sort_keys=True),
            datetime(2026, 12, 31, 21, 3, 5, tzinfo=BEIJING)
            .astimezone(UTC)
            .isoformat(timespec="seconds"),
            json.dumps(evidence, sort_keys=True),
        ),
    )
    db.commit()

    replay = replay_eu_consensus(db, fid, cutoff_iso)
    assert replay is not None
    assert replay["strict_replay"] == STRICT_RECORDED
    assert replay["recorded_match"] is True


def _mock_1x2_body(sid: str, home: str, away: str, ko_utc: datetime) -> bytes:
    mt = (
        f"{ko_utc.year},{ko_utc.month}-1,{ko_utc.day},"
        f"{ko_utc.hour:02d},{ko_utc.minute:02d},00"
    )
    return (
        f'var ScheduleID={sid};var MatchTime="{mt}";'
        f'var hometeam_cn="{home}";var guestteam_cn="{away}";var matchname_cn="英超";'
        f'game=Array("177|100|book|2.3|3|4|x|x|x|x|2.5|3.5|3|x|x|x|x|x|x|x|{mt}|");'
        f'gameDetail=Array("100^4.00|2.00|2.00|12-31 20:55|1|1|1|2026;");'
    ).encode()


def _mock_lines_body(sid: str, market: str) -> bytes:
    title = "亚指指数" if market == "ah" else "大小指数"
    line = "半球" if market == "ah" else "2.5"
    return (
        f"{title}<tr><td>x</td><td>source</td><td>盘1</td>"
        f"<td>0.8</td><td>{line}</td><td>0.8</td>"
        f"<td>0.90</td><td>{line}</td><td>0.86</td>"
        f"<td>0.7</td><td>{line}</td><td>0.7</td>"
        f"<td><a href=/changeDetail/test.aspx?id={sid}&companyID=47>x</a></td></tr>"
    ).encode()


def _fastlane_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        srct_odds_url="https://mock.srct.local/1x2d/{sid}.js",
        srct_asianodds_url="https://mock.srct.local/asian/{sid}.htm",
        srct_overdown_url="https://mock.srct.local/overdown/{sid}.htm",
    )


def _seed_fastlane_fixture(
    db: sqlite3.Connection,
    *,
    tag: str,
    business_date: str,
    code: str,
    ko_utc: datetime,
    sid: str | None,
    confirmed: bool,
    sale_state: str,
    obs_at: datetime,
) -> tuple[int, str, str]:
    comp = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home_name = f"快主{tag}"
    away_name = f"快客{tag}"
    home = fx_store.upsert_team(db, home_name)
    away = fx_store.upsert_team(db, away_name)
    fid = fx_store.upsert_fixture(db, comp, ko_utc.isoformat(), home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=business_date,
            code=code,
        ),
    )
    fx_store.append_sale_status(
        db,
        SaleStatusInput(
            fixture_id=fid,
            market_code=None,
            sale_state=sale_state,
            observed_at=obs_at.isoformat(),
        ),
    )
    if sid is not None:
        ko_bj_naive = ko_utc.astimezone(BEIJING).replace(tzinfo=None).isoformat()
        if confirmed:
            mapping.link_fixture_sid(
                db,
                fid,
                sid,
                method="primary_key",
                meta={
                    mapping.CONFIRMED_FACTS: [
                        home_name,
                        away_name,
                        ko_bj_naive,
                        home_name,
                        away_name,
                        "英超",
                        "英超",
                    ]
                },
                now=(obs_at - timedelta(hours=2)).isoformat(),
            )
        else:
            mapping.link_fixture_sid(
                db,
                fid,
                sid,
                method="kickoff_exact",
                meta={},
                now=(obs_at - timedelta(hours=2)).isoformat(),
            )
    db.commit()
    return fid, home_name, away_name


def _seed_prior_receipt(
    db: sqlite3.Connection,
    *,
    fid: int,
    sid: str,
    home: str,
    away: str,
    ko_utc: datetime,
    confirmed_at: datetime,
    received_at: datetime,
    markets: tuple[ds.Market, ...] = ("1x2",),
) -> None:
    target = ds.Target(
        fid=fid,
        sid=sid,
        confirmed_at=confirmed_at,
        kickoff=ko_utc,
        cutoff=datetime(2026, 12, 31, 14, 0, tzinfo=UTC),  # 22:00 CST SaleStop
        teams=(home, away, "英超"),
    )
    ref_by_market: dict[ds.Market, str] = {
        "1x2": f"srct/odds_1x2d/{sid}@decision.js",
        "ah": f"srct/odds_ah/{sid}@decision.xml",
        "ou": f"srct/odds_ou/{sid}@decision.xml",
        "ht_ah": f"srct/odds_ht_ah/{sid}@decision.xml",
        "ht_ou": f"srct/odds_ht_ou/{sid}@decision.xml",
    }
    book_by_market: dict[ds.Market, str] = {
        "1x2": "srct:1x2:177",
        "ah": "srct:ah:23",
        "ou": "srct:ou:23",
        "ht_ah": "srct:ht_ah:23",
        "ht_ou": "srct:ht_ou:23",
    }
    for market in markets:
        page = ds.Page(
            target=target,
            market=market,
            requested=received_at - timedelta(seconds=1),
            received=received_at,
            published=received_at,
            digest="a" * 64,
            ref=ref_by_market[market],
            prices=(
                ds.Price(bookmaker=book_by_market[market], values=(2.0, 3.4, 3.6)),
            ),
        )
        ok = ds.publish(db, page, lambda: received_at)
        assert ok is True


def test_fastlane_dataset_registered_in_process_no_catchup() -> None:
    from apscheduler.triggers.cron import CronTrigger

    jobs = schedules.build_jobs()
    assert "srct-pre-salestop-fastlane" in jobs
    job = jobs["srct-pre-salestop-fastlane"]
    assert job.cron == "5,10,20,25,35,40,50,55 * * * *"
    assert job.timezone == "Asia/Shanghai"
    assert job.catchup is False
    assert job.heavy is False
    assert "srct-pre-salestop-fastlane" in datasets._NO_CATCHUP_DATASETS
    assert "srct-pre-salestop-fastlane" in schedules.RESUME_DEPLOYMENTS

    # Verify non-quarter-hour stagger: zero overlap with srct-shift (*/15)
    trigger = CronTrigger.from_crontab(job.cron, timezone=BEIJING)
    cursor = datetime(2026, 12, 31, 21, 0, 0, tzinfo=BEIJING) - timedelta(seconds=1)
    prev: datetime | None = None
    fired_minutes: list[int] = []
    for _ in range(8):
        nxt = trigger.get_next_fire_time(prev, cursor)
        assert nxt is not None
        fired_minutes.append(nxt.minute)
        prev = nxt
        cursor = nxt + timedelta(seconds=1)
    assert fired_minutes == [5, 10, 20, 25, 35, 40, 50, 55]
    assert set(fired_minutes).isdisjoint({0, 15, 30, 45})


def _seed_fastlane_board(
    conn: sqlite3.Connection,
    now_utc: datetime,
) -> dict[str, tuple[str, str, datetime]]:
    ko_tonight = datetime(2026, 12, 31, 19, 0, 0, tzinfo=UTC)  # 03:00 CST (+1d)
    ko_tomorrow = datetime(2027, 1, 1, 19, 0, 0, tzinfo=UTC)  # >20h to SaleStop
    receipt_old = now_utc - timedelta(minutes=9)  # 21:01 CST (>=4m old -> fetch!)
    receipt_fresh = now_utc - timedelta(minutes=2)  # 21:08 CST (<4m old -> skip!)

    expected_sids: dict[str, tuple[str, str, datetime]] = {}
    for i in range(6):
        sid = f"8100{i}"
        fid, h, a = _seed_fastlane_fixture(
            conn,
            tag=f"IN{i}",
            business_date="2026-12-31",
            code=f"周四00{i + 1}",
            ko_utc=ko_tonight,
            sid=sid,
            confirmed=True,
            sale_state="on_sale",
            obs_at=receipt_old,
        )
        _seed_prior_receipt(
            conn,
            fid=fid,
            sid=sid,
            home=h,
            away=a,
            ko_utc=ko_tonight,
            confirmed_at=receipt_old - timedelta(hours=2),
            received_at=receipt_old,
        )
        expected_sids[sid] = (h, a, ko_tonight)

    # 1 extra in-window confirmed fixture with fresh (<4m) receipt -> skip
    fresh_fid, fh, fa = _seed_fastlane_fixture(
        conn,
        tag="FRESH",
        business_date="2026-12-31",
        code="周四090",
        ko_utc=ko_tonight,
        sid="819001",
        confirmed=True,
        sale_state="on_sale",
        obs_at=receipt_old,
    )
    _seed_prior_receipt(
        conn,
        fid=fresh_fid,
        sid="819001",
        home=fh,
        away=fa,
        ko_utc=ko_tonight,
        confirmed_at=receipt_old - timedelta(hours=2),
        received_at=receipt_fresh,
        markets=ds.MARKETS,
    )

    # 1 extra in-window confirmed fixture with stopped sale_state -> skip
    _seed_fastlane_fixture(
        conn,
        tag="STOP",
        business_date="2026-12-31",
        code="周四091",
        ko_utc=ko_tonight,
        sid="819002",
        confirmed=True,
        sale_state="stopped",
        obs_at=now_utc - timedelta(minutes=1),
    )

    # 40 distant next-day fixtures (>20h to SaleStop) -> skip
    for i in range(40):
        _seed_fastlane_fixture(
            conn,
            tag=f"FAR{i}",
            business_date="2027-01-01",
            code=f"周五{i + 1:03d}",
            ko_utc=ko_tomorrow,
            sid=f"8200{i:02d}",
            confirmed=True,
            sale_state="on_sale",
            obs_at=receipt_old,
        )

    # 3 candidate (unconfirmed) fixtures in window -> skip
    for i in range(3):
        _seed_fastlane_fixture(
            conn,
            tag=f"CAND{i}",
            business_date="2026-12-31",
            code=f"周四08{i}",
            ko_utc=ko_tonight,
            sid=f"8300{i}",
            confirmed=False,
            sale_state="on_sale",
            obs_at=receipt_old,
        )
    conn.commit()
    return expected_sids


def test_fastlane_filters_6_confirmed_in_window_skips_distant_and_candidates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _fastlane_settings(tmp_path)
    from goalx_backend.db import connect as db_connect
    from goalx_backend.db import migrate

    conn = db_connect(settings.db_path)
    migrate(conn)
    now_utc = datetime(2026, 12, 31, 13, 10, 0, tzinfo=UTC)  # 21:10 CST (50m left)
    stop_utc = datetime(2026, 12, 31, 14, 0, 0, tzinfo=UTC)  # 22:00 CST SaleStop
    expected_sids = _seed_fastlane_board(conn, now_utc)
    conn.close()

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        sid = url.rsplit("/", 1)[1].split(".", 1)[0]
        if "/1x2d/" in url:
            h, a, ko = expected_sids[sid]
            return httpx.Response(200, content=_mock_1x2_body(sid, h, a, ko))
        if "/asian/" in url:
            return httpx.Response(200, content=_mock_lines_body(sid, "ah"))
        if "/overdown/" in url:
            return httpx.Response(200, content=_mock_lines_body(sid, "ou"))
        return httpx.Response(404)

    bucket = rate_limit.PriorityTokenBucket(rate_per_minute=6000.0, capacity=20.0)
    prev_bucket = rate_limit.reset_srct_priority_bucket(bucket)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            summary = tasks.srct_pre_salestop_fastlane(
                settings=settings,
                client=client,
                now_fn=lambda: now_utc,
                sleeper=lambda _s: None,
            )
    finally:
        rate_limit.reset_srct_priority_bucket(prev_bucket)

    assert summary["candidates"] == 6
    assert summary["requests"] == 18  # 6 fixtures × (1x2, ah, ou)
    assert len(requested_urls) == 18
    fetched_sids = {u.rsplit("/", 1)[1].split(".", 1)[0] for u in requested_urls}
    assert fetched_sids == set(expected_sids)
    # All requests acquired through shared process-wide bucket as PRIORITY_LIVE.
    assert bucket.stats()["granted"] == {rate_limit.PRIORITY_LIVE: 18}
    # Verify cutoff stored on receipts is the true SaleStop UTC deadline.
    conn_ro = db_connect(settings.db_path, readonly=True)
    try:
        rows = conn_ro.execute(
            """
            SELECT summary FROM quote_observations
            WHERE source = 'srct-decision' AND observed_at = ?
            """,
            (now_utc.isoformat(timespec="microseconds"),),
        ).fetchall()
        assert len(rows) == 18
        for r in rows:
            page = ds.Page.model_validate_json(r["summary"])
            assert page.target.cutoff == stop_utc
    finally:
        conn_ro.close()


def test_fastlane_empty_window_makes_zero_http_requests(tmp_path: Path) -> None:
    settings = _fastlane_settings(tmp_path)
    from goalx_backend.db import connect as db_connect
    from goalx_backend.db import migrate

    conn = db_connect(settings.db_path)
    migrate(conn)
    conn.close()
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    # 03:00 CST — outside any SaleStop 60m window.
    now_utc = datetime(2026, 12, 30, 19, 0, 0, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = tasks.srct_pre_salestop_fastlane(
            settings=settings,
            client=client,
            now_fn=lambda: now_utc,
            sleeper=lambda _s: None,
        )
    assert summary["candidates"] == 0
    assert summary["requests"] == 0
    assert calls == 0


def test_fastlane_priority_live_preempts_backfill_under_30pm_ceiling(
    tmp_path: Path,
) -> None:
    # Shared bucket with 30/min ceiling (verified via config) and fast test clock
    # proving strict PRIORITY_LIVE > PRIORITY_BACKFILL preemption.
    prod_bucket = rate_limit.srct_priority_bucket()
    assert prod_bucket._rate_per_sec == pytest.approx(30.0 / 60.0)

    bucket = rate_limit.PriorityTokenBucket(rate_per_minute=600.0, capacity=1.0)
    assert bucket.try_acquire(rate_limit.PRIORITY_LIVE) is True  # drain initial token

    order: list[str] = []
    bf_started = threading.Event()

    def backfill_worker() -> None:
        bf_started.set()
        assert bucket.acquire(rate_limit.PRIORITY_BACKFILL, timeout=5.0) is True
        order.append("backfill")

    t_bf = threading.Thread(target=backfill_worker)
    t_bf.start()
    bf_started.wait(timeout=2.0)
    time.sleep(0.01)

    settings = _fastlane_settings(tmp_path)
    from goalx_backend.db import connect as db_connect
    from goalx_backend.db import migrate

    conn = db_connect(settings.db_path)
    migrate(conn)
    now_utc = datetime(2026, 12, 31, 13, 10, 0, tzinfo=UTC)
    ko = datetime(2026, 12, 31, 19, 0, 0, tzinfo=UTC)
    _seed_fastlane_fixture(
        conn,
        tag="PREEMPT",
        business_date="2026-12-31",
        code="周四001",
        ko_utc=ko,
        sid="890001",
        confirmed=True,
        sale_state="on_sale",
        obs_at=now_utc - timedelta(minutes=10),
    )
    conn.commit()
    conn.close()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/1x2d/" in url:
            return httpx.Response(
                200, content=_mock_1x2_body("890001", "快主PREEMPT", "快客PREEMPT", ko)
            )
        if "/asian/" in url:
            return httpx.Response(200, content=_mock_lines_body("890001", "ah"))
        return httpx.Response(200, content=_mock_lines_body("890001", "ou"))

    store = CorpusStore(settings.corpus_root)
    conn_run = db_connect(settings.db_path)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            res = srct_shift.run_pre_salestop_fastlane(
                store,
                settings,
                client,
                conn_run,
                now_fn=lambda: now_utc,
                priority_bucket=bucket,
                sleeper=lambda _s: None,
                jitter=None,
            )
        order.append("fastlane_done")
    finally:
        conn_run.close()
        store.close()
    t_bf.join(timeout=5.0)

    assert res["requests"] == 3
    assert order == ["fastlane_done", "backfill"]
    assert bucket.stats()["granted"] == {
        rate_limit.PRIORITY_LIVE: 4,
        rate_limit.PRIORITY_BACKFILL: 1,
    }


def test_fastlane_refetches_partial_or_mixed_age_markets_skips_when_all_three_fresh(
    tmp_path: Path,
) -> None:
    """Ex-R1 Seam 2: 残缺或任一市场超龄时保留补抓；三市均 <4m 时 0 请求跳过。"""
    settings = _fastlane_settings(tmp_path)
    from goalx_backend.db import connect as db_connect
    from goalx_backend.db import migrate

    conn = db_connect(settings.db_path)
    migrate(conn)
    now_utc = datetime(2026, 12, 31, 13, 20, 0, tzinfo=UTC)  # 21:20 CST
    ko_utc = datetime(2026, 12, 31, 19, 0, 0, tzinfo=UTC)
    fresh_at = now_utc - timedelta(seconds=90)  # 21:18:30 CST (< 4m)
    stale_at = now_utc - timedelta(minutes=5)  # 21:15:00 CST (>= 4m)
    confirmed_at = stale_at - timedelta(hours=2)

    # Case 1: only 1x2 fresh (ah & ou missing after transient timeout) -> MUST select
    fid_partial, h1, a1 = _seed_fastlane_fixture(
        conn,
        tag="PARTIAL",
        business_date="2026-12-31",
        code="周四101",
        ko_utc=ko_utc,
        sid="891001",
        confirmed=True,
        sale_state="on_sale",
        obs_at=stale_at,
    )
    _seed_prior_receipt(
        conn,
        fid=fid_partial,
        sid="891001",
        home=h1,
        away=a1,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=fresh_at,
        markets=("1x2",),
    )

    # Case 2: 1x2 & ah fresh, but ou is 5m old -> MUST select (min age = 5m >= 4m)
    fid_mixed, h2, a2 = _seed_fastlane_fixture(
        conn,
        tag="MIXED",
        business_date="2026-12-31",
        code="周四102",
        ko_utc=ko_utc,
        sid="891002",
        confirmed=True,
        sale_state="on_sale",
        obs_at=stale_at,
    )
    _seed_prior_receipt(
        conn,
        fid=fid_mixed,
        sid="891002",
        home=h2,
        away=a2,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=stale_at,
        markets=("ou",),
    )
    _seed_prior_receipt(
        conn,
        fid=fid_mixed,
        sid="891002",
        home=h2,
        away=a2,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=fresh_at,
        markets=("1x2", "ah"),
    )

    # Case 3 (adjacent boundary): all three (1x2, ah, ou) fresh at 90s -> MUST skip
    fid_all_fresh, h3, a3 = _seed_fastlane_fixture(
        conn,
        tag="ALLFRESH",
        business_date="2026-12-31",
        code="周四103",
        ko_utc=ko_utc,
        sid="891003",
        confirmed=True,
        sale_state="on_sale",
        obs_at=stale_at,
    )
    _seed_prior_receipt(
        conn,
        fid=fid_all_fresh,
        sid="891003",
        home=h3,
        away=a3,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=fresh_at,
        markets=ds.MARKETS,
    )

    candidates = ds.fastlane_candidates(conn, now_utc)
    assert [t.sid for t in candidates] == ["891001", "891002"]

    # Fulfill remaining markets so all 3 fixtures have all 3 fresh -> 0 HTTP requests
    _seed_prior_receipt(
        conn,
        fid=fid_partial,
        sid="891001",
        home=h1,
        away=a1,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=fresh_at,
        markets=("ah", "ou"),
    )
    _seed_prior_receipt(
        conn,
        fid=fid_mixed,
        sid="891002",
        home=h2,
        away=a2,
        ko_utc=ko_utc,
        confirmed_at=confirmed_at,
        received_at=fresh_at,
        markets=("ou",),
    )
    conn.commit()
    conn.close()

    http_calls = 0

    def _forbid_http(_req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(500)

    with httpx.Client(transport=httpx.MockTransport(_forbid_http)) as client:
        summary = tasks.srct_pre_salestop_fastlane(
            settings=settings,
            client=client,
            now_fn=lambda: now_utc,
            sleeper=lambda _s: None,
        )
    assert summary["candidates"] == 0
    assert summary["requests"] == 0
    assert http_calls == 0
