"""事实域仓储测试。"""

from __future__ import annotations

import json
import sqlite3

from goalx_backend.data import fixtures as fx
from goalx_backend.data import results as rs
from goalx_backend.db import _apply_chain, connect
from goalx_backend.migrations import MIGRATIONS
from goalx_backend.models import DrawResultInput


def seed_fixtures(db: sqlite3.Connection, count: int) -> list[int]:
    """插入 count 场比赛，返回 fixture id 列表。"""
    comp = fx.upsert_competition(db, "英超")
    home = fx.upsert_team(db, "阿森纳")
    away = fx.upsert_team(db, "切尔西")
    return [
        fx.upsert_fixture(db, comp, f"2026-09-1{day}T10:00:00+00:00", home, away)
        for day in range(count)
    ]


def test_draw_result_upsert(db) -> None:
    fixture = seed_fixtures(db, 1)[0]
    first = rs.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=fixture, home_goals=2, away_goals=1, source="official"
        ),
    )
    second = rs.upsert_draw_result(  # 修正覆盖
        db,
        DrawResultInput(
            fixture_id=fixture,
            home_goals=2,
            away_goals=2,
            source="official",
            correction_reason="official correction",
        ),
    )
    assert second == first
    row = rs.get_draw_result(db, fixture)
    assert row is not None
    assert (row["home_goals"], row["away_goals"]) == (2, 2)
    assert rs.get_draw_result(db, 999) is None


def test_draw_results_bulk(db) -> None:
    one, two = seed_fixtures(db, 2)
    rs.upsert_draw_result(
        db, DrawResultInput(fixture_id=one, home_goals=1, away_goals=0)
    )
    rs.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=two, home_goals=0, away_goals=0, void=True, void_reason="腰斩"
        ),
    )
    got = rs.draw_results_for_fixtures(db, [one, two, 999])
    assert set(got) == {one, two}
    assert got[two]["void"] == 1


def test_hist_upsert_idempotent(db) -> None:
    row = {
        "competition": "E0",
        "season": "2425",
        "match_date": "2024-08-16",
        "home_team": "Man United",
        "away_team": "Fulham",
        "fthg": 1,
        "ftag": 0,
        "ftr": "H",
        "psc_home": 2.05,
        "psc_draw": 3.6,
        "psc_away": 4.1,
        "avgc_home": 2.1,
        "avgc_draw": 3.5,
        "avgc_away": 4.0,
    }
    assert rs.upsert_hist_matches(db, [row]) == 1
    assert rs.upsert_hist_matches(db, [dict(row, fthg=2)]) == 1  # 幂等覆盖
    stats = rs.hist_match_stats(db)
    assert stats == {"total": 1, "psc_present": 1, "avgc_present": 1}


def test_cost_ledger_credit_usage(db) -> None:
    rs.record_cost(
        db, "odds_api_credit", units=1.0, occurred_at="2026-09-01T00:00:00+00:00"
    )
    rs.record_cost(
        db, "odds_api_credit", units=2.0, occurred_at="2026-09-12T08:00:00+00:00"
    )
    rs.record_cost(db, "llm_call", units=1.0, amount_cny=0.02)
    assert rs.credit_usage(db, "2026-09-10T00:00:00+00:00") == 2.0
    assert rs.credit_usage(db, "2026-08-01T00:00:00+00:00") == 3.0


def test_draw_result_first_seen_survives_correction(db, monkeypatch) -> None:
    """quant-data-repair 票 02：更正改写 created_at（更正时刻），本机首见不动。"""
    fixture = seed_fixtures(db, 1)[0]
    # 首写 1 次取钟；更正 2 次（修订留痕 + 行）
    ticks = iter(
        (
            "2026-11-01T05:00:00+00:00",
            "2026-11-03T09:00:00+00:00",
            "2026-11-03T09:00:00+00:00",
        )
    )
    monkeypatch.setattr(rs, "utc_now_iso", lambda: next(ticks))
    rs.upsert_draw_result(
        db, DrawResultInput(fixture_id=fixture, home_goals=2, away_goals=1)
    )
    rs.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=fixture,
            home_goals=2,
            away_goals=2,
            correction_reason="official correction",
        ),
    )
    row = rs.get_draw_result(db, fixture)
    assert row is not None
    assert (row["created_at"], row["first_seen_at"]) == (
        "2026-11-03T09:00:00+00:00",
        "2026-11-01T05:00:00+00:00",
    )


