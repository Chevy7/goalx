"""The full official XI must exist in a single readable version, before the cut."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from goalx_backend.data import kernel_reads, news
from goalx_backend.data.corpus_store import CorpusStore

CUT = datetime(2026, 11, 7, 7, tzinfo=UTC)


def _people(value: float = 1.0) -> tuple[news.Player, ...]:
    return tuple(
        news.Player(
            team=t,
            name=f"n{k}",
            side=t,
            role="GK" if i == 0 else "DF",
            raw_id=str(k),
            stable_id=f"tm:{k}",
            value=value,
        )
        for t in ("home", "away")
        for i in range(11)
        for k in [i + 1 + (0 if t == "home" else 11)]
    )


def _version(tag: int, *, people=None, predicted=False, day=0, minutes=0):
    at = CUT + timedelta(minutes=minutes, days=day)
    return news.Sheet(
        sid=f"sid{day}",
        source="srct",
        digest=f"{tag:064x}",
        received=at,
        readable_at=at,
        players=_people() if people is None else people,
        official=not predicted,
        kickoff=CUT + timedelta(hours=1, days=day),
    )


def test_latest_complete_revisions_and_one_reader(tmp_path):
    store = CorpusStore(tmp_path)
    try:
        for sheet, lag in [
            (_version(1, predicted=True, minutes=-18 * 60), 1),
            (_version(2, people=_people()[:-1], minutes=-5), 1),
            (_version(3, minutes=-2), 3),
        ]:
            news.publish(
                store,
                sheet,
                clock=lambda s=sheet, delay=lag: s.received + timedelta(minutes=delay),
            )
        with duckdb.connect() as con:
            root = store.silver_path(news.PROVIDER, news.DATASET)
            con.execute(
                f"create view prematch_news as select * from '{root}/**/*.parquet'"
            )
            assert con.execute("select count(*) from prematch_news").fetchone() == (3,)
            filled = news.current(con, ["sid0"], CUT + timedelta(minutes=2))["sid0"]
            prior = [_version(i, day=-i) for i in (10, 20, 30)]
            assert news.shock(filled, prior, CUT) is None
            assert news.shock(filled, prior, CUT + timedelta(minutes=1)) is not None
            for delta, expected in [(-120, False), (-4, False), (0, False), (1, True)]:
                time = CUT + timedelta(minutes=delta)
                actual = kernel_reads.fetch_lineup_confirmed_sids_bulk(
                    con, ["sid0"], as_of_utc=time
                )
                assert actual == ({"sid0"} if expected else set())
                view = kernel_reads.fetch_deep_match_context(
                    con,
                    sid="sid0",
                    fixture_key="15",
                    home_names=[],
                    away_names=[],
                    kickoff_utc=CUT + timedelta(hours=1),
                    as_of_utc=time,
                )
                assert (view.lineup_status == "confirmed") == expected
                assert view.lineup_value_drop_pct is None
    finally:
        store.close()


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("stable_id", None),
        ("raw_id", "2"),
        ("role", "unknown"),
        ("role", "DF"),
        ("stable_id", "tm:2"),
    ],
)
def test_duplicate_or_unresolved_is_not_official(key, bad):
    p = _people()
    sheet = _version(1, people=(p[0].model_copy(update={key: bad}), *p[1:]))
    assert not sheet.confirmed


def test_preceding_first_team_baseline_excludes_stale_or_current():
    earlier = [_version(i, day=-i, people=_people(2.0)) for i in (10, 20, 30)]
    match = _version(1)
    assert news.drop(
        match, [*earlier, _version(6, day=-91, people=_people(10.0)), match], CUT
    ) == pytest.approx(50)
    assert news.drop(match, [earlier[0]] * 4, CUT) is None
    assert news.drop(_version(1, predicted=True), earlier, CUT) is None


def test_forecast_batch_clocks_no_request_time_substitution(tmp_path):
    import httpx
    import pyarrow.parquet as pq

    from goalx_backend.config import Settings
    from goalx_backend.data.ingest import weather

    store = CorpusStore(tmp_path)
    ko = CUT + timedelta(hours=4)
    body = {"hourly": {"time": [ko.isoformat()], "wind_gusts_10m": [41]}}
    opts = Settings(_env_file=None, corpus_root=tmp_path)
    at = CUT
    try:
        with httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
        ) as client:
            for i in range(2):
                if i:
                    body.update(
                        {
                            "model_run_at": CUT.isoformat(),
                            "forecast_issued_at": (
                                CUT + timedelta(minutes=15)
                            ).isoformat(),
                        }
                    )
                times = iter([at, at, at + timedelta(minutes=2)])
                weather.collect_prematch_weather(
                    store,
                    opts,
                    client,
                    [("fx", "Anfield", ko.isoformat())],
                    now_fn=lambda timeline=times: next(timeline),
                )
                at += timedelta(minutes=18)
        path = (
            store.silver_path(weather.WEATHER_PROVIDER, weather.FORECAST_DATASET)
            / "data.parquet"
        )
        rows = pq.read_table(path).to_pylist()
        assert len(rows) == 2
        unknown = next(r for r in rows if not r["is_prematch_safe"])
        assert unknown["forecast_issued_at"] is None
        proved = next(r for r in rows if r["is_prematch_safe"])
        assert datetime.fromisoformat(proved["local_received_at"]) == CUT + timedelta(
            minutes=18
        )
        assert datetime.fromisoformat(proved["valid_at"]) == ko
        with duckdb.connect() as con:
            con.execute(
                f"create view prematch_weather_forecast as select * from '{path}'"
            )
            for minute, valid in [(19, None), (20, 41)]:
                ctx = kernel_reads.fetch_deep_match_context(
                    con,
                    sid=None,
                    fixture_key="fx",
                    home_names=[],
                    away_names=[],
                    kickoff_utc=ko,
                    as_of_utc=CUT + timedelta(minutes=minute),
                )
                assert ctx.effective_wind_gusts_kmh == valid
    finally:
        store.close()


def test_fotmob_raw_replay_and_interleaved_single_match_limits(tmp_path):
    import httpx

    from goalx_backend.config import Settings
    from goalx_backend.data.ingest import fotmob

    store = CorpusStore(tmp_path)
    cfg = Settings(_env_file=None, corpus_root=tmp_path, fotmob_enabled=True)

    def roster(t, predicted):
        return {
            "id": t,
            "isPredicted": predicted,
            "starters": [
                {
                    "id": t * 100 + i,
                    "position": "GK" if not i else "MF",
                    "name": f"P{i}",
                }
                for i in range(11)
            ],
            "unavailable": [
                {
                    "id": t * 100 + 12,
                    "name": "Player",
                    "status": "reported" if predicted else "recovered",
                }
            ],
        }

    def handler(_):
        return httpx.Response(
            200, json={"lineup": {"home": roster(1, pred), "away": roster(2, pred)}}
        )

    ko = CUT + timedelta(hours=1)
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            for minute in (-61, 1):
                pred = minute < 0
                report = fotmob.collect_match_details(
                    store,
                    cfg,
                    client,
                    ["1"],
                    sid_map={"1": "sid0"},
                    kickoff=ko,
                    resolve=lambda ids, _: {p: "p:" + p for p in ids},
                    clock=lambda n=minute: CUT + timedelta(minutes=n),
                )
                assert report.fetched == 1
        assert fotmob.build_fotmob_silver(store).lineup_rows == 44
        with duckdb.connect() as con:
            root = store.silver_path(news.PROVIDER, news.DATASET)
            con.execute(
                f"create view prematch_news as select * from '{root}/**/*.parquet'"
            )
            late = CUT + timedelta(minutes=5)
            assert (
                kernel_reads.fetch_lineup_confirmed_sids_bulk(
                    con, ["sid0"], as_of_utc=late, cutoff_by_sid={"sid0": CUT}
                )
                == set()
            )
            assert kernel_reads.fetch_lineup_confirmed_sids_bulk(
                con, ["sid0"], as_of_utc=late, kickoff_by_sid={"sid0": ko}
            ) == {"sid0"}
            assert (
                news.current(con, ["sid0"], CUT)["sid0"].absences[0].state == "reported"
            )
            assert (
                news.current(con, ["sid0"], late)["sid0"].absences[0].state
                == "recovered"
            )
    finally:
        store.close()


def test_shock_requires_the_same_confirmed_sheet_and_earlier_frequent_starters():
    history = [_version(i, day=-i, people=_people(2.0)) for i in (10, 20, 30)]
    match = _version(55)
    keeper = match.players[0].model_copy(update={"stable_id": "tm:25"})
    lost = match.model_copy(update={"players": (keeper, *match.players[1:])})
    assert news.shock(lost, history, CUT) == pytest.approx((0.5, 1, 0, 0.5, 0, 0))
    assert news.shock(lost, history, CUT - timedelta(seconds=1)) is None
    assert news.shock(_version(21, predicted=True), history, CUT) is None
    assert news.shock(match, history[:1], CUT) is None


@pytest.mark.parametrize(
    "flags",
    [b'"confirmed":true,"isPredicted":true', b'"confirmed":false,"isPredicted":false'],
)
def test_conflicting_prediction_flags_cannot_qualify(flags):
    from goalx_backend.data.ingest import srct_deep

    result = srct_deep.parse_stats_deep(
        b'var jsonData = {"lineup":{' + flags + b"}}", sid="4"
    )
    assert not result["official"]
