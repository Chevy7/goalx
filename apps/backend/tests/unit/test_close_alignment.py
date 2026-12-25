"""书商×每场收盘对齐件测试（feature-mining 票 05）。

收盘定义 = 赛前最后一条**完整**报价（CONTEXT 词条「最后可见记录价」：
不表示该时点实际可见或可下注）；PIT 资格线 = ``published_at ≤ kickoff``
（gold ``_trajectory_close``/clv/corpus_gate 门② 同一先例）；本票只建面
不建假设——无任何分歧指标。
"""

from __future__ import annotations

import sqlite3

import duckdb

from goalx_backend import db
from goalx_backend.data import close_alignment as ca

# ---------------------------------------------------------------------------
# 测试脚手架：内存 duckdb 假语料（fixture_universe/odds_change_event/
# bookmaker 三关系，列型对齐 silver 模式）+ 内存研究库。
# ---------------------------------------------------------------------------

_DUCK_SCHEMA = """
CREATE TABLE fixture_universe (
    sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR, away VARCHAR,
    home_goals SMALLINT, away_goals SMALLINT, stage VARCHAR, day VARCHAR,
    season VARCHAR
);
CREATE TABLE odds_change_event (
    sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,
    published_at TIMESTAMP WITH TIME ZONE, observed_at TIMESTAMP WITH TIME ZONE,
    source_order INTEGER,
    odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE,
    season VARCHAR
);
CREATE TABLE bookmaker (
    bookmaker_id VARCHAR, space VARCHAR, cid VARCHAR, name_en VARCHAR,
    name_zh_masked VARCHAR, match_count INTEGER,
    first_seen TIMESTAMP WITH TIME ZONE, last_seen TIMESTAMP WITH TIME ZONE
);
"""


def make_duck() -> duckdb.DuckDBPyConnection:
    """空壳假语料连接（三关系齐、零行）。"""
    con = duckdb.connect(":memory:")
    con.execute(_DUCK_SCHEMA)
    return con


def make_research() -> sqlite3.Connection:
    """内存研究库（v1+v2 迁移齐）。"""
    conn = db.connect_research(":memory:")
    return conn


def seed_fixture(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    *,
    kickoff_beijing: str,
    league: str = "英超",
    season: str = "2024-25",
    home: str = "甲",
    away: str = "乙",
) -> None:
    """fixture_universe 一行（kickoff 为北京 naive 墙钟）。"""
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, ?, ?, ?, ?, 1, 0, 'league',"
        " '2024-08-17', ?)",
        [sid, league, kickoff_beijing, home, away, season],
    )


def seed_event(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    book: str,
    *,
    published_utc: str,
    h: float | None,
    d: float | None,
    a: float | None,
    observed_utc: str | None = None,
    source_order: int = 1,
    market: str = "1x2",
    season: str = "2024-25",
) -> None:
    """odds_change_event 一行（published/observed 为 UTC；season 为事件面
    分区值，可与 fixture 的 canonical season 不同——面取 fixture 侧）。"""
    con.execute(
        "INSERT INTO odds_change_event VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            sid,
            book,
            market,
            published_utc,
            observed_utc or published_utc,
            source_order,
            h,
            d,
            a,
            season,
        ],
    )


def face_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM book_close_alignment ORDER BY sid, bookmaker_id"
    ).fetchall()


# ---------------------------------------------------------------------------
# 表形状（研究库迁移 v2）


def test_research_v2_creates_tables_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # 链长随研究库迁移增长（票 05 v2 / 票 07 v3 / 票 08 v4-v6）；本表
    # 形状自 v2 不变——钉链长不钉裸号（跨票并行同链的合并语义）
    from goalx_backend import migrations as _migrations

    assert db.migrate_research(conn) == _migrations.RESEARCH_MIGRATIONS[-1][0]
    assert (
        db.migrate_research(conn) == _migrations.RESEARCH_MIGRATIONS[-1][0]
    )  # 幂等重跑
    tables = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"book_close_alignment", "book_close_state"} <= tables
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(book_close_alignment)")}
    # 收盘三元组 + 最后更新时刻（published_at）+ PIT 追溯列（kickoff/
    # observed_at）+ 面定位列（league/season）
    assert {
        "sid",
        "bookmaker_id",
        "league",
        "season",
        "kickoff_utc",
        "odds_home",
        "odds_draw",
        "odds_away",
        "published_at",
        "observed_at",
        "built_at",
    } == cols
    conn.close()


