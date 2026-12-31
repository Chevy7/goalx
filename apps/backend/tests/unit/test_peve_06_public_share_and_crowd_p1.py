"""Ticket 06 (Ex-E6): Pre-sale measured public shares & P1 crowd-bias model."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.data.ingest import zucai_official
from goalx_backend.modelling.pool_crowd_p1 import (
    DEFAULT_GIANT_CLUB_NAMES,
    E47_MIN_CRPS_IMPROVEMENT_RATIO,
    P1Params,
    P1SurfaceCrpsObservation,
    PoolMatchFeature,
    SettledPoolPeriod,
    evaluate_p1_e47_gate,
    evaluate_p1_walk_forward_e47,
    expected_winning_unit_counts,
    filter_training_periods_asof,
    fit_crowd_p1_asof,
    giant_club_tier,
    normal_crps,
    predict_match_shares,
    predict_pick9_selection_weights,
    walk_forward_predict_shares,
)
from goalx_backend.models import MatchCodeInput

_DEADLINE = "2026-12-31T13:30:00Z"


def _seed_ex_e6_period(
    db: sqlite3.Connection,
    *,
    period_no: str = "26190",
    sales_deadline: str | None = _DEADLINE,
    with_jc_odds: bool = True,
) -> int:
    comp = fx_store.upsert_competition(db, "英超")
    home = fx_store.upsert_team(db, f"利物浦_{period_no}")
    away = fx_store.upsert_team(db, f"阿森纳_{period_no}")
    fid = fx_store.upsert_fixture(db, comp, "2026-12-31T15:00:00+00:00", home, away)
    sid = f"209{period_no}"
    code_seq = int(period_no) % 900 + 1
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date="2026-12-31",
            code=f"周四{code_seq:03d}",
            source_match_id=sid,
        ),
    )
    if with_jc_odds:
        for sel, odds in zip(("h", "d", "a"), (2.05, 3.30, 3.60), strict=True):
            db.execute(
                "INSERT INTO odds_snapshots (fixture_id, market_code,"
                " selection_code, source, odds, captured_at, observed_at, created_at)"
                " VALUES (?, 'had', ?, 'sporttery', ?, '2026-12-31T08:00:00+00:00',"
                " '2026-12-31T08:00:00+00:00', 'x')",
                (fid, sel, odds),
            )
    pid = pool_store.upsert_pool_period(db, "ttt14", period_no, sales_deadline)
    pool_store.replace_pool_matches(
        db,
        pid,
        [
            pool_store.PoolMatchInput(
                match_seq=1,
                source_match_id=sid,
                league="英超",
                kickoff_utc="2026-12-31T16:00:00+00:00",
                home_team=f"利物浦_{period_no}",
                away_team=f"阿森纳_{period_no}",
                euro_odds=(2.05, 3.35, 3.65),
            )
        ],
    )
    return pid


def test_beat_schedule_constant_matches_t24h_t6h_t2h_t30m() -> None:
    assert pool_store.PUBLIC_SHARE_BEAT_LEADS_MINUTES == (1440, 360, 120, 30)
    beats = zucai_official.planned_public_share_beats(_DEADLINE)
    assert beats == [
        "2026-12-30T13:30:00+00:00",
        "2026-12-31T07:30:00+00:00",
        "2026-12-31T11:30:00+00:00",
        "2026-12-31T13:00:00+00:00",
    ]


def test_ingest_measured_public_shares_accepts_presale_and_rejects_violations(
    db: sqlite3.Connection,
) -> None:
    pid = _seed_ex_e6_period(db)

    inserted = pool_store.ingest_measured_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1,
                shares={"3": 0.45, "1": 0.30, "0": 0.25},
                votes={"3": 450, "1": 300, "0": 250},
            )
        ],
        source="public_feed_v1",
        captured_at="2026-12-31T11:30:00Z",
        raw_payload_sha256="abc123def456",
        sales_progress_yuan=1_250_000.0,
    )
    assert inserted == 3

    rows = db.execute(
        "SELECT origin, source, captured_at, meta FROM public_shares"
        " WHERE pool_period_id = ? ORDER BY selection_code",
        (pid,),
    ).fetchall()
    assert len(rows) == 3
    for row in rows:
        assert row["origin"] == "measured"
        assert row["source"] == "public_feed_v1"
        meta = json.loads(str(row["meta"]))
        assert meta["raw_sha256"] == "abc123def456"
        assert meta["votes"] == {"3": 450, "1": 300, "0": 250}
        assert meta["sales_progress_yuan"] == 1_250_000.0

    # Post-deadline (13:31Z > 13:30Z) MUST be rejected and never stored.
    with pytest.raises(ValueError, match="sales_deadline"):
        pool_store.ingest_measured_public_shares(
            db,
            pid,
            [
                pool_store.PoolShareInput(
                    match_seq=1, shares={"3": 0.50, "1": 0.25, "0": 0.25}
                )
            ],
            source="public_feed_v1",
            captured_at="2026-12-31T13:31:00Z",
            raw_payload_sha256="late999",
        )

    # Naive / missing timestamp MUST be rejected.
    for bad_ts in ("", "2026-12-31T11:30:00"):
        with pytest.raises(ValueError, match="captured_at"):
            pool_store.ingest_measured_public_shares(
                db,
                pid,
                [
                    pool_store.PoolShareInput(
                        match_seq=1, shares={"3": 0.50, "1": 0.25, "0": 0.25}
                    )
                ],
                source="public_feed_v1",
                captured_at=bad_ts,
                raw_payload_sha256="sha1",
            )

    # Empty raw_payload_sha256 MUST be rejected.
    with pytest.raises(ValueError, match="raw_payload_sha256"):
        pool_store.ingest_measured_public_shares(
            db,
            pid,
            [
                pool_store.PoolShareInput(
                    match_seq=1, shares={"3": 0.50, "1": 0.25, "0": 0.25}
                )
            ],
            source="public_feed_v1",
            captured_at="2026-12-31T12:00:00Z",
            raw_payload_sha256="   ",
        )

    # Period without sales_deadline MUST be rejected.
    pid_no_dl = _seed_ex_e6_period(db, period_no="26191", sales_deadline=None)
    with pytest.raises(ValueError, match="sales_deadline"):
        pool_store.ingest_measured_public_shares(
            db,
            pid_no_dl,
            [
                pool_store.PoolShareInput(
                    match_seq=1, shares={"3": 0.50, "1": 0.25, "0": 0.25}
                )
            ],
            source="public_feed_v1",
            captured_at="2026-12-31T11:30:00Z",
            raw_payload_sha256="sha_nodl",
        )

    # Total rows for period 26190 remain strictly the 3 pre-sale rows.
    count = db.execute(
        "SELECT COUNT(*) FROM public_shares WHERE pool_period_id = ?", (pid,)
    ).fetchone()[0]
    assert count == 3


def test_ingest_public_share_snapshot_hashes_raw_payload(
    db: sqlite3.Connection,
) -> None:
    pid = _seed_ex_e6_period(db, period_no="26195")
    raw = b'{"period":"26195","match":1,"shares":{"3":0.44,"1":0.33,"0":0.23}}'
    inserted = zucai_official.ingest_public_share_snapshot(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.44, "1": 0.33, "0": 0.23}
            )
        ],
        raw_payload=raw,
        source="public_feed_v1",
        captured_at="2026-12-31T11:30:00Z",
        sales_progress_yuan=2_000_000.0,
    )
    assert inserted == 3
    meta_raw = db.execute(
        "SELECT meta FROM public_shares WHERE pool_period_id = ? LIMIT 1", (pid,)
    ).fetchone()[0]
    meta = json.loads(str(meta_raw))
    assert meta["raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert meta["sales_progress_yuan"] == 2_000_000.0

    with pytest.raises(ValueError, match="raw_payload"):
        zucai_official.ingest_public_share_snapshot(
            db,
            pid,
            [
                pool_store.PoolShareInput(
                    match_seq=1, shares={"3": 0.44, "1": 0.33, "0": 0.23}
                )
            ],
            raw_payload=b"",
            source="public_feed_v1",
            captured_at="2026-12-31T11:30:00Z",
        )


def test_ex_e6_pit_playback_and_measured_priority(db: sqlite3.Connection) -> None:
    pid = _seed_ex_e6_period(db)
    # Legacy estimated snapshot at 11:45Z (later than 11:30Z measured!)
    pool_store.insert_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.80, "1": 0.10, "0": 0.10}
            )
        ],
        origin="estimated",
        source="legacy_srcb",
        captured_at="2026-12-31T11:45:00Z",
    )
    # Measured snapshot at 11:30Z
    pool_store.ingest_measured_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.42, "1": 0.34, "0": 0.24}
            )
        ],
        source="public_feed_v1",
        captured_at="2026-12-31T11:30:00Z",
        raw_payload_sha256="hash_1130",
    )
    # Later measured snapshot at 13:15Z
    pool_store.ingest_measured_public_shares(
        db,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.48, "1": 0.31, "0": 0.21}
            )
        ],
        source="public_feed_v1",
        captured_at="2026-12-31T13:15:00Z",
        raw_payload_sha256="hash_1315",
    )
    # Post-draw pool_state (must be invisible at 12:00Z)
    pool_store.upsert_pool_state(
        db,
        pid,
        sales_amount=50_000_000.0,
        rollover_in=5_000_000.0,
        prize_tiers={"sfc": {"tiers": [{"level": "1", "stake_count": 12.0}]}},
        published_at="2026-12-31T22:00:00Z",
        source="sporttery-official",
    )

    # At 12:00Z: strictly returns 11:30Z measured (NOT 11:45Z estimated, NOT 13:15Z)
    at_1200 = pool_store.latest_shares_for_period(
        db, pid, cutoff_utc="2026-12-31T12:00:00Z"
    )
    assert at_1200 == {1: {"3": 0.42, "1": 0.34, "0": 0.24}}

    views_1200 = pool_store.match_views(db, pid, "2026-12-31T12:00:00Z")
    by_code = {s.code: s for s in views_1200[0].selections}
    assert by_code["h"].share == 0.42
    assert by_code["d"].share == 0.34
    assert by_code["a"].share == 0.24
    assert all(s.share_source == "measured" for s in by_code.values())

    # Post-draw state invisible at 12:00Z
    assert (
        pool_store.pool_state_for_period(db, pid, cutoff_utc="2026-12-31T12:00:00Z")
        is None
    )

    # At 14:00Z (past 13:30Z deadline): clamped to 13:30Z -> gets 13:15Z measured
    at_1400 = pool_store.latest_shares_for_period(
        db, pid, cutoff_utc="2026-12-31T14:00:00Z"
    )
    assert at_1400 == {1: {"3": 0.48, "1": 0.31, "0": 0.21}}

    # Fallback: period with neither measured nor estimated uses diagnostic_proxy_share
    pid_proxy = _seed_ex_e6_period(db, period_no="26192")
    views_proxy = pool_store.match_views(db, pid_proxy, "2026-12-31T12:00:00Z")
    assert all(
        s.share_source == "diagnostic_proxy_share" for s in views_proxy[0].selections
    )


def test_public_shares_upgrade_migrates_legacy_check_constraint(tmp_path) -> None:
    from goalx_backend.storage_schemas import (
        _ensure_catalog_v1_additive_columns,
        connect_domain,
    )

    db_path = tmp_path / "legacy_catalog.sqlite"
    conn = connect_domain("catalog", db_path)
    try:
        conn.execute(
            "CREATE TABLE pool_periods ("
            " id INTEGER PRIMARY KEY, market_code TEXT NOT NULL,"
            " period_no TEXT NOT NULL, sales_deadline TEXT,"
            " UNIQUE (market_code, period_no)) STRICT"
        )
        conn.execute(
            "CREATE TABLE public_shares ("
            " id INTEGER PRIMARY KEY,"
            " pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),"
            " match_seq INTEGER NOT NULL,"
            " selection_code TEXT NOT NULL,"
            " share REAL NOT NULL,"
            " origin TEXT NOT NULL CHECK (origin IN ('estimated', 'published')),"
            " source TEXT NOT NULL,"
            " captured_at TEXT NOT NULL, meta TEXT,"
            " UNIQUE (pool_period_id, match_seq, selection_code,"
            "  origin, source, captured_at)"
            ") STRICT"
        )
        conn.execute(
            "INSERT INTO pool_periods (id, market_code, period_no, sales_deadline)"
            " VALUES (1, 'ttt14', '26190', '2026-12-31T13:30:00Z')"
        )
        conn.execute(
            "INSERT INTO public_shares"
            " (id, pool_period_id, match_seq, selection_code, share,"
            "  origin, source, captured_at)"
            " VALUES (7, 1, 1, '3', 0.5, 'estimated', 'legacy',"
            "  '2026-12-31T10:00:00Z')"
        )
        conn.commit()

        _ensure_catalog_v1_additive_columns(conn)
        conn.commit()

        old = conn.execute("SELECT id, origin, share FROM public_shares").fetchall()
        assert [(r[0], r[1], r[2]) for r in old] == [(7, "estimated", 0.5)]

        conn.execute(
            "INSERT INTO public_shares"
            " (pool_period_id, match_seq, selection_code, share,"
            "  origin, source, captured_at)"
            " VALUES (1, 1, '3', 0.45, 'measured', 'feed', '2026-12-31T11:30:00Z')"
        )
        strict_flag = conn.execute(
            "SELECT strict FROM pragma_table_list WHERE name = 'public_shares'"
        ).fetchone()[0]
        assert strict_flag == 1
    finally:
        conn.close()


def test_public_shares_upgrade_recovers_from_interrupted_migration(tmp_path) -> None:
    """Leftover public_shares__new from an interrupted upgrade must be dropped."""
    from goalx_backend.migrations import ensure_v80_post_iteration_schema
    from goalx_backend.storage_schemas import (
        _ensure_catalog_v1_additive_columns,
        connect_domain,
    )

    for use_strict in (True, False):
        db_path = tmp_path / (
            "interrupted_strict.sqlite" if use_strict else "interrupted_legacy.sqlite"
        )
        conn = (
            connect_domain("catalog", db_path)
            if use_strict
            else sqlite3.connect(str(db_path))
        )
        try:
            suffix = " STRICT" if use_strict else ""
            conn.execute(
                "CREATE TABLE pool_periods ("
                " id INTEGER PRIMARY KEY, market_code TEXT NOT NULL,"
                " period_no TEXT NOT NULL, sales_deadline TEXT,"
                f" UNIQUE (market_code, period_no)){suffix}"
            )
            conn.execute(
                "CREATE TABLE public_shares ("
                " id INTEGER PRIMARY KEY,"
                " pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),"
                " match_seq INTEGER NOT NULL,"
                " selection_code TEXT NOT NULL,"
                " share REAL NOT NULL,"
                " origin TEXT NOT NULL CHECK (origin IN ('estimated', 'published')),"
                " source TEXT NOT NULL,"
                " captured_at TEXT NOT NULL, meta TEXT,"
                " UNIQUE (pool_period_id, match_seq, selection_code,"
                "  origin, source, captured_at)"
                f"){suffix}"
            )
            # Simulate leftover staging table from a crashed earlier migration.
            conn.execute("CREATE TABLE public_shares__new (junk INTEGER)")
            conn.execute(
                "INSERT INTO pool_periods (id, market_code, period_no, sales_deadline)"
                " VALUES (1, 'ttt14', '26190', '2026-12-31T13:30:00Z')"
            )
            conn.execute(
                "INSERT INTO public_shares"
                " (id, pool_period_id, match_seq, selection_code, share,"
                "  origin, source, captured_at)"
                " VALUES (11, 1, 2, '1', 0.31, 'estimated', 'legacy',"
                "  '2026-12-31T10:00:00Z')"
            )
            conn.commit()

            if use_strict:
                _ensure_catalog_v1_additive_columns(conn)
            else:
                # Minimal tables referenced by ensure_v80_post_iteration_schema
                for tbl, cols in (
                    ("source_match_links", "id INTEGER PRIMARY KEY"),
                    (
                        "sale_statuses",
                        "id INTEGER PRIMARY KEY, sale_state TEXT, observed_at TEXT",
                    ),
                    ("pool_matches", "id INTEGER PRIMARY KEY, source_match_id TEXT"),
                    ("bet_slips", "id INTEGER PRIMARY KEY"),
                    ("pool_picks", "id INTEGER PRIMARY KEY"),
                    ("bets", "id INTEGER PRIMARY KEY"),
                ):
                    conn.execute(f"CREATE TABLE {tbl} ({cols})")
                ensure_v80_post_iteration_schema(conn)
            conn.commit()

            rows = conn.execute(
                "SELECT id, origin, share FROM public_shares ORDER BY id"
            ).fetchall()
            assert [(r[0], r[1], r[2]) for r in rows] == [(11, "estimated", 0.31)]
            strict_flag = conn.execute(
                "SELECT strict FROM pragma_table_list WHERE name = 'public_shares'"
            ).fetchone()[0]
            assert strict_flag == (1 if use_strict else 0)
            leftover = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'public_shares__new'"
            ).fetchone()
            assert leftover is None
        finally:
            conn.close()


# ---- P1 structural crowd-bias model (Seam 1 pure functions) ----


def _make_slate(period_idx: int) -> tuple[PoolMatchFeature, ...]:
    matches: list[PoolMatchFeature] = []
    for seq in range(1, 15):
        if seq % 3 == 1:
            # Close competitive fixture (strong E-24 draw-hedge effect)
            probs = (0.36, 0.28, 0.36)
            home, away, ah = f"中游甲_{seq}", f"中游乙_{seq}", 0.0
        elif seq % 3 == 2:
            # Home Chinese giant club (E-23 crowding) with integer -1 anchor
            probs = (0.62, 0.22, 0.16)
            home, away, ah = "皇马", f"普通客_{seq}", -1.0
        else:
            # Away giant club
            probs = (0.24, 0.24, 0.52)
            home, away, ah = f"普通主_{seq}", "利物浦", 0.5
        if (period_idx + seq) % 5 == 0:
            probs = (0.40, 0.27, 0.33)
        matches.append(
            PoolMatchFeature(
                match_seq=seq,
                sharp_probs=probs,
                home_team=home,
                away_team=away,
                handicap_line=ah,
            )
        )
    return tuple(matches)


def _make_synthetic_periods(
    count: int, true_params: P1Params
) -> list[SettledPoolPeriod]:
    base_dt = datetime(2026, 1, 1, 13, 30, tzinfo=UTC)
    periods: list[SettledPoolPeriod] = []
    for idx in range(count):
        dl = base_dt + timedelta(days=idx * 3)
        pub = dl + timedelta(hours=8)
        slate = _make_slate(idx)
        outcomes = tuple(
            ("3", "1", "0")[(idx + m.match_seq) % 3]
            if m.match_seq % 4 == 0
            else ("3" if m.sharp_probs[0] >= m.sharp_probs[2] else "0")
            for m in slate
        )
        shares = tuple(
            predict_match_shares(m, true_params, slate_size=len(slate)) for m in slate
        )
        total_tickets = 12_000_000.0 + idx * 500_000.0
        stub = SettledPoolPeriod(
            period_no=f"26{idx + 1:03d}",
            sales_deadline_utc=dl.isoformat(timespec="seconds"),
            published_at_utc=pub.isoformat(timespec="seconds"),
            total_tickets=total_tickets,
            matches=slate,
            winning_outcomes=outcomes,
            tier1_winning_units=0.0,
        )
        mu1, mu2 = expected_winning_unit_counts(stub, shares)
        periods.append(
            SettledPoolPeriod(
                period_no=stub.period_no,
                sales_deadline_utc=stub.sales_deadline_utc,
                published_at_utc=stub.published_at_utc,
                total_tickets=total_tickets,
                matches=slate,
                winning_outcomes=outcomes,
                tier1_winning_units=max(1.0, round(mu1, 2)),
                tier2_winning_units=max(1.0, round(mu2, 2)),
            )
        )
    return periods


def test_p1_draw_hedge_giant_crowding_handicap_slot_and_pick9_sum_to_9() -> None:
    assert "皇马" in DEFAULT_GIANT_CLUB_NAMES
    assert giant_club_tier("皇马", "普通队") == 1.0
    assert giant_club_tier("普通队", "利物浦") == -1.0
    assert giant_club_tier("皇马", "巴萨") == 0.0

    p0 = P1Params()
    p_draw = P1Params(beta_draw_hedge=0.35)
    close_m = PoolMatchFeature(match_seq=1, sharp_probs=(0.36, 0.28, 0.36))
    lopsided_m = PoolMatchFeature(match_seq=1, sharp_probs=(0.75, 0.15, 0.10))

    s0_close = predict_match_shares(close_m, p0)
    sd_close = predict_match_shares(close_m, p_draw)
    assert math.isclose(sum(sd_close), 1.0, abs_tol=1e-12)
    # Close match gets ~+6.7pp draw overbuying bump
    draw_bump = sd_close[1] - s0_close[1]
    assert 0.05 <= draw_bump <= 0.10
    # Lopsided match has closeness=0 -> unchanged by draw hedge
    assert predict_match_shares(lopsided_m, p_draw) == pytest.approx(
        predict_match_shares(lopsided_m, p0), abs=1e-12
    )

    # Giant club brand crowding lifts backed giant side
    p_giant = P1Params(beta_giant=0.30)
    giant_m = PoolMatchFeature(
        match_seq=2, sharp_probs=(0.50, 0.26, 0.24), home_team="皇马", away_team="弱旅"
    )
    assert (
        predict_match_shares(giant_m, p_giant)[0] > predict_match_shares(giant_m, p0)[0]
    )

    # Integer handicap anchor shifts draw share; non-integer does not
    p_ah = P1Params(beta_int_handicap=0.20)
    int_ah_m = PoolMatchFeature(
        match_seq=3, sharp_probs=(0.55, 0.25, 0.20), handicap_line=-1.0
    )
    half_ah_m = PoolMatchFeature(
        match_seq=3, sharp_probs=(0.55, 0.25, 0.20), handicap_line=-0.5
    )
    assert (
        predict_match_shares(int_ah_m, p_ah)[1] > predict_match_shares(int_ah_m, p0)[1]
    )
    assert predict_match_shares(half_ah_m, p_ah) == pytest.approx(
        predict_match_shares(half_ah_m, p0), abs=1e-12
    )

    # Slot 1..14 framing effect
    p_slot = P1Params(beta_slot=0.15)
    m_first = PoolMatchFeature(match_seq=1, sharp_probs=(0.40, 0.30, 0.30))
    m_last = PoolMatchFeature(match_seq=14, sharp_probs=(0.40, 0.30, 0.30))
    assert (
        predict_match_shares(m_last, p_slot, slate_size=14)[0]
        > predict_match_shares(m_first, p_slot, slate_size=14)[0]
    )

    # pick9 match-selection concentration weights strictly in (0, 1) summing to 9.0
    slate = _make_slate(0)
    sel_w = predict_pick9_selection_weights(slate, p_giant)
    assert len(sel_w) == 14
    assert all(0.0 < w < 1.0 for w in sel_w)
    assert sum(sel_w) == pytest.approx(9.0, abs=1e-9)
    # Favorite giant club (seq=2) selected more often than toss-up non-giant (seq=7)
    assert sel_w[1] > sel_w[6]


def test_p1_future_sentinel_leaves_past_fold_bit_identical() -> None:
    true_params = P1Params(
        beta_p=1.0,
        beta_draw_hedge=0.35,
        beta_giant=0.28,
        beta_int_handicap=0.10,
        beta_slot=0.04,
    )
    periods = _make_synthetic_periods(12, true_params)
    cutoff = periods[8].sales_deadline_utc

    eligible = filter_training_periods_asof(periods, cutoff)
    assert all(p.sales_deadline_utc < cutoff for p in eligible)
    assert all(p.published_at_utc < cutoff for p in eligible)

    params_base = fit_crowd_p1_asof(periods, cutoff)
    shares_base = tuple(
        predict_match_shares(m, params_base, slate_size=14) for m in periods[8].matches
    )

    # Inject two massive future/late-published sentinel periods
    sentinel_future = SettledPoolPeriod(
        period_no="26999",
        sales_deadline_utc="2026-12-31T13:30:00+00:00",
        published_at_utc="2026-12-31T22:00:00+00:00",
        total_tickets=1_000_000_000.0,
        matches=periods[8].matches,
        winning_outcomes=("0",) * 14,
        tier1_winning_units=999_999.0,
        tier2_winning_units=9_999_999.0,
    )
    # Deadline before cutoff, but published_at AFTER cutoff (late publication trap!)
    sentinel_late_pub = SettledPoolPeriod(
        period_no="26998",
        sales_deadline_utc="2026-01-02T13:30:00+00:00",
        published_at_utc=cutoff,
        total_tickets=1_000_000_000.0,
        matches=periods[8].matches,
        winning_outcomes=("1",) * 14,
        tier1_winning_units=888_888.0,
        tier2_winning_units=8_888_888.0,
    )

    params_with_sentinel = fit_crowd_p1_asof(
        [*periods, sentinel_future, sentinel_late_pub], cutoff
    )
    shares_with_sentinel = tuple(
        predict_match_shares(m, params_with_sentinel, slate_size=14)
        for m in periods[8].matches
    )

    assert params_with_sentinel == params_base
    assert shares_with_sentinel == shares_base
    # Verify planted biases were meaningfully recovered from past folds
    assert params_base.beta_draw_hedge > 0.10
    assert params_base.beta_giant > 0.05

    wf = walk_forward_predict_shares(periods, min_train_periods=5)
    assert len(wf) == 7
    assert all(sum(f.pick9_select_weights) == pytest.approx(9.0, abs=1e-9) for f in wf)


def test_e47_gate_rejects_ex_e6_6_5_pct_and_certifies_strong_ci() -> None:
    assert E47_MIN_CRPS_IMPROVEMENT_RATIO == 0.10
    assert normal_crps(10.0, 10.0, 2.0) < normal_crps(16.0, 10.0, 2.0)

    # Ex-E6 exact +6.5% CRPS improvement -> MUST fail and stay diagnostic_proxy_share
    obs_6_5 = [
        P1SurfaceCrpsObservation(
            period_no=f"26{i + 1:03d}",
            p0_tier1_crps=100.0,
            p1_tier1_crps=93.5,
            p0_tier2_crps=200.0,
            p1_tier2_crps=187.0,
            p0_log_payout_crps=1.0,
            p1_log_payout_crps=0.935,
        )
        for i in range(16)
    ]
    res_6_5 = evaluate_p1_e47_gate(obs_6_5, block_size=4, n_resamples=500, seed=47)
    assert res_6_5.crps_improvement_ratio == pytest.approx(0.065, abs=1e-9)
    assert res_6_5.is_certified_structural_p1 is False
    assert res_6_5.share_source == "diagnostic_proxy_share"

    # Strong +15.0% improvement with positive block-bootstrap CI -> certified
    obs_15 = [
        P1SurfaceCrpsObservation(
            period_no=f"26{i + 1:03d}",
            p0_tier1_crps=100.0 + (i % 3),
            p1_tier1_crps=(100.0 + (i % 3)) * 0.85,
            p0_tier2_crps=200.0 + (i % 5),
            p1_tier2_crps=(200.0 + (i % 5)) * 0.85,
            p0_log_payout_crps=1.0,
            p1_log_payout_crps=0.85,
        )
        for i in range(16)
    ]
    res_15 = evaluate_p1_e47_gate(obs_15, block_size=4, n_resamples=500, seed=47)
    assert res_15.crps_improvement_ratio == pytest.approx(0.15, abs=1e-9)
    assert res_15.bootstrap_ci_lower > 0.0
    assert res_15.is_certified_structural_p1 is True
    assert res_15.share_source == "structural_p1"

    # Mean >= 10%, but high block volatility drags CI lower <= 0 -> rejected
    obs_volatile = [
        P1SurfaceCrpsObservation(
            period_no=f"26{i + 1:03d}",
            p0_tier1_crps=100.0,
            p1_tier1_crps=45.0 if i < 8 else 130.0,
            p0_tier2_crps=200.0,
            p1_tier2_crps=90.0 if i < 8 else 260.0,
            p0_log_payout_crps=1.0,
            p1_log_payout_crps=0.45 if i < 8 else 1.30,
        )
        for i in range(16)
    ]
    res_vol = evaluate_p1_e47_gate(obs_volatile, block_size=4, n_resamples=500, seed=47)
    assert res_vol.crps_improvement_ratio >= 0.10
    assert res_vol.bootstrap_ci_lower <= 0.0
    assert res_vol.is_certified_structural_p1 is False
    assert res_vol.share_source == "diagnostic_proxy_share"

    # End-to-end walk-forward evaluation on strongly biased synthetic dataset
    periods = _make_synthetic_periods(
        16, P1Params(beta_p=1.0, beta_draw_hedge=0.45, beta_giant=0.40)
    )
    wf_gate = evaluate_p1_walk_forward_e47(
        periods, min_train_periods=5, block_size=2, n_resamples=300, seed=47
    )
    assert wf_gate.n_periods == 11
    assert set(wf_gate.surface_improvements) == {
        "tier1_count",
        "tier2_count",
        "log_payout",
    }
    assert wf_gate.crps_improvement_ratio > 0.0
