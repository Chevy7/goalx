"""Ex-Q5. Recovery and decision publication run on an isolated board."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from goalx_backend.data import decision_supply as ds
from goalx_backend.data import fixtures, kernel_reads, mapping
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_decision, srct_shift
from goalx_backend.rate_limit import default_limiter

KICKOFF = datetime(2026, 11, 20, 20, tzinfo=UTC)
BEAT = KICKOFF - timedelta(hours=9, minutes=15)  # 18:45 北京
CUT = BEAT + timedelta(minutes=15)
SID = "3004001"


def _board(db):
    league = fixtures.upsert_competition(db, "英超")
    home, away = fixtures.upsert_team(db, "主队"), fixtures.upsert_team(db, "客队")
    fid = fixtures.upsert_fixture(db, league, KICKOFF.isoformat(), home, away)
    db.execute(
        """INSERT INTO match_codes(fixture_id,kind,business_date,code,source_match_id)
        VALUES (?,'jingcai','2026-11-20','周五001','1234')""",
        (fid,),
    )
    mapping.link_fixture_sid(
        db,
        fid,
        SID,
        method="primary_key",
        meta={
            mapping.CONFIRMED_FACTS: [
                "主队",
                "客队",
                "2026-11-21T04:00:00",
                "主队",
                "客队",
                "英超",
                "英超",
            ]
        },
        now=(BEAT - timedelta(hours=4)).isoformat(),
    )
    db.commit()
    return fid


def _one(sid=SID):
    return (
        f'var ScheduleID={sid};var MatchTime="2026,11-1,20,20,00,00";'
        'var hometeam_cn="主队";var guestteam_cn="客队";var matchname_cn="英超";'
        'game=Array("177|100|book|2.3|3|4|x|x|x|x|2.5|3.5|3|x|x|x|x|x|x|x|2026,11-1,20,10,00,00|");'
        'gameDetail=Array("100^4.00|2.00|2.00|11-20 18:20|1|1|1|2026;");'
    ).encode()


def _lines(market):
    title = "亚指指数" if market == "ah" else "大小指数"
    html = title
    for i, line in enumerate(("半球", "一球") if market == "ah" else ("2.5", "3"), 1):
        html += (
            f"<tr><td>x</td><td>source</td><td>盘{i}</td>"
            f"<td>0.8</td><td>{line}</td><td>0.8</td>"
            f"<td>0.90</td><td>{line}</td><td>0.86</td>"
            f"<td>0.7</td><td>{line}</td><td>0.7</td>"
            f"<td><a href=/changeDetail/test.aspx?id={SID}&companyID=47>x</a></td></tr>"
        )
    return html.encode()


def _collect(db, store, now, *, cap=600, fail=False, body=None, blocking=False):
    def one(sid):
        assert not db.in_transaction
        if fail:
            raise httpx.ReadTimeout("isolated")
        return _one(sid) if body is None else body

    feeds = {
        srct.ODDS_DATASET: one,
        srct.ASIANODDS_DATASET: lambda _: _lines("ah"),
        srct.OVERDOWN_DATASET: lambda _: _lines("ou"),
    }
    limiter = default_limiter()
    if blocking:
        for _ in range(srct.RATE_LIMIT_PER_MINUTE):
            limiter.hit(srct.REQUEST_WINDOW)
    return srct_decision.Collector(
        db,
        store,
        feeds,
        limiter,
        None,
        srct.NightBudget(request_cap=cap),
        lambda _: None,
        lambda: now,
        srct_shift.parse_match_time,
    )


def test_daytime_and_official_targets_before_stop():
    ko = KICKOFF.replace(hour=8)
    planned = ds.cuts(ko)
    assert ko - timedelta(minutes=90) in planned
    assert max(planned) == ko - timedelta(minutes=65)
    assert ds.due_cut(ko, ko - timedelta(minutes=45)) is None
    assert ds.due_cut(ko, ko - timedelta(minutes=20)) is None
    assert ds.due_official(CUT - timedelta(minutes=5))
    assert ds.due_official(CUT + timedelta(minutes=5))


def test_repeated_same_content_gives_new_observation_and_no_new_price_change(
    db, tmp_path
):
    fid = _board(db)
    store = CorpusStore(tmp_path)
    try:
        store.ingest_raw(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            srct_shift.close_key(SID, srct.ODDS_DATASET),
            b"afternoon",
        )
        for index, at in enumerate((BEAT, BEAT + timedelta(hours=3))):
            plans = ds.calendar(db, at)
            collector = _collect(db, store, at)
            result = collector.run(plans)
            assert result == {"expected": 3, "published": 3}
            assert collector.raw_new == (3 if not index else 0)
            retry = _collect(db, store, at)
            assert retry.run(plans)["already_published"] == 3
            assert retry.attempts == 0
            read = at + timedelta(minutes=5)
            market = kernel_reads.decision_market_inputs(db, {fid: read})[fid]
            current = market.quotes_1x2[0]
            assert current.home_odds == 2.5
            assert current.observed_at == at
            assert current.source_published_at == BEAT.replace(minute=0)
            assert len(market.quotes_ou) == len(market.quotes_ah) == 2
            assert market.quotes_ah[0].side_a_odds == 1.90
            assert read - current.observed_at < timedelta(minutes=30)
        assert not ds.latest(db, {fid: at + timedelta(minutes=30, seconds=1)})
        assert not ds.latest(db, {fid: BEAT - timedelta(seconds=1)})
        db.execute(
            "UPDATE fixtures SET kickoff_utc=? WHERE id=?",
            ((KICKOFF + timedelta(hours=1)).isoformat(), fid),
        )
        assert not ds.latest(db, {fid: CUT})
    finally:
        store.close()


def test_budget_timeout_restart_and_withdrawal(db, tmp_path):
    fid = _board(db)
    store = CorpusStore(tmp_path)
    plans = ds.calendar(db, BEAT)
    try:
        locked = _collect(db, store, BEAT, blocking=True)
        assert locked.run(plans)["quota_or_deadline"] == 1
        assert locked.attempts == 0
        assert _collect(db, store, BEAT, fail=True).run(plans)["ReadTimeout"] == 1
        bad = _collect(db, store, BEAT, body=_one("499"))
        assert bad.run(plans)["changed_fixture"] == 1
        assert not ds.latest(db, {fid: CUT})
        worker = _collect(db, store, BEAT, cap=2)
        assert worker.run(plans)["published"] == 1
        assert worker.attempts == 1
        assert set(ds.latest(db, {fid: CUT})[fid]) == {"1x2"}
        retry = _collect(db, store, BEAT)
        assert retry.run(plans)["published"] == 2
        future = BEAT + timedelta(minutes=30)
        no_price = _one().replace(b"2.5|3.5|3", b"0|3.5|3")
        assert (
            _collect(db, store, future, body=no_price).run(ds.calendar(db, future))[
                "withdrawn"
            ]
            == 1
        )
        assert not kernel_reads.decision_market_inputs(db, {fid: future})[
            fid
        ].quotes_1x2
    finally:
        store.close()


def test_late_activation_does_not_advance_or_rewrite_previous_page(db):
    fid = _board(db)
    plan = ds.calendar(db, BEAT)[0]
    page = ds.Page(
        target=plan,
        market="1x2",
        requested=BEAT,
        received=BEAT,
        published=BEAT,
        digest="1" * 64,
        ref="test",
        prices=(),
    )
    assert not ds.publish(db, page, lambda: CUT + timedelta(seconds=1))
    assert not ds.latest(db, {fid: CUT})
    assert not ds.published_keys(db, CUT)
    assert ds.publish(db, page, lambda: CUT - timedelta(seconds=10))
    assert not ds.latest(db, {fid: CUT - timedelta(seconds=11)})
    assert not ds.latest(db, {fid: CUT})[fid]["1x2"].prices
    with pytest.raises(ValueError, match="aware"):
        ds.cuts(datetime(2026, 1, 1))


def test_warmup_capture_uses_spare_quota_and_bound_players(db, tmp_path):
    import json

    from goalx_backend.data import news

    _board(db)
    store = CorpusStore(tmp_path)

    def side(t):
        return {
            "teamId": t,
            "starters": [
                {
                    "id": t * 20 + i,
                    "name": f"p{i}",
                    "position": "GK" if i == 0 else "CB",
                }
                for i in range(11)
            ],
        }

    body = (
        "var jsonData = "
        + json.dumps({"lineup": {"confirmed": True, "home": side(1), "away": side(2)}})
    ).encode()
    at = KICKOFF - timedelta(hours=1)

    def stats(_):
        assert not db.in_transaction
        return body

    try:
        plans = ds.calendar(db, at, auxiliary=True)
        assert len(plans) == 1
        assert ds.calendar(db, at) == []
        for cap, expected in [(1, 0), (4, 1)]:
            worker = _collect(db, store, at, cap=cap)
            worker.fetchers = {srct.STATS_DATASET: stats}
            result = worker.run_news(plans, lambda ids, _: {p: "tm:" + p for p in ids})
            assert result.get("news_confirmed", 0) == expected
            assert worker.attempts == expected
            assert worker.budget.requests == expected
        assert (
            len(list(store.silver_path(news.PROVIDER, news.DATASET).rglob("*.parquet")))
            == 1
        )
    finally:
        store.close()


def test_auxiliary_before_final_daytime_stop(db):
    fid = _board(db)
    ko = KICKOFF.replace(hour=8)
    db.execute("update fixtures set kickoff_utc=? where id=?", (ko.isoformat(), fid))
    db.commit()
    at = ko - timedelta(minutes=75)
    plans = ds.calendar(db, at, auxiliary=True)
    assert len(plans) == 1
    assert plans[0].cutoff == ko - timedelta(minutes=65)


def _had_receipt(db, path, at):
    from goalx_backend.config import Settings
    from goalx_backend.data.ingest import sporttery

    date = "2026-11-20"
    match = {
        "matchId": 1234,
        "sellStatus": "1",
        "matchNumStr": "周五001",
        "leagueAbbName": "英超",
        "leagueAllName": "英超",
        "homeTeamAllName": "主队",
        "awayTeamAllName": "客队",
        "matchDate": "2026-11-21",
        "matchTime": "04:00:00",
        "bettingSingle": 0,
        "had": {
            "h": "2.30",
            "d": "3.30",
            "a": "3.00",
            "updateDate": date,
            "updateTime": "20:55:00",
        },
        "poolList": [
            {
                "poolCode": "HAD",
                "single": 0,
                "allUp": 1,
                "bettingAllup": 1,
                "poolStatus": "Selling",
            }
        ],
    }
    payload = {
        "errorCode": "0",
        "value": {"matchInfoList": [{"businessDate": date, "subMatchList": [match]}]},
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as client:
        sporttery.capture_jingcai(db, Settings(), client, raw_root=path, now=at)


def test_current_window_and_fixed_anchor_use_the_same_receipt(db, tmp_path):
    import json

    from goalx_backend.data import ops_sentinel
    from goalx_backend.evaluation import baseline_freeze as bf

    fid = _board(db)
    at = BEAT + timedelta(hours=2)
    cut = at + timedelta(minutes=15)
    store = CorpusStore(tmp_path)
    try:
        assert _collect(db, store, at).run(ds.calendar(db, at))["published"] == 3
    finally:
        store.close()
    _had_receipt(db, tmp_path, cut - timedelta(minutes=5))
    matrix = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=cut)
    row = matrix["competitions"][0]
    assert row["cid177_quoted_n"] == 1
    assert row["cid47_pct"] == 100.0
    stats = bf.freeze_anchor_baselines(
        db, anchor_label="21:00", business_date="2026-11-20", cutoff_at=cut.isoformat()
    )
    assert stats.jc_frozen == stats.eu_frozen == 1
    assert row["jc_pct"] == 100.0
    assert (
        db.execute(
            "SELECT count(distinct cutoff_at) FROM market_baseline_snapshots"
        ).fetchone()[0]
        == 1
    )
    record = db.execute(
        "SELECT evidence FROM market_baseline_snapshots WHERE source='eu_consensus'"
    ).fetchone()
    evidence = json.loads(record[0])
    page = ds.latest(db, {fid: cut})[fid]["1x2"]
    assert evidence["intraday"]["digest"] == page.digest
    assert datetime.fromisoformat(evidence["intraday"]["published"]) == page.published
    assert evidence["silver_built_at"] is None
    later = cut + timedelta(minutes=16)
    expired = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=later)
    # Ticket 11 Fix C: evaluates against latest due cut / receipt and reports
    # staleness explicitly instead of dropping to 0% after a 30m wall-clock cliff.
    assert expired["competitions"][0]["cid177_pct"] == 100.0
    assert expired["status"] == "degraded"
    assert expired["degraded_reason"] is not None
    assert "cid177_quotes_stale" in expired["degraded_reason"]
    expired_detail = ops_sentinel.anchor_coverage_matrix_detailed(
        db, weekly_axes=[], now=later
    )
    assert expired_detail["cid177_stale_n"] == 1
    assert expired_detail["cid177_fresh_n"] == 0
    audit = bf.replay_eu_consensus(db, fid, later.isoformat())
    assert audit is not None
    assert audit["recorded_match"] is True


def test_withdrawal_supersedes_old_complete_quotes(db, tmp_path):
    from goalx_backend.data import ops_sentinel
    from goalx_backend.evaluation import baseline_freeze as bf

    fid = _board(db)
    at = BEAT + timedelta(hours=2)
    stamp = (at - timedelta(seconds=10)).isoformat()
    oid = db.execute(
        """INSERT INTO quote_observations
          (source,observed_at,parse_version,raw_sha256,created_at)
          VALUES('srct',?,'v1',?,?)""",
        (stamp, "1" * 64, stamp),
    ).lastrowid
    db.executemany(
        """INSERT INTO odds_snapshots
          (fixture_id,market_code,selection_code,source,odds,
           observed_at,captured_at,created_at,observation_id)
          VALUES (?,'had',?,'srct:1x2:177',?,?,?,?,?)""",
        [
            (fid, sel, odd, stamp, stamp, stamp, oid)
            for sel, odd in zip("hda", (2.1, 3.1, 4.1), strict=True)
        ],
    )
    db.commit()
    assert (
        ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=at)["competitions"][
            0
        ]["cid177_quoted_n"]
        == 1
    )
    store = CorpusStore(tmp_path)
    try:
        no_price = _one().replace(b"2.5|3.5|3", b"0|3.5|3")
        assert (
            _collect(db, store, at, body=no_price).run(ds.calendar(db, at))["withdrawn"]
            == 1
        )
    finally:
        store.close()
    cut = at + timedelta(minutes=15)
    matrix = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=cut)
    assert matrix["competitions"][0]["cid177_quoted_n"] == 0
    stats = bf.freeze_anchor_baselines(
        db, anchor_label="21:00", business_date="2026-11-20", cutoff_at=cut.isoformat()
    )
    assert stats.eu_absent == 1


def test_damaged_withdrawal_blocks_preceding_version_for_that_market(db, tmp_path):
    fid = _board(db)
    store = CorpusStore(tmp_path)
    try:
        assert _collect(db, store, BEAT).run(ds.calendar(db, BEAT))["published"] == 3
    finally:
        store.close()
    old = ds.latest(db, {fid: CUT})[fid]["1x2"]
    later = BEAT + timedelta(minutes=2)
    db.execute(
        """INSERT INTO quote_observations
      (source,observed_at,parse_version,raw_sha256,created_at,endpoint,summary)
      SELECT source,?,parse_version,raw_sha256,created_at,endpoint,NULL
      FROM quote_observations
      WHERE source='srct-decision' AND endpoint=?""",
        (later.isoformat(timespec="microseconds"), old.target.key("1x2")),
    )
    assert set(ds.latest(db, {fid: CUT})[fid]) == {"ah", "ou"}
    assert ds.latest(db, {fid: BEAT})[fid]["1x2"] == old


def test_anchor_retry_cannot_splice_a_different_cut(db, tmp_path):
    from goalx_backend.evaluation import baseline_freeze as bf

    fid = _board(db)
    at = BEAT + timedelta(hours=2, minutes=15)
    _had_receipt(db, tmp_path, at)

    def run(t):
        return bf.freeze_anchor_baselines(
            db,
            anchor_label="21:00",
            business_date="2026-11-20",
            cutoff_at=t.isoformat(),
        )

    assert run(at).jc_frozen == 1
    later = at + timedelta(minutes=1)
    plan = ds.calendar(db, at + timedelta(minutes=15))[0]
    page = ds.Page(
        target=plan,
        market="1x2",
        requested=later,
        received=later,
        published=later,
        digest="a" * 64,
        ref="t",
        prices=(ds.Price(bookmaker="srct:1x2:177", values=(2.1, 3.5, 4.0)),),
    )
    assert ds.publish(db, page, lambda: later)
    assert ds.latest(db, {fid: later})
    assert run(later).eu_frozen == 0
    assert bf.baseline_probs_asof(db, fid, "eu_consensus", later.isoformat()) is None