# ---------------------------------------------------------------------------
# 收盘选取语义（PIT 资格线 = published_at ≤ kickoff）


def test_closing_picks_last_complete_pre_kickoff_event() -> None:
    duck_con = make_duck()
    rconn = make_research()
    # 北京 2024-08-17 15:00 开球 = UTC 07:00
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "srct:1x2:281",
        published_utc="2024-08-16 10:00:00+00",
        h=2.2,
        d=3.3,
        a=3.4,
        source_order=1,
    )
    seed_event(
        duck_con,
        "s1",
        "srct:1x2:281",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
        source_order=2,
    )
    # 场内价（published > kickoff）不得顶掉赛前末笔
    seed_event(
        duck_con,
        "s1",
        "srct:1x2:281",
        published_utc="2024-08-17 07:20:00+00",
        h=1.5,
        d=4.0,
        a=6.0,
        source_order=3,
    )
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 1
    row = face_rows(rconn)[0]
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (2.0, 3.4, 3.6)
    assert row["published_at"] == "2024-08-17T06:00:00.000+00:00"
    assert row["kickoff_utc"] == "2024-08-17T07:00:00.000+00:00"
    assert row["league"] == "英超"
    assert row["season"] == "2024-25"
    duck_con.close()
    rconn.close()


def test_far_row_is_isolated_and_named_in_report() -> None:
    """quant-data-repair 票 01：被回推一年的远期行不当收盘——读侧隔离，报告具名。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_fixture(duck_con, "s2", kickoff_beijing="2024-08-17 15:00:00")
    # 开球（UTC 2024-08-17 07:00）前 400 天的行：旧七列行被回推一年的形态
    far_at = "2023-06-13 07:00:00+00"
    # s1：该书本场只剩远期行 → 零资格行，不入面
    seed_event(duck_con, "s1", "b1", published_utc=far_at, h=1.5, d=4.0, a=6.0)
    # s2：远期行与正常赛前行并存 → 取正常行
    seed_event(
        duck_con, "s2", "b1", published_utc=far_at, h=1.5, d=4.0, a=6.0, source_order=1
    )
    seed_event(
        duck_con,
        "s2",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
        source_order=2,
    )
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-30T00:00:00+00:00")
    assert report["isolated_far"] == {
        "rows": 2,
        "sids_total": 2,
        "sids": ["s1", "s2"],
    }
    assert report["rows"] == 1
    rows = {(r["sid"], r["bookmaker_id"]): r for r in face_rows(rconn)}
    assert set(rows) == {("s2", "b1")}
    assert rows[("s2", "b1")]["odds_home"] == 2.0
    duck_con.close()
    rconn.close()


def test_same_timestamp_tie_later_source_order_wins() -> None:
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.2,
        d=3.3,
        a=3.4,
        source_order=5,
    )
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.4,
        d=3.2,
        a=3.2,
        source_order=9,
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    row = face_rows(rconn)[0]
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (2.4, 3.2, 3.2)
    duck_con.close()
    rconn.close()


def test_incomplete_final_event_falls_back_to_last_complete() -> None:
    """末笔价残行（解析 NULL）不顶掉前一笔完整价；仅残行的书无行。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b_ok",
        published_utc="2024-08-16 10:00:00+00",
        h=2.2,
        d=3.3,
        a=3.4,
        source_order=1,
    )
    seed_event(
        duck_con,
        "s1",
        "b_ok",
        published_utc="2024-08-17 06:00:00+00",
        h=None,
        d=3.5,
        a=3.5,
        source_order=2,
    )  # 残行：home NULL
    seed_event(
        duck_con,
        "s1",
        "b_bad",
        published_utc="2024-08-17 06:00:00+00",
        h=None,
        d=None,
        a=None,
        source_order=1,
    )  # 全残书
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 1
    row = face_rows(rconn)[0]
    assert row["bookmaker_id"] == "b_ok"
    assert row["odds_home"] == 2.2  # 回取前一笔完整价
    assert row["published_at"] == "2024-08-16T10:00:00.000+00:00"
    duck_con.close()
    rconn.close()