def test_migration_v75_backfills_first_seen_from_the_first_revision() -> None:
    """v75 回填只认有据可查的：修订行取首条修订 previous 里的 created_at，
    未修订行=当前 created_at；收盘首次写入时刻不回填（未知不伪造）。"""
    conn = connect(":memory:")
    _apply_chain(conn, MIGRATIONS[:74])
    plain, revised = seed_fixtures(conn, 2)
    for fixture, created in (
        (plain, "2026-11-01T00:00:00+00:00"),
        (revised, "2026-11-04T00:00:00+00:00"),
    ):
        conn.execute(
            "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
            " created_at) VALUES (?, 1, 0, 'srct', ?)",
            (fixture, created),
        )
    conn.execute(
        "INSERT INTO draw_result_revisions (fixture_id, previous, replacement, reason,"
        " recorded_at) VALUES (?, ?, ?, 'corrected', '2026-11-04T00:00:00+00:00')",
        (
            revised,
            json.dumps(
                {
                    "fixture_id": revised,
                    "home_goals": 0,
                    "away_goals": 0,
                    "created_at": "2026-11-02T06:00:00+00:00",
                }
            ),
            json.dumps({"fixture_id": revised, "home_goals": 1, "away_goals": 0}),
        ),
    )
    conn.execute(
        "INSERT INTO frozen_decisions (fixture_id, selection_code, business_date,"
        " decision, reason_code, rule_version, as_of, odds, p_sharp, settled_outcome,"
        " p_sharp_close, close_ref, reconciled_at)"
        " VALUES (?, 'h', '2026-11-01', 'would_bet', 'edge', 'v1',"
        " '2026-11-01T12:00:00+00:00', 2.0, 0.5, 'won', 0.55, 'srct:pinnacle',"
        " '2026-11-05T00:00:00+00:00')",
        (plain,),
    )

    _apply_chain(conn, MIGRATIONS)

    seen = {
        int(row["fixture_id"]): row["first_seen_at"]
        for row in conn.execute("SELECT fixture_id, first_seen_at FROM draw_results")
    }
    assert seen == {
        plain: "2026-11-01T00:00:00+00:00",
        revised: "2026-11-02T06:00:00+00:00",
    }
    # v75 只加列不回填：旧收盘行在 v75 这一步还没有首写时刻
    v75_conn = conn
    assert "close_reconciled_at" in {
        row[1] for row in v75_conn.execute("PRAGMA table_info(frozen_decisions)")
    }
    legacy = conn.execute(
        "SELECT close_reconciled_at, reconciled_at FROM frozen_decisions"
        " WHERE fixture_id = ?",
        (plain,),
    ).fetchone()
    # v76 以最近一次对账触碰（首写时刻的上界）回填——旧行从此按它进窗受核
    assert (legacy["close_reconciled_at"], legacy["reconciled_at"]) == (
        "2026-11-05T00:00:00+00:00",
        "2026-11-05T00:00:00+00:00",
    )
    conn.close()


def test_migration_v75_leaves_legacy_close_time_alone_and_v76_fills_it() -> None:
    """v75 只加列、不动旧行；v76 才以 reconciled_at 回填（分两步各自幂等）。"""
    conn = connect(":memory:")
    _apply_chain(conn, MIGRATIONS[:74])  # v74：还没有这两列
    plain, _ = seed_fixtures(conn, 2)
    conn.execute(
        "INSERT INTO frozen_decisions (fixture_id, selection_code, business_date,"
        " decision, reason_code, rule_version, as_of, odds, p_sharp, settled_outcome,"
        " p_sharp_close, close_ref, reconciled_at)"
        " VALUES (?, 'h', '2026-11-01', 'would_bet', 'edge', 'v1',"
        " '2026-11-01T12:00:00+00:00', 2.0, 0.5, 'won', 0.55, 'srct:pinnacle',"
        " '2026-11-05T00:00:00+00:00')",
        (plain,),
    )
    _apply_chain(conn, MIGRATIONS[:75])  # 只到 v75
    row = conn.execute(
        "SELECT close_reconciled_at FROM frozen_decisions WHERE fixture_id = ?",
        (plain,),
    ).fetchone()
    assert row["close_reconciled_at"] is None
    _apply_chain(conn, MIGRATIONS)  # v76
    row = conn.execute(
        "SELECT close_reconciled_at FROM frozen_decisions WHERE fixture_id = ?",
        (plain,),
    ).fetchone()
    assert row["close_reconciled_at"] == "2026-11-05T00:00:00+00:00"
    conn.close()
