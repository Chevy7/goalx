"""Separate age, availability, overlap and uncertainty, even in the fallback."""

from datetime import date, timedelta

import pytest

from goalx_backend.modelling.process_form import ProcessGame, prepare, week_bootstrap
from goalx_backend.modelling.xg_dc import XGRow

CUT = date(2026, 12, 26)


def _row(age: int, factor: float = 1.0) -> XGRow:
    return XGRow((CUT - timedelta(days=age)).isoformat(), "H", "A", factor, 2 * factor)


def test_switch_on_trailing_overlap_not_retrospective() -> None:
    refs = [_row(age) for age in range(56, 81)]
    local = [ProcessGame(_row(age, 2), 2, 4, "native") for age in [3, *range(56, 81)]]
    played = [(_row(age).match_date, "H", "A") for age in range(3, 52, 8)]
    source = prepare(refs, local, played, CUT)
    view = source.for_match("H", "A")
    assert view.reason == "understat_stale_56d_missing_7"
    assert view.cutoff == _row(3).match_date
    assert view.weight == 1
    assert source.rows[-1].xg_home == pytest.approx(1)
    assert view.teams["H"]["understat"].missing == 7
    assert view.teams["A"]["deep"].age == 3
    assert len(source.rows) == 26
    assert source.switched == 1
    assert source.with_xgot == 1
    stale = prepare(refs, local[:19], played, CUT).for_match("H", "A")
    assert stale.weight == 0
    assert stale.cutoff == _row(56).match_date
    early = prepare(
        refs,
        [ProcessGame(_row(82, 2), None, None, "estimated"), *local[1:]],
        played,
        CUT,
    )
    assert early.switched == 0


def test_decay_and_refit() -> None:
    rows = [_row(age, 1.0 + age / 100) for age in range(21, 96)]
    view = prepare(rows, [], [], CUT).for_match("H", "A")
    assert view.weight == pytest.approx(0.5)
    samples = week_bootstrap(rows, "E0", 5)
    assert len(samples) == 5
    assert len({round(m.lambdas("H", "A")[0], 6) for m in samples}) > 1


def test_current_published_process_vintage() -> None:
    from datetime import UTC, datetime

    import duckdb

    from goalx_backend.data.kernel_reads import read_deep_process

    with duckdb.connect() as con:
        at = datetime(2026, 11, 6, tzinfo=UTC)
        assert read_deep_process(con, "英超", at) == []
        con.execute("""
            CREATE TABLE fixture_universe AS SELECT 1 sid, '英超' league,
             timestamp '2026-11-03 01:00:00' kickoff,'H' as home,'A' as away;
            CREATE TABLE srct_half_stats AS SELECT 1 sid,'full' period,
              'raw_artifacts' timestamp_provenance,'2026-11-02T21:01:00Z' fetched_at,
              false half_sum_mismatch,false npxg_clamped,'native' home_npxg_source,
              'estimated' away_npxg_source,1.5 home_npxg,0 away_npxg,
              2 home_xgot,NULL away_xgot
        """)
        rows = read_deep_process(con, "英超", at)
        assert [r.day for r in rows] == ["2026-11-02"]
        assert rows[0].origin == "mixed"
        assert rows[0].away_npxg == 0
        con.execute("""INSERT INTO srct_half_stats
           SELECT * REPLACE ('2026-11-07T00:01:00Z' AS fetched_at,
                             true AS npxg_clamped) FROM srct_half_stats""")
        assert read_deep_process(con, "英超", at) == rows
        assert read_deep_process(con, "英超", at + timedelta(days=2)) == []