def test_dark_book_without_pre_kickoff_events_absent() -> None:
    """断供书商：只有场内事件的书面无收盘行（覆盖账如实缺）。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b_live_only",
        published_utc="2024-08-17 07:20:00+00",
        h=1.5,
        d=4.0,
        a=6.0,
    )
    seed_event(
        duck_con,
        "s1",
        "b_healthy",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 1
    assert face_rows(rconn)[0]["bookmaker_id"] == "b_healthy"
    duck_con.close()
    rconn.close()


def test_cross_day_boundary_beijing_midnight_kickoff() -> None:
    """跨日边界：北京 00:30 开球 = UTC 前日 16:30——恰等价入选、晚 1s 出局。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-18 00:30:00")
    seed_event(
        duck_con,
        "s1",
        "b_edge",
        published_utc="2024-08-17 16:30:00+00",
        h=1.9,
        d=3.4,
        a=4.0,
        source_order=1,
    )  # == kickoff：入选
    seed_event(
        duck_con,
        "s1",
        "b_edge",
        published_utc="2024-08-17 16:30:01+00",
        h=1.1,
        d=6.0,
        a=9.0,
        source_order=2,
    )  # 晚 1s：场内价出局
    seed_event(
        duck_con,
        "s1",
        "b_day_before",
        published_utc="2024-08-16 16:30:00+00",
        h=2.5,
        d=3.1,
        a=2.8,
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    rows = {r["bookmaker_id"]: r for r in face_rows(rconn)}
    assert rows["b_edge"]["odds_home"] == 1.9
    assert rows["b_edge"]["kickoff_utc"] == "2024-08-17T16:30:00.000+00:00"
    assert "b_day_before" in rows
    duck_con.close()
    rconn.close()


# ---------------------------------------------------------------------------
# 幂等 / 增量 / 降级


def test_full_rerun_idempotent() -> None:
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    seed_event(
        duck_con,
        "s1",
        "b2",
        published_utc="2024-08-17 05:00:00+00",
        h=2.1,
        d=3.3,
        a=3.5,
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    first = [tuple(r) for r in face_rows(rconn)]
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 2
    assert [tuple(r) for r in face_rows(rconn)] == first  # 字节级一致
    duck_con.close()
    rconn.close()


def test_incremental_picks_up_new_events_only_affected_sids() -> None:
    """增量 = 水位（含等于）后有新事件的场重算；严格早于水位的场零动作。

    水位含等于是尾批防线：与水位同毫秒晚到的事件不漏——代价是水位持有
    场每次被重算（内容幂等）。真正未受影响的场（s0）built_at 原样。
    """
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s0", kickoff_beijing="2024-08-17 13:00:00")
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_fixture(duck_con, "s2", kickoff_beijing="2024-08-17 17:00:00")
    seed_event(
        duck_con,
        "s0",
        "b1",
        published_utc="2024-08-17 04:00:00+00",
        h=2.5,
        d=3.0,
        a=2.8,
        observed_utc="2024-08-17 05:00:00+00",
    )
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
        observed_utc="2024-08-17 06:05:00+00",
    )
    seed_event(
        duck_con,
        "s2",
        "b1",
        published_utc="2024-08-17 08:00:00+00",
        h=1.8,
        d=3.5,
        a=4.2,
        observed_utc="2024-08-17 07:00:00+00",
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    before = {r["sid"]: dict(r) for r in face_rows(rconn)}
    # 新事件：s1 收盘被改写（observed 晚于水位 07:00）+ 新场 s3 落库
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:30:00+00",
        h=1.9,
        d=3.5,
        a=3.9,
        observed_utc="2024-08-18 00:00:00+00",
    )
    seed_fixture(duck_con, "s3", kickoff_beijing="2024-08-18 15:00:00")
    seed_event(
        duck_con,
        "s3",
        "b1",
        published_utc="2024-08-18 06:00:00+00",
        h=2.2,
        d=3.1,
        a=3.2,
        observed_utc="2024-08-18 06:05:00+00",
    )
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T01:00:00+00:00")
    assert report["mode"] == "incremental"
    # s1、s3（新事件）+ s2（水位==07:00 持有场，尾批防线）；s0 不动
    assert report["sids_recomputed"] == 3
    after = {r["sid"]: dict(r) for r in face_rows(rconn)}
    assert after["s1"]["odds_home"] == 1.9  # 新末笔生效
    assert after["s3"]["odds_home"] == 2.2  # 新场入面
    assert after["s0"] == before["s0"]  # 严格早于水位：built_at/内容原样
    assert after["s0"]["built_at"] == "2026-11-15T00:00:00+00:00"
    duck_con.close()
    rconn.close()


def test_incremental_without_new_events_tail_only_content_identical() -> None:
    """无新事件：只有水位持有场被尾批重算——面内容字节级不变、水位不动。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
        observed_utc="2024-08-17 06:05:00+00",
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    before = [tuple(r)[:10] for r in face_rows(rconn)]  # built_at 除外
    watermark_before = rconn.execute(
        "SELECT watermark_observed_at FROM book_close_state"
    ).fetchone()[0]
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T01:00:00+00:00")
    assert report["mode"] == "incremental"
    assert report["sids_recomputed"] == 1  # 仅水位持有场（尾批防线）
    assert report["watermark_observed_at"] == watermark_before
    assert [tuple(r)[:10] for r in face_rows(rconn)] == before  # 数据列幂等
    duck_con.close()
    rconn.close()


def test_degraded_duck_missing_noop() -> None:
    rconn = make_research()
    rconn.execute(
        "INSERT INTO book_close_alignment VALUES"
        " ('s1','b1','英超','2024-25','2024-08-17T07:00:00.000+00:00',"
        " 2.0,3.4,3.6,'2024-08-17T06:00:00.000+00:00',NULL,'t0')"
    )
    report = ca.materialize_book_close(rconn, None)
    assert report["mode"] == "degraded"
    assert rconn.execute("SELECT COUNT(*) FROM book_close_alignment").fetchone()[0] == 1
    rconn.close()


def test_empty_corpus_zero_rows_not_crash() -> None:
    duck_con = make_duck()
    rconn = make_research()
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 0
    assert report["watermark_observed_at"] is None
    duck_con.close()
    rconn.close()


def test_full_flag_forces_recompute_after_state() -> None:
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    report = ca.materialize_book_close(
        rconn, duck_con, full=True, now="2026-11-15T02:00:00+00:00"
    )
    assert report["mode"] == "full"
    assert face_rows(rconn)[0]["built_at"] == "2026-11-15T02:00:00+00:00"
    duck_con.close()
    rconn.close()


# ---------------------------------------------------------------------------
# 覆盖率账（top-8×14 联赛验收面）


def _seed_book(con: duckdb.DuckDBPyConnection, book_id: str, name: str) -> None:
    con.execute(
        "INSERT INTO bookmaker VALUES (?, '1x2', ?, ?, NULL, 1, NULL, NULL)",
        [book_id, name.replace(" ", ""), name],
    )


def test_coverage_account_matrix_and_threshold() -> None:
    duck_con = make_duck()
    rconn = make_research()
    # 两联赛各 2 场有事件；英超 2 场 b1 全覆盖、西甲 1/2 场 b1 覆盖
    for sid in ("e1", "e2"):
        seed_fixture(
            duck_con, sid, kickoff_beijing="2024-08-17 15:00:00", league="英超"
        )
    seed_fixture(duck_con, "x1", kickoff_beijing="2024-08-17 15:00:00", league="西甲")
    seed_fixture(duck_con, "x2", kickoff_beijing="2024-08-17 17:00:00", league="西甲")
    for sid in ("e1", "e2"):
        seed_event(
            duck_con,
            sid,
            "srct:1x2:281",
            published_utc="2024-08-17 06:00:00+00",
            h=2.0,
            d=3.4,
            a=3.6,
        )
    seed_event(
        duck_con,
        "x1",
        "srct:1x2:281",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    # x2 只有场内事件 → 分母计入、分子缺（断供书商如实缺）
    seed_event(
        duck_con,
        "x2",
        "srct:1x2:281",
        published_utc="2024-08-17 09:30:00+00",
        h=1.5,
        d=4.0,
        a=6.0,
    )
    _seed_book(duck_con, "srct:1x2:281", "Bet 365")
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    account = ca.coverage_account(rconn, duck_con)
    cells = account["books"]["Bet 365"]["cells"]
    assert cells["英超"]["total"] == 2
    assert cells["英超"]["covered"] == 2
    assert cells["西甲"]["total"] == 2
    assert cells["西甲"]["covered"] == 1
    assert account["min_cell"] == {"book": "Bet 365", "league": "西甲", "coverage": 0.5}
    assert account["meets_threshold"] is False  # 0.5 < 0.98
    assert account["face"]["rows"] == 3
    duck_con.close()
    rconn.close()


def test_coverage_account_passes_at_threshold_and_unmatched_books() -> None:
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "e1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "e1",
        "srct:1x2:177",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    _seed_book(duck_con, "srct:1x2:177", "Pinnacle")
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    account = ca.coverage_account(rconn, duck_con)
    assert account["books"]["Pinnacle"]["cells"]["英超"]["coverage"] == 1.0
    assert account["meets_threshold"] is True
    # 字典缺名：进 unmatched 清单不硬配；命中书仍出账
    account2 = ca.coverage_account(rconn, duck_con, names=("Ghost Book", "Pinnacle"))
    assert account2["books_unmatched"] == [
        {"name": "Ghost Book", "reason": "not_found"}
    ]
    assert "Pinnacle" in account2["books"]
    assert account2["meets_threshold"] is True
    duck_con.close()
    rconn.close()


def test_coverage_account_ambiguous_book_name_not_matched() -> None:
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "e1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "e1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    _seed_book(duck_con, "b1", "Clone")
    _seed_book(duck_con, "b2", "Clone")
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    account = ca.coverage_account(rconn, duck_con, names=("Clone",))
    assert account["books_unmatched"] == [{"name": "Clone", "reason": "ambiguous"}]
    assert account["meets_threshold"] is False  # 无命中书=insufficient 不冒充
    duck_con.close()
    rconn.close()


def test_null_published_complete_row_never_wins_arg_max() -> None:
    """F1 防御线：NULL published 完整三腿行不得胜出 arg_max。

    无资格过滤时 arg_max 对 NULL 键 struct 取最大（2026-11-15 实测），
    坏行胜出即 published_at=NULL → NOT NULL 违例炸库（响亮失败形态）；
    资格子句将其排除——本测锁该行为：坏行被剔、前一笔完整价胜出，
    仅剩坏行的书无行，整跑不炸。
    """
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "s1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "s1",
        "b_ok",
        published_utc="2024-08-16 10:00:00+00",
        h=2.2,
        d=3.3,
        a=3.4,
        source_order=1,
    )
    con = duck_con
    # 坏行直插（published_at NULL、三腿完整、行序更大）
    con.execute(
        "INSERT INTO odds_change_event VALUES"
        " ('s1', 'b_ok', '1x2', NULL, '2024-08-17 06:00:00+00', 9, 9.9, 9.9, 9.9,"
        " '2024-25')"
    )
    con.execute(
        "INSERT INTO odds_change_event VALUES"
        " ('s1', 'b_bad_only', '1x2', NULL, '2024-08-17 06:00:00+00', 9, 9.8, 9.8,"
        " 9.8, '2024-25')"
    )
    report = ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    assert report["rows"] == 1  # b_bad_only 无行；b_ok 回前一笔完整价
    row = face_rows(rconn)[0]
    assert row["bookmaker_id"] == "b_ok"
    assert row["published_at"] == "2024-08-16T10:00:00.000+00:00"
    assert row["odds_home"] == 2.2
    duck_con.close()
    rconn.close()


def test_coverage_account_counts_invalid_odds_rows() -> None:
    """F2：哨兵价行（odds ≤ 1.0）忠实入面，账单列计数不藏。"""
    duck_con = make_duck()
    rconn = make_research()
    seed_fixture(duck_con, "e1", kickoff_beijing="2024-08-17 15:00:00")
    seed_event(
        duck_con,
        "e1",
        "b1",
        published_utc="2024-08-17 06:00:00+00",
        h=2.0,
        d=3.4,
        a=3.6,
    )
    seed_event(
        duck_con,
        "e1",
        "b_sentinel",
        published_utc="2024-08-17 06:00:00+00",
        h=1.0,
        d=0.5,
        a=3.0,
    )  # 哨兵价：完整三腿但 odds ≤ 1.0
    ca.materialize_book_close(rconn, duck_con, now="2026-11-15T00:00:00+00:00")
    account = ca.coverage_account(rconn, duck_con)
    assert account["face"]["rows"] == 2
    assert account["face"]["invalid_odds_rows"] == 1  # 消费红线读侧自滤
    duck_con.close()
    rconn.close()
