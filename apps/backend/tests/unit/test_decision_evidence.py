"""Ex-Q1: the last *readable* state, independent of later events."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from goalx_backend.data import kernel_reads
from goalx_backend.data.pit import Evidence, EvidenceGrade, Version, visible_version

T = datetime(2026, 12, 25, 12, tzinfo=UTC)  # Beijing 20:00
MIN = timedelta(minutes=1)
PROOF = Evidence(
    received=T, published_read=T, identity_confirmed=T, source_published=T - 5 * MIN
)


def test_receipt_precision_and_independent_identity_watermark() -> None:
    assert PROOF.grade(T) == EvidenceGrade.STRICT
    assert (
        replace(PROOF, uncertainty=timedelta(seconds=1)).grade(T)
        == EvidenceGrade.SOURCE
    )
    assert (
        replace(PROOF, identity_confirmed=T + timedelta(days=1)).grade(T)
        == EvidenceGrade.SOURCE
    )
    assert replace(PROOF, published_read=T + MIN).grade(T) == EvidenceGrade.SOURCE
    assert replace(PROOF, source_published=T + MIN).grade(T) == EvidenceGrade.BENCHMARK
    for version in (
        replace(PROOF, published_read=T - MIN),
        replace(PROOF, received=None),
        replace(PROOF, revoked=T),
        replace(PROOF, identity_confirmed=None),
        replace(PROOF, received=T.replace(tzinfo=None)),
        replace(PROOF, quarantined=True),
    ):
        assert version.grade(T) == EvidenceGrade.QUARANTINED


def test_same_price_recheck_delayed_visibility_and_withdrawal() -> None:
    def state(minute: int, price: float | None) -> Version[float]:
        at = T + (minute - 60) * MIN
        return Version(
            str(minute),
            Evidence(received=at, published_read=at, identity_confirmed=T - 60 * MIN),
            price,
        )

    first = state(0, 1.9)
    second = state(25, 1.9)
    withdrawn = state(45, None)
    late = [state(i, 1.5) for i in range(61, 1061)]
    history = [*late, withdrawn, second, first]
    assert visible_version(history, T - 50 * MIN) == first
    assert visible_version(history, T - 30 * MIN) == second
    assert visible_version(history, T - 10 * MIN) == withdrawn
    delayed = replace(
        second, evidence=replace(second.evidence, published_read=T - 29 * MIN)
    )
    assert visible_version([delayed, first], T - 30 * MIN) == first
    assert visible_version([second, replace(second, value=2.0)], T) is None


def test_open_is_not_latest_and_as_of_is_per_game() -> None:
    with duckdb.connect() as con:
        con.execute("""
          CREATE TABLE market_quote(
          sid VARCHAR, market VARCHAR, bookmaker_id VARCHAR, observed_at TIMESTAMPTZ,
          open_at TIMESTAMPTZ, latest_phase VARCHAR, latest_line DOUBLE,
          latest_home_water DOUBLE, latest_away_water DOUBLE,
          open_line DOUBLE, open_home_water DOUBLE,open_away_water DOUBLE,
          published_read_at TIMESTAMPTZ,identity_confirmed_at TIMESTAMPTZ)""")

        def add(
            sid: str, received: datetime, published: datetime, identity: datetime
        ) -> None:
            con.execute(
                """INSERT INTO market_quote VALUES
              (?, 'ah','47',?,?,'pre',1.5,.92,.98,1,.95,.95,?,?)""",
                [sid, received, T - 5 * MIN, published, identity],
            )

        late = T + 210 * MIN
        add("received", late, late, T)
        add("read", T, T + MIN, T)
        add("linked", T, T, late)
        add("exact", T, T, T)
        all_sids = ["received", "read", "linked", "exact"]
        strict = kernel_reads.fetch_kernel_market_inputs_bulk(
            con, all_sids, as_of_utc=late, cutoff_by_sid=dict.fromkeys(all_sids, T)
        )
        assert list(strict) == ["exact"]
        assert strict["exact"].quotes_ah[0].line == -1.5
        research = kernel_reads.fetch_kernel_market_inputs_bulk(
            con, all_sids, as_of_utc=T, evidence_grade=EvidenceGrade.SOURCE
        )
        assert set(research) == set(all_sids)
        assert {q.quotes_ah[0].line for q in research.values()} == {-1.0}
        assert all(v.evidence_grade == EvidenceGrade.SOURCE for v in research.values())
        con.execute("ALTER TABLE market_quote DROP COLUMN identity_confirmed_at")
        assert not kernel_reads.fetch_kernel_market_inputs_bulk(
            con, all_sids, as_of_utc=late
        )
        with pytest.raises(ValueError, match="decision inputs"):
            kernel_reads.fetch_kernel_market_inputs_bulk(
                con, all_sids, as_of_utc=T, evidence_grade=EvidenceGrade.BENCHMARK
            )


def test_pin_cannot_strip_upper_bound_even_with_subsecond_lag():
    from goalx_backend.data import pit, quote_evidence

    with duckdb.connect() as con:
        con.execute("""
            create table odds_change_event(sid varchar, published_at timestamptz,
            observed_at timestamptz,published_read_at timestamptz,
            identity_confirmed_at timestamptz,available_upper_at timestamptz)""")
        con.execute(
            "insert into odds_change_event values ('a',?,?,?,?,?)",
            [T, T, T, T, T + timedelta(milliseconds=500)],
        )

        def visible(t):
            where = pit.cutoff_sql(con, "odds_change_event", EvidenceGrade.STRICT)
            return con.execute(
                "select count(*) from odds_change_event p, "
                f"(select ?::timestamptz t) cut where {where}",
                [t],
            ).fetchone()

        assert visible(T) == (0,)
        with quote_evidence.pinned_odds_change_events(con, ["a"]):
            assert visible(T) == (0,)
            assert visible(T + MIN) == (1,)
