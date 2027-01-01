"""跨源实体映射层测试（票 77：两步法物化、kickoff 校准、别名桥、审计）。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import duckdb
import pytest

from goalx_backend import odds_math as om
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence
from goalx_backend.data.ingest import clubelo
from goalx_backend.evaluation import clv
from goalx_backend.modelling import team_align
from goalx_backend.models import MatchCodeInput, Tier

KICKOFF_UTC = "2026-09-12T19:00:00+00:00"  # 北京 09-13 03:00


def seed_universe(
    rows: list[tuple[str, str, str, str]],
) -> duckdb.DuckDBPyConnection:
    """内存 duckdb 假 fixture_universe（映射投影只需四列）。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe"
        " (sid VARCHAR, home VARCHAR, away VARCHAR, kickoff TIMESTAMP)"
    )
    for sid, home, away, kickoff in rows:
        con.execute(
            "INSERT INTO fixture_universe VALUES (?, ?, ?, ?::TIMESTAMP)",
            [sid, home, away, kickoff],
        )
    return con


def seed_fixture(
    db,
    *,
    home: str = "主队英超",
    away: str = "客队英超",
    kickoff: str = KICKOFF_UTC,
    league: str = "英超",
    tier: Tier = Tier.TIER1,
    business_date: str | None = None,
) -> int:
    # 缺省=北京当期业务日（留案票 01① 扫描活窗 ±2：静态旧日会被跳过）
    if business_date is None:
        business_date = fx_store.beijing_business_date()
    competition = fx_store.upsert_competition(db, league, tier=tier)
    home_id = fx_store.upsert_team(db, home)
    away_id = fx_store.upsert_team(db, away)
    fixture_id = fx_store.upsert_fixture(db, competition, kickoff, home_id, away_id)
    # live 兜底范围门读 match_codes.business_date（odds-read-switch 票 01）
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
        " VALUES (?, 'jingcai', ?, ?)",
        (fixture_id, business_date, f"周六{fixture_id:03d}"),
    )
    return fixture_id


# --- 两步确定性键解析（SidIndex） ---


def test_sid_index_primary_key_hit() -> None:
    """① 主客队名+北京日期唯一命中 → primary_key。"""
    index = mapping.SidIndex.build(
        mapping.load_universe(
            seed_universe([("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")])
        )
    )
    res = index.resolve("主队英超", "客队英超", KICKOFF_UTC)
    assert res.sid == "2790001"
    assert res.method == mapping.METHOD_PRIMARY_KEY


def test_sid_index_kickoff_fallback_for_name_variant() -> None:
    """② 客队名变体不中 ① → kickoff 精确+主队精确兜底命中。"""
    index = mapping.SidIndex.build(
        mapping.load_universe(
            seed_universe(
                [("2790002", "主队英超", "客队英超变体", "2026-09-13 03:00:00")]
            )
        )
    )
    res = index.resolve("主队英超", "客队英超", KICKOFF_UTC)
    assert res.sid == "2790002"
    assert res.method == mapping.METHOD_KICKOFF_EXACT


def test_resolve_variants_links_naming_variant_fixture(db) -> None:
    """变体组解析：竞彩/源T 系统性命名变体（赫塔费/赫塔菲型）经别名接通。

    真树点测 2026-09-27 发现的单名两步法死锁：① 主队名变体不中、
    ② 又要求主队精确——注入 srct 别名组后仍是精确串匹配，确定性保持。
    """
    index = mapping.SidIndex.build(
        mapping.load_universe(
            seed_universe([("2790003", "赫塔菲", "马拉加", "2026-09-20 20:00:00")])
        )
    )
    # 无别名：两步全不中
    res = index.resolve("赫塔费", "马拉加", "2026-09-20T12:00:00+00:00")
    assert res.sid is None
    assert res.candidates == ()
    # 注入变体组（canonical + srct 别名）→ primary_key 命中并记 provenance
    res_v = index.resolve_variants(
        ("赫塔费", "赫塔菲"), ("马拉加",), "2026-09-20T12:00:00+00:00"
    )
    assert res_v.sid == "2790003"
    assert res_v.method == mapping.METHOD_PRIMARY_KEY
    assert res_v.home_variant == "赫塔菲"


def test_sync_uses_injected_team_aliases(db) -> None:
    """同步消费注入别名组：变体场落链 + meta 记变体路径（bootstrap 闭环）。"""
    fixture_id = seed_fixture(db, home="赫塔费", away="马拉加")
    duck_con = seed_universe([("2790003", "赫塔菲", "马拉加", "2026-09-13 03:00:00")])
    home_row = db.execute(
        "SELECT home_team_id FROM fixtures WHERE id = ?", (fixture_id,)
    ).fetchone()
    aliases = {int(home_row["home_team_id"]): {"赫塔菲"}}
    stats = mapping.sync_fixture_links(db, duck_con, team_aliases=aliases)
    assert stats.linked == 1
    assert {alias for _, alias in stats.srct_alias_pairs} == {"赫塔菲", "马拉加"}
    row = db.execute(
        "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    assert json.loads(row["meta"])["home_variant"] == "赫塔菲"


def test_sid_index_ambiguous_and_none() -> None:
    """多候选且②步无唯一解=歧义（候选清单）；零候选=无。禁自信合并。

    注：① 步多候选但 fixture 开球与其中一行精确相等时，② 步确定性
    消歧为 kickoff_exact——同名同日不同开球是强区分键，不算歧义。
    """
    index = mapping.SidIndex.build(
        mapping.load_universe(
            seed_universe(
                [
                    ("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00"),
                    ("2790009", "主队英超", "客队英超", "2026-09-13 21:00:00"),
                ]
            )
        )
    )
    # fixture 开球 09-13 10:00Z=北京 18:00，与两行都不等 → 两步均无唯一解
    res = index.resolve("主队英超", "客队英超", "2026-09-13T10:00:00+00:00")
    assert res.sid is None
    assert res.candidates == ("2790001", "2790009")
    none = index.resolve("无关队", "另一队", KICKOFF_UTC)
    assert none.sid is None
    assert none.candidates == ()


# --- sync_fixture_links：物化 + kickoff canonical + 别名对 ---


def test_sync_links_and_alias_pairs(db) -> None:
    """命中落链（method=两步法路径）+ srct 别名对产出。"""
    fixture_id = seed_fixture(db)
    duck_con = seed_universe(
        [("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")]
    )
    stats = mapping.sync_fixture_links(db, duck_con)
    assert stats.fixtures == 1
    assert stats.linked == 1
    assert stats.unmapped == 0
    assert {alias for _, alias in stats.srct_alias_pairs} == {"主队英超", "客队英超"}
    row = db.execute(
        "SELECT * FROM source_match_links WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    assert row["source_match_id"] == "2790001"
    assert row["method"] == mapping.METHOD_PRIMARY_KEY
    assert row["status"] == mapping.STATUS_LINKED
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) == "2790001"


def test_sync_kickoff_aligned_to_universe(db) -> None:
    """kickoff canonical=源T：≤12h 漂移自动校准并留前值档案。"""
    fixture_id = seed_fixture(db, kickoff="2026-09-12T19:10:00+00:00")
    duck_con = seed_universe(
        [("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")]
    )
    stats = mapping.sync_fixture_links(db, duck_con)
    assert stats.kickoff_aligned == 1
    assert fx_store.get_fixture(db, fixture_id)["kickoff_utc"] == (
        "2026-09-12T19:00:00+00:00"
    )
    row = db.execute(
        "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    meta = json.loads(row["meta"])
    assert meta["kickoff_previous"] == "2026-09-12T19:10:00+00:00"
    assert meta["kickoff_drift_seconds"] == -600


def test_sync_kickoff_large_drift_flagged_not_aligned(db) -> None:
    """超 12h 漂移只标记不硬改（改期/错链人工队列）。"""
    fixture_id = seed_fixture(db, kickoff=KICKOFF_UTC)
    duck_con = seed_universe(
        [("2790001", "主队英超", "客队英超", "2026-09-13 23:00:00")]  # 漂 20h
    )
    stats = mapping.sync_fixture_links(db, duck_con)
    assert stats.kickoff_aligned == 0
    assert stats.kickoff_conflicts == 1
    assert fx_store.get_fixture(db, fixture_id)["kickoff_utc"] == KICKOFF_UTC


def test_sync_ambiguous_records_candidates(db) -> None:
    """歧义落 ambiguous 行 + 候选进 meta（人工队列输入）。"""
    fixture_id = seed_fixture(db, kickoff="2026-09-13T10:00:00+00:00")
    duck_con = seed_universe(
        [
            ("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00"),
            ("2790009", "主队英超", "客队英超", "2026-09-13 21:00:00"),
        ]
    )
    stats = mapping.sync_fixture_links(db, duck_con)
    assert stats.ambiguous == 1
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) is None
    row = db.execute(
        "SELECT status, meta FROM source_match_links WHERE fixture_id = ?",
        (fixture_id,),
    ).fetchone()
    assert row["status"] == mapping.STATUS_AMBIGUOUS
    assert json.loads(row["meta"])["candidates"] == ["2790001", "2790009"]


def test_sync_manual_link_preserved(db) -> None:
    """manual 人工链永不被自动同步覆写。"""
    fixture_id = seed_fixture(db, home="人工链队")
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, meta, mapped_at,
                confirmed_at)
        VALUES (?, 'srct', '9999999', 'manual', 'linked', '{}',
            '2026-09-27T00:00:00Z', '2026-09-27T00:00:00Z')
        """,
        (fixture_id,),
    )
    duck_con = seed_universe(
        [("2790001", "人工链队", "客队英超", "2026-09-13 03:00:00")]
    )
    mapping.sync_fixture_links(db, duck_con)
    row = db.execute(
        "SELECT source_match_id, method FROM source_match_links WHERE fixture_id = ?",
        (fixture_id,),
    ).fetchone()
    assert row["source_match_id"] == "9999999"
    assert row["method"] == mapping.METHOD_MANUAL


def test_sync_manual_link_still_aligns_kickoff(db) -> None:
    """
    manual 链不豁免 kickoff canonical（评审修正：人工裁决的是身份，开球仍以源T 为准）。
    """
    fixture_id = seed_fixture(db, home="人工链队", kickoff="2026-09-12T19:10:00+00:00")
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, meta, mapped_at,
                confirmed_at)
        VALUES (?, 'srct', '2790001', 'manual', 'linked', '{}',
            '2026-09-27T00:00:00Z', '2026-09-27T00:00:00Z')
        """,
        (fixture_id,),
    )
    duck_con = seed_universe(
        [("2790001", "人工链队", "客队英超", "2026-09-13 03:00:00")]
    )
    stats = mapping.sync_fixture_links(db, duck_con)
    assert stats.linked == 1
    assert stats.kickoff_aligned == 1
    assert fx_store.get_fixture(db, fixture_id)["kickoff_utc"] == (
        "2026-09-12T19:00:00+00:00"
    )
    # manual 行本体不被覆写（mapped_at/meta 原样）
    row = db.execute(
        "SELECT meta, mapped_at FROM source_match_links WHERE fixture_id = ?",
        (fixture_id,),
    ).fetchone()
    assert row["meta"] == "{}"


def test_sync_unmapped_clears_stale_non_manual(db) -> None:
    """不再解析的场撤历史非 manual 链（镜像真值）。"""
    fixture_id = seed_fixture(db, home="消失队")
    duck_con = seed_universe([("2790001", "消失队", "客队英超", "2026-09-13 03:00:00")])
    mapping.sync_fixture_links(db, duck_con)
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) == "2790001"
    # silver 重建后该场不在 universe；当期班也已知没有它（live_rows=[]）——
    # 没读当期班的调用方不得凭缺省宣称「已知空」（缺省 None=不撤链）
    # universe 整体读空不算数（输入不可信，不触发撤链）——留一行无关的
    without_it = seed_universe([("2790009", "无关队", "另一队", "2026-09-13 03:00:00")])
    stats = mapping.sync_fixture_links(db, without_it, live_rows=[])
    assert stats.unmapped == 1
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) is None


def test_sync_degraded_without_duck(db) -> None:
    """语料桥缺席 → 降级零动作（stats.degraded 置位）。"""
    seed_fixture(db)
    stats = mapping.sync_fixture_links(db, None)
    assert stats.degraded is not None
    assert stats.fixtures == 0
    assert (
        db.execute("SELECT COUNT(*) AS n FROM source_match_links").fetchone()["n"] == 0
    )


# --- kickoff overrides（jc_silver 冗余列改走映射的供给侧） ---


def _seed_kickoff_override_link(db) -> duckdb.DuckDBPyConnection:
    """开球覆写的最小依赖面：一场已确认链 × 竞彩官方 MatchCode；返回健康全集。"""
    fixture_id = seed_fixture(db)
    duck_con = seed_universe(
        [("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")]
    )
    mapping.sync_fixture_links(db, duck_con)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fixture_id,
            kind="jingcai",
            business_date="2026-09-12",
            code="周六001",
            source_match_id="123456",
        ),
    )
    db.commit()
    return duck_con


def test_srct_kickoff_overrides(db) -> None:
    """match_codes(jc matchId) × 物化链 × universe → matchId→源T 开球 ms。"""
    duck_con = _seed_kickoff_override_link(db)
    got = mapping.srct_kickoff_overrides(db, duck_con)
    expected_ms = int(datetime(2026, 9, 12, 19, tzinfo=UTC).timestamp() * 1000)
    assert got.overrides == {"123456": expected_ms}
    assert got.degraded is None  # 覆写可信：空表才是真的没有覆写


def test_kickoff_overrides_degraded_without_duck(db) -> None:
    """语料桥缺席=读不出可信的覆写：带原因返回、覆写表为空——调用方据此让位，
    不把空表当成「没有覆写」回落台账开球去发布（票 11）。"""
    _seed_kickoff_override_link(db)
    assert mapping.srct_kickoff_overrides(db, None) == mapping.KickoffOverrides(
        {}, mapping.BRIDGE_UNAVAILABLE
    )


def test_kickoff_overrides_degraded_when_universe_reads_empty(db) -> None:
    """桥在、视图在而全集读成空，库里有带 sid 的已链行：覆写同样不可信。判据与
    同步/核验同一份（``empty_universe_degraded``），不另抄。"""
    _seed_kickoff_override_link(db)
    got = mapping.srct_kickoff_overrides(db, seed_universe([]))
    assert got.overrides == {}
    assert got.degraded is not None
    assert got.degraded == mapping.empty_universe_degraded(
        db, [], dependents="any_link"
    )


def test_kickoff_overrides_degraded_when_universe_view_is_unreadable(db) -> None:
    """全集视图读不出（桥文件在、视图缺席）：读失败同样带原因返回。"""
    _seed_kickoff_override_link(db)
    got = mapping.srct_kickoff_overrides(db, duckdb.connect(":memory:"))
    assert got.overrides == {}
    assert got.degraded is not None
    assert "fixture_universe" in got.degraded


def test_kickoff_overrides_without_confirmed_links_do_not_read_the_universe(db) -> None:
    """对照：库里没有已确认链就没有依赖全集的内容——不读全集（视图缺席也不
    降级），空表就是真的没有覆写。"""
    seed_fixture(db)
    assert mapping.srct_kickoff_overrides(db, duckdb.connect(":memory:")) == (
        mapping.KickoffOverrides({})
    )


# --- audit ---


def test_audit_buckets_and_gate(db) -> None:
    """分桶未映射率 + tier1 起步门（<2%）+ 歧义人工队列。"""
    seed_fixture(db, home="甲队", away="乙队")
    seed_fixture(db, home="丙队", away="丁队", league="西甲")
    seed_fixture(db, home="戊队", away="己队", league="西甲")
    duck_con = seed_universe([("2790001", "甲队", "乙队", "2026-09-13 03:00:00")])
    mapping.sync_fixture_links(db, duck_con)
    report = mapping.audit_mapping(db)
    assert report["fixtures"] == 3
    assert report["linked"] == 1
    assert report["unmapped"] == 2
    assert report["per_competition"]["英超"]["unmapped_rate"] == 0.0
    assert report["per_competition"]["西甲"]["unmapped_rate"] == 1.0
    assert report["ambiguous_queue"] == []
    assert report["core_league_gate"]["pass"] is False


def test_audit_sync_pending_when_never_ran(db) -> None:
    """表空=同步未跑（sync_pending 置位，不伪装通过）。"""
    seed_fixture(db)
    report = mapping.audit_mapping(db)
    assert report["sync_pending"] is True
    assert report["core_league_gate"]["pass"] is False


def test_audit_ambiguous_queue_listing(db) -> None:
    """歧义队列逐条列出候选（人工裁决工作面）。"""
    seed_fixture(
        db, home="歧义队", away="客队英超", kickoff="2026-09-13T10:00:00+00:00"
    )
    duck_con = seed_universe(
        [
            ("2790001", "歧义队", "客队英超", "2026-09-13 03:00:00"),
            ("2790009", "歧义队", "客队英超", "2026-09-13 21:00:00"),
        ]
    )
    mapping.sync_fixture_links(db, duck_con)
    queue = mapping.audit_mapping(db)["ambiguous_queue"]
    assert len(queue) == 1
    assert queue[0]["candidates"] == ["2790001", "2790009"]


# --- clubelo 别名桥 + 点时查询（票 77 验收） ---


def _seed_elo(db, rows: list[dict[str, Any]]) -> None:
    from apps.backend.tests.conftest import seed_retired_archive_tables

    seed_retired_archive_tables(db, ("elo_ratings",))
    written = clubelo.upsert_ratings(db, rows)
    assert written == len(rows)
    db.commit()


def test_clubelo_alias_bridge_and_point_in_time(db) -> None:
    """英文别名桥接通 + 点时 Elo 按中文 canonical 队名走通。"""
    home = fx_store.upsert_team(db, "曼城")
    team_align.record_odds_api_alias(db, home, "Manchester City")
    db.commit()
    _seed_elo(
        db,
        [
            {
                "club": "Manchester City",
                "country": "ENG",
                "level": 1,
                "elo": 1920.0,
                "valid_from": "2026-01-01",
                "valid_to": "2026-07-31",
            },
            {
                "club": "Manchester City",
                "country": "ENG",
                "level": 1,
                "elo": 1950.0,
                "valid_from": "2026-08-01",
                "valid_to": None,
            },
        ],
    )
    report = team_align.sync_clubelo_aliases(db, clubelo.distinct_clubs(db))
    assert report.matched == 1
    assert report.added == 1
    alias = team_align.clubelo_alias_for_team(db, home)
    assert alias == "Manchester City"
    # 点时语义：区间行覆盖查询日；开区间行覆盖至今
    assert clubelo.rating_at(db, "Manchester City", date(2026, 6, 1)) == 1920.0
    assert clubelo.rating_at(db, "Manchester City", date(2026, 9, 1)) == 1950.0
    assert clubelo.rating_at(db, "Manchester City", date(2025, 1, 1)) is None


def test_clubelo_alias_unmatched_reported(db) -> None:
    """别名未覆盖的俱乐部进未命中清单，不硬配。"""
    report = team_align.sync_clubelo_aliases(db, ["Nowhere FC"])
    assert report.clubs_total == 1
    assert report.matched == 0
    assert report.unmatched == ["Nowhere FC"]


# --- CLV 消费端切换：物化链快路（基线两步法语义不变） ---


def _duck_with_event() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe"
        " (sid VARCHAR, home VARCHAR, away VARCHAR, kickoff TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('2790099', '源T主队名', '源T客队名', TIMESTAMP '2026-09-13 03:00:00')"
    )
    con.execute(
        "CREATE TABLE odds_change_event"
        " (sid VARCHAR, bookmaker_id VARCHAR, market VARCHAR,"
        " published_at TIMESTAMPTZ, odds_home DOUBLE, odds_draw DOUBLE,"
        " odds_away DOUBLE, kickoff TIMESTAMPTZ, observed_at TIMESTAMPTZ)"
    )
    # kickoff=Silver 行自带的冗余开球列（读侧远期行隔离按它判）
    con.execute(
        "INSERT INTO odds_change_event VALUES"
        " ('2790099', ?, '1x2', TIMESTAMPTZ '2026-09-12 05:00:00+08:00',"
        " 2.0, 3.5, 3.5, TIMESTAMPTZ '2026-09-13 03:00:00+08:00',"
        " TIMESTAMPTZ '2026-09-12 05:01:00+08:00')",
        [quote_evidence.SRCT_PINNACLE_BOOK],
    )
    return con


def test_clv_fast_path_via_link_sid(db) -> None:
    """manual 链 sid 直查收盘（队名与源T 全异、模糊两步必不中的场）。"""
    duck_con = _duck_with_event()
    fixture_id = seed_fixture(db)  # 主队英超/客队英超 ≠ 源T 名
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, meta, mapped_at,
                confirmed_at)
        VALUES (?, 'srct', '2790099', 'manual', 'linked', '{}',
            '2026-09-27T00:00:00Z', '2026-09-27T00:00:00Z')
        """,
        (fixture_id,),
    )
    db.commit()
    sid = mapping.srct_sid_for_fixture_strict(db, fixture_id)
    close = clv.srct_closing_prob(
        duck_con, "主队英超", "客队英超", KICKOFF_UTC, "h", sid=sid
    )
    assert close is not None
    prob, source, basis = close
    assert source == "srct_1x2_closing"
    assert basis == "srct_pinnacle"
    assert prob == pytest.approx(om.shin_implied((2.0, 3.5, 3.5))[0])


def test_clv_fallback_only_when_explicitly_allowed(db) -> None:
    """桥内两步兜底=明确标记的历史研究兼容口径（allow_fallback），缺省不兜底。"""
    duck_con = _duck_with_event()
    args = ("源T主队名", "源T客队名", KICKOFF_UTC, "h")
    assert clv.srct_closing_prob(duck_con, *args) is None  # 前向/正式消费缺省关
    close = clv.srct_closing_prob(duck_con, *args, allow_fallback=True)
    assert close is not None
    assert close[2] == "srct_pinnacle"
    no_match = clv.srct_closing_prob(
        duck_con, "主队英超", "客队英超", KICKOFF_UTC, "h", allow_fallback=True
    )
    assert no_match is None


# --- live 兜底（odds-read-switch 票 01）：当期班 srct_shift_matches 行 ---


def test_live_universe_rows_projection() -> None:
    """checkpoint 行投影：UTC ISO → 北京 naive；开球缺行跳过。"""
    rows = list(
        mapping.live_universe_rows(
            [
                {
                    "sid": "3001",
                    "home": "A队",
                    "away": "B队",
                    "kickoff_utc": "2026-10-31T12:30:00+00:00",
                },
                {"sid": "3002", "home": "C队", "away": "D队", "kickoff_utc": None},
                {"sid": "3003", "home": "E队", "away": "F队", "kickoff_utc": ""},
            ]
        )
    )
    assert len(rows) == 1
    assert rows[0].kickoff_bj == datetime(2026, 10, 31, 20, 30)


def test_sync_live_shift_links_on_sale_fixture(db) -> None:
    """universe 零命中 → live 两步法兜底落链（origin=live_shift）；连跑幂等。"""
    fixture_id = seed_fixture(db, business_date="2026-09-12")
    duck_con = seed_universe([])  # 在售场未锚定：universe 空
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.linked == 1
    assert stats.live_linked == 1
    row = db.execute(
        "SELECT * FROM source_match_links WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    assert row["source_match_id"] == "3003932"
    assert row["status"] == mapping.STATUS_LINKED
    assert json.loads(row["meta"])["origin"] == mapping.ORIGIN_LIVE_SHIFT
    stats2 = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats2.live_linked == 1
    assert (
        db.execute(
            "SELECT COUNT(*) FROM source_match_links WHERE fixture_id = ?",
            (fixture_id,),
        ).fetchone()[0]
        == 1
    )


def test_sync_live_shift_kickoff_gate_rejects(db) -> None:
    """live 命中但开球越界（>10min）→ 不入链（改期/错档），计拒数。"""
    fixture_id = seed_fixture(db, business_date="2026-09-12")  # 北京 09-13 03:00
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 7, 0),  # +4h 越界
        )
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.linked == 0
    assert stats.live_kickoff_rejected == 1
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) is None


def test_sync_live_shift_ambiguous_candidates(db) -> None:
    """live 多候选 → ambiguous（origin=live_shift），候选进 meta 人工队列。"""
    fixture_id = seed_fixture(
        db, kickoff="2026-09-13T10:00:00+00:00", business_date="2026-09-12"
    )  # 北京 18:00
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3001001",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        ),
        mapping.UniverseRow(
            sid="3001009",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 21, 0),
        ),
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.ambiguous == 1
    row = db.execute(
        "SELECT status, meta FROM source_match_links WHERE fixture_id = ?",
        (fixture_id,),
    ).fetchone()
    assert row["status"] == mapping.STATUS_AMBIGUOUS
    meta = json.loads(row["meta"])
    assert meta["candidates"] == ["3001001", "3001009"]
    assert meta["origin"] == mapping.ORIGIN_LIVE_SHIFT


def test_sync_universe_precedes_live(db) -> None:
    """universe 命中优先：live 同名场不覆写（历史面 canonical）。"""
    fixture_id = seed_fixture(db)
    duck_con = seed_universe(
        [("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")]
    )
    live = [
        mapping.UniverseRow(
            sid="3009999",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.live_linked == 0
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) == "2790001"


def test_sync_live_variant_via_aliases(db) -> None:
    """live 变体命中（RB莱比锡型）：注入别名组参与两步法，meta 记变体路径。"""
    fixture_id = seed_fixture(db, home="莱比锡红牛", business_date="2026-09-12")
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3018855",
            home="RB莱比锡",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    home_row = db.execute(
        "SELECT home_team_id FROM fixtures WHERE id = ?", (fixture_id,)
    ).fetchone()
    aliases = {int(home_row["home_team_id"]): {"RB莱比锡"}}
    stats = mapping.sync_fixture_links(
        db,
        duck_con,
        team_aliases=aliases,
        live_rows=live,
        live_business_dates={"2026-09-12", "2026-09-13"},
    )
    assert stats.live_linked == 1
    row = db.execute(
        "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()
    meta = json.loads(row["meta"])
    assert meta["home_variant"] == "RB莱比锡"
    assert meta["origin"] == mapping.ORIGIN_LIVE_SHIFT
    assert {alias for _, alias in stats.srct_alias_pairs} == {"RB莱比锡", "客队英超"}


def test_sync_live_scope_gated_by_business_date(db) -> None:
    """范围门：历史业务日（窗口外）不走 live 兜底——当期班档案是累积表。"""
    fixture_id = seed_fixture(db, business_date="2026-09-01")
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.linked == 0
    assert stats.live_linked == 0
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) is None


def test_sync_live_checkpoint_unknown_keeps_links(db) -> None:
    """空≠无（correctness F1）：live_rows=None（checkpoint 未知）不撤现有 live 链。"""
    fixture_id = seed_fixture(db, business_date="2026-09-12")
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    window = {"2026-09-12", "2026-09-13"}
    mapping.sync_fixture_links(db, duck_con, live_rows=live, live_business_dates=window)
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) == "3003932"
    unknown = mapping.sync_fixture_links(
        db, duck_con, live_rows=None, live_business_dates=window
    )
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) == "3003932"
    assert unknown.degraded == "live_rows unavailable"
    # 已知空 []：镜像真值撤链
    mapping.sync_fixture_links(db, duck_con, live_rows=[], live_business_dates=window)
    assert mapping.srct_sid_for_fixture_strict(db, fixture_id) is None


def test_sync_live_link_does_not_align_kickoff(db) -> None:
    """live 链不校准 kickoff（correctness F2）：防与 JC 回灌互写摆动。"""
    fixture_id = seed_fixture(
        db, kickoff="2026-09-12T19:05:00+00:00", business_date="2026-09-12"
    )  # 北京 03:05
    duck_con = seed_universe([])
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),  # -5min，门内
        )
    ]
    stats = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert stats.live_linked == 1
    assert stats.kickoff_aligned == 0
    assert fx_store.get_fixture(db, fixture_id)["kickoff_utc"] == (
        "2026-09-12T19:05:00+00:00"
    )


def test_srct_sids_for_fixtures_matches_singular(db) -> None:
    """批量 sid 解析与单场语义同（UNIQUE(fixture_id, source) 保证无歧义），
    未链/重复入参/空集各归其位（odds-read-switch 小账：haircut N+1→批查）。"""
    linked = seed_fixture(db)
    unlinked = seed_fixture(db, home="无链主队", away="无链客队")
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, meta, mapped_at,
                confirmed_at)
        VALUES (?, 'srct', '3003932', 'primary_key', 'linked', '{}',
                '2026-09-12T00:00:00Z', '2026-09-12T00:00:00Z')
        """,
        (linked,),
    )
    db.commit()
    assert mapping.srct_sids_for_fixtures(db, []) == {}
    # 重复入参去重、未链缺席——键集与单场调用逐一等同
    batch = mapping.srct_sids_for_fixtures(db, [linked, linked, unlinked])
    assert batch == {linked: "3003932"}
    assert (batch.get(linked), batch.get(unlinked)) == (
        mapping.srct_sid_for_fixture_strict(db, linked),
        mapping.srct_sid_for_fixture_strict(db, unlinked),
    )


def test_srct_sids_chunk_merge_above_chunk_size(db) -> None:
    """分块边界：>900 id 跨块合并结果完整（IN 绑定变量上限防御，十年面
    ~49k id 场景）。"""
    ids = []
    for i in range(901):  # _ID_CHUNK=900 → 恰跨两块
        fid = seed_fixture(db, home=f"队{i}", away=f"客{i}")
        ids.append(fid)
    linked = ids[0], ids[450], ids[900]  # 三块位各取一（首/中/尾）
    for fid in linked:
        db.execute(
            """
            INSERT INTO source_match_links
                (fixture_id, source, source_match_id, method, status, meta,
                 mapped_at, confirmed_at)
            VALUES (?, 'srct', '3001', 'primary_key', 'linked', '{}',
                    '2026-09-12T00:00:00Z', '2026-09-12T00:00:00Z')
            """,
            (fid,),
        )
    db.commit()
    batch = mapping.srct_sids_for_fixtures(db, ids)
    assert set(batch) == set(linked)  # 跨块无一漏
    assert set(batch.values()) == {"3001"}
    # 广义 joined 门同口径：全量 id 门内=链集（无 odds_api 行）
    assert mapping.joined_fixture_ids(db, ids) == set(linked)


def test_sync_scan_window_skips_stale_keeps_links(db) -> None:
    """留案票 01①：扫描活窗 ±2——活窗外历史场跳过（stale_skipped 计数）
    且既有链冻结保留（不再每拍重解析/撤链）；manual 行任何日期照常同步；
    活窗内场（真缺口）照常撤改。"""
    old_fid = seed_fixture(db, home="老场队", business_date="2026-09-12")
    fresh_fid = seed_fixture(db, home="主队英超")  # 缺省 bd=当期，在活窗内
    duck_con = seed_universe(
        [
            ("2790001", "老场队", "客队英超", "2026-09-13 03:00:00"),
            ("2790002", "主队英超", "客队英超", "2026-09-13 03:00:00"),
        ]
    )
    # 首拍带显式 live 窗（老业务日并入扫描窗）建链——模拟其在售期已链
    mapping.sync_fixture_links(
        db, duck_con, live_business_dates={"2026-09-12", "2026-09-13"}
    )
    assert mapping.srct_sid_for_fixture_strict(db, old_fid) == "2790001"
    assert mapping.srct_sid_for_fixture_strict(db, fresh_fid) == "2790002"
    # universe 重建后两场都不在：活窗内场撤链（真缺口照常镜像），
    # 活窗外历史场跳过且既有链冻结（stale_skipped 计数缺账）
    stats = mapping.sync_fixture_links(
        db,
        seed_universe([("2790009", "无关队", "另一队", "2026-09-13 03:00:00")]),
        live_rows=[],
    )
    assert stats.stale_skipped == 1
    assert stats.fixtures == 1
    assert mapping.srct_sid_for_fixture_strict(db, old_fid) == "2790001"  # 冻结保留
    assert mapping.srct_sid_for_fixture_strict(db, fresh_fid) is None  # 活窗内撤链
    # manual 行不受活窗限制：老业务日 manual 链照常同步
    # 冻结链转 manual（人工认领这条旧链）
    db.execute(
        "UPDATE source_match_links SET method='manual'"
        " WHERE fixture_id=? AND source='srct'",
        (old_fid,),
    )
    stats2 = mapping.sync_fixture_links(db, seed_universe([]))
    assert stats2.fixtures == 2  # fresh + manual（活窗外 manual 不跳过）
    assert stats2.stale_skipped == 0


def test_linked_sid_teams_skip_filter(db) -> None:
    """英文对子输入查询（identity-alias 票 01）：全量 linked、队级跳过门。"""
    comp = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home = fx_store.upsert_team(db, "主队英文已足")
    away = fx_store.upsert_team(db, "客队待解析")
    fixture = fx_store.upsert_fixture(db, comp, KICKOFF_UTC, home, away)
    mapping.link_fixture_sid(db, fixture, "2789205", method=mapping.METHOD_MANUAL)
    team_align.record_srct_en_aliases(db, [(home, "Already Known")])
    rows = mapping.linked_sid_teams(db, skip_team_ids={home})
    # away 未在跳过集 → 行保留（home 已足只作陪衬位）
    assert [(r.sid, r.fixture_id, r.home_team_id, r.away_team_id) for r in rows] == [
        ("2789205", fixture, home, away)
    ]
    # 双队都已持 srct_en → 常态每拍零读
    team_align.record_srct_en_aliases(db, [(away, "Away Name")])
    assert mapping.linked_sid_teams(db, skip_team_ids={home, away}) == []


def test_srct_en_alias_pairs_from_raw(db, tmp_path) -> None:
    """编排粘合（identity-alias 票 01）：raw 重解析产对子，幂等+miss 计数。"""
    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.data.ingest.srct import ODDS_DATASET
    from goalx_backend.tasks import _srct_en_alias_pairs

    store = CorpusStore(tmp_path)
    body = (
        '\ufeffvar matchname="English Premier League";\n'
        'var hometeam="Nottingham Forest";\n'
        'var guestteam="Chelsea";\n'
        'var game=Array("");'
    ).encode("utf-8")
    linked = seed_fixture(db, home="森林", away="切尔西")
    mapping.link_fixture_sid(db, linked, "2789205", method=mapping.METHOD_MANUAL)
    # 无 raw 页的已链场次 → miss 计数不抛错
    orphan = seed_fixture(db, home="孤儿", away="无页")
    mapping.link_fixture_sid(db, orphan, "9999999", method=mapping.METHOD_MANUAL)
    db.commit()
    pairs, misses = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert misses == 2  # 两场都还没有 raw 页
    assert pairs == []
    store.ingest_raw("srct", ODDS_DATASET, "2789205", body, ext=".js")
    pairs, misses = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert misses == 1
    assert len(pairs) == 2  # (森林, Nottingham Forest) + (切尔西, Chelsea)
    home_id = fx_store.find_team_by_name(db, "森林")["id"]
    assert (home_id, "Nottingham Forest") in pairs
    # 队级幂等门：已落库后常态零对子（孤儿场仍 miss 1）
    team_align.record_srct_en_aliases(db, pairs)
    again, misses_again = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert again == []
    assert misses_again == 1
    store.close()


def test_srct_en_alias_pairs_falls_back_to_open_key_prematch(db, tmp_path) -> None:
    """ADR-0013 §2：赛前在售场尚无夜班裸 sid 页时，零网络回退读取 {sid}@open 归档页。"""
    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.data.ingest import srct_shift
    from goalx_backend.data.ingest.srct import ODDS_DATASET
    from goalx_backend.tasks import _srct_en_alias_pairs

    store = CorpusStore(tmp_path)
    body = (
        '\ufeffvar matchname="Australia A-League";\n'
        'var hometeam="Melbourne Victory";\n'
        'var guestteam="Wellington Phoenix";\n'
        'var game=Array("");'
    ).encode("utf-8")
    linked = seed_fixture(db, home="墨尔本胜利", away="惠灵顿凤凰")
    mapping.link_fixture_sid(db, linked, "3041423", method=mapping.METHOD_MANUAL)
    db.commit()

    store.ingest_raw(
        "srct", ODDS_DATASET, srct_shift.open_key("3041423"), body, ext=".js"
    )
    pairs, misses = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert misses == 0
    home_id = fx_store.find_team_by_name(db, "墨尔本胜利")["id"]
    away_id = fx_store.find_team_by_name(db, "惠灵顿凤凰")["id"]
    assert set(pairs) == {
        (home_id, "Melbourne Victory"),
        (away_id, "Wellington Phoenix"),
    }
    store.close()


def test_srct_en_alias_pairs_bad_archive_and_shape_drift(db, tmp_path) -> None:
    """坏档与形态漂移不抛错只计数（correctness F1/F5）。"""
    import gzip as gzip_mod

    from goalx_backend.data.corpus_store import CorpusStore
    from goalx_backend.data.ingest.srct import ODDS_DATASET
    from goalx_backend.tasks import _srct_en_alias_pairs

    linked = seed_fixture(db, home="森林", away="切尔西")
    mapping.link_fixture_sid(db, linked, "2789205", method=mapping.METHOD_MANUAL)
    db.commit()
    store = CorpusStore(tmp_path)
    # 截断裸 gz 且 @open 完好在档：裸档损坏必须如实计 misses=1，不得静默绕过坏档
    from goalx_backend.data.ingest import srct_shift

    valid_open = (
        '\ufeffvar matchname="EPL";\n'
        'var hometeam="Nottingham Forest";\n'
        'var guestteam="Chelsea";\n'
        'var game=Array("");'
    ).encode("utf-8")
    store.ingest_raw(
        "srct", ODDS_DATASET, srct_shift.open_key("2789205"), valid_open, ext=".js"
    )
    store.raw_path("srct", ODDS_DATASET, "2789205", ext=".js").write_bytes(
        gzip_mod.compress(b"var hometeam=")[:-4]
    )
    pairs, misses = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert pairs == []
    assert misses == 1
    # 页在而英文名缺（形态漂移）：同样计数
    store.ingest_raw(
        "srct",
        ODDS_DATASET,
        "2789205",
        b"var game=Array('');",
        ext=".js",
    )
    pairs, misses = _srct_en_alias_pairs(db, corpus_root=tmp_path)
    assert pairs == []
    assert misses == 2
    store.close()


def test_joined_fixture_ids_event_id_only_counts_linked(db) -> None:
    """广义已链口径钉死（correctness F3）：odds_api 链只看 event_id——
    与旧探针谓词(event_id+sport_key 双非空)的差异是显式选择。"""
    comp = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home = fx_store.upsert_team(db, "只号无键")
    away = fx_store.upsert_team(db, "对家")
    fixture = fx_store.upsert_fixture(db, comp, KICKOFF_UTC, home, away)
    db.execute(
        "UPDATE fixtures SET odds_api_event_id = 'evt-x' WHERE id = ?",
        (fixture,),
    )
    db.commit()
    assert mapping.joined_fixture_ids(db, [fixture]) == {fixture}


# ---- 批 5 佐证闸同车：单侧推导链 strict 读口 + 结算佐证核 ----


def _link(conn, fixture_id: int, sid: str, method: str, meta: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO source_match_links"
        " (fixture_id, source, source_match_id, method, status, meta, mapped_at,"
        " confirmed_at)"
        " VALUES (?, 'srct', ?, ?, 'linked', ?, '2026-11-21T00:00:00+00:00', ?)"
        " ON CONFLICT(fixture_id, source) DO UPDATE SET"
        " source_match_id=excluded.source_match_id, method=excluded.method,"
        " meta=excluded.meta, confirmed_at=excluded.confirmed_at",
        (
            fixture_id,
            sid,
            method,
            json.dumps(meta),
            # 双侧直链=已确认；单侧 kickoff_exact=候选（批 1 身份边界）
            None if method == "kickoff_exact" else "2026-11-21T00:00:00+00:00",
        ),
    )
    conn.commit()


def test_strict_readport_and_verify_evidence(db) -> None:
    """primary_key 恒可；kickoff_exact 候选=None，独立佐证 ok 才事后放行（批 1）。"""
    fid_direct = seed_fixture(db)
    fid_single = seed_fixture(db, home="单侧队", away="单侧对手")
    _link(db, fid_direct, "s1", "primary_key", {})
    _link(db, fid_single, "s2", "kickoff_exact", {"method": "kickoff_exact"})

    # 未核：直链可读；单侧推导链=候选（strict 读口拒绝）
    assert mapping.srct_identity(db, fid_single).state == "candidate"
    assert mapping.srct_sid_for_fixture_strict(db, fid_direct) == "s1"
    assert mapping.srct_sid_for_fixture_strict(db, fid_single) is None

    # 佐证核：draw_results 结算 2:1 × universe 终场 2:1 → ok；缺 draw_results
    # 的对照组 unsettled
    db.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
        " created_at) VALUES (?, 2, 1, 'jc', '2026-11-21T00:00:00+00:00')",
        (fid_single,),
    )
    db.commit()
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES ('s2', 'a', 'b',"
        " '2026-09-12 19:00:00', 2, 1)"
    )
    counts = mapping.verify_link_evidence(db, con)
    con.close()
    # 批 1：全链核验——直链 s1 无 universe 行=unsettled（确认不受影响）；
    # 单侧链 s2 与独立赛果（source=jc）相符只记 score_check，**仍不确认**
    # （比分只定位冲突，不确认身份）
    assert (counts["links"], counts["ok"], counts["unsettled"]) == (2, 1, 1)
    assert (counts["confirmed"], counts["pending"]) == (1, 1)
    assert mapping.srct_sid_for_fixture_strict(db, fid_single) is None
    assert mapping.srct_identity(db, fid_single).state == "candidate"
    meta = json.loads(
        db.execute(
            "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fid_single,)
        ).fetchone()[0]
    )
    assert meta["score_check"] == "ok"  # 原 meta 键保留（覆写只加佐证位）
    assert meta["method"] == "kickoff_exact"


def test_verify_evidence_mismatch_and_unsettle(db) -> None:
    """结算 0:0 × universe 1:0 → mismatch 拒；duck 桥缺席只报 unsettled、不写。"""
    fid = seed_fixture(db, home="错链队", away="错链对手")
    _link(db, fid, "s9", "kickoff_exact", {})
    db.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
        " created_at) VALUES (?, 0, 0, 'jc', '2026-11-21T00:00:00+00:00')",
        (fid,),
    )
    db.commit()
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES ('s9', 'a', 'b',"
        " '2026-09-12 19:00:00', 1, 0)"
    )
    counts = mapping.verify_link_evidence(db, con)
    assert counts["mismatch"] == 1
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None
    # duck 缺席（空≠无）：比对面缺席 → 只报 unsettled 计数、不写——已存的核对
    # 不被「未知」覆盖（否则被拒的候选在桥回来前会读成待核）
    before = db.total_changes
    counts2 = mapping.verify_link_evidence(db, None)
    assert counts2["unsettled"] == 1
    assert db.total_changes == before
    # 返回标明没写的原因是桥缺席（与「全集读空」可区分：见 test_identity_boundary）
    assert counts2["degraded"] == mapping.BRIDGE_UNAVAILABLE
    meta = json.loads(
        db.execute(
            "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fid,)
        ).fetchone()[0]
    )
    assert meta["score_check"] == "mismatch"
    assert mapping.srct_identity(db, fid).state == "rejected"
    con.close()


def test_link_state_counts_candidate_gate(db) -> None:
    """链面四态计数：已确认/候选（未结算与已结算未佐证同属待核）。"""
    fid_settled = seed_fixture(db, home="已结算队", away="对手一")
    fid_pending = seed_fixture(db, home="未结算队", away="对手二")
    _link(db, fid_settled, "s1", "kickoff_exact", {})
    _link(db, fid_pending, "s2", "kickoff_exact", {})
    db.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
        " created_at) VALUES (?, 1, 0, 'jc', '2026-11-21T00:00:00+00:00')",
        (fid_settled,),
    )
    db.commit()
    counts = mapping.link_state_counts(db)
    assert counts == {
        "confirmed": 0,
        "candidate": 2,  # 独立佐证到达前一律待核
        "rejected": 0,
        "ambiguous": 0,
    }


def test_score_check_survives_resync_same_sid(db) -> None:
    """批 5 correctness F1：sync 重解同 sid 链不抹结算核对标注；换 sid 才作废。"""
    fid = seed_fixture(db)
    _link(db, fid, "s1", "kickoff_exact", {})
    db.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
        " created_at) VALUES (?, 2, 1, 'jc', '2026-11-21T00:00:00+00:00')",
        (fid,),
    )
    db.commit()
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES ('s1', '主队英超', '客队英超',"
        " '2026-09-13 03:00:00', 2, 1)"  # 北京墙钟（KICKOFF_UTC=09-12 19:00Z）
    )
    mapping.verify_link_evidence(db, con)
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None  # 比分相符不确认
    # 晚间定拍重解（同 sid）：核对标注存活（换 sid 才作废）。本例 universe
    # 双侧字面名同向 → 重解成 primary_key，**由双方球队身份**确认（非比分）
    mapping.sync_fixture_links(db, con)
    row = db.execute(
        "SELECT method, evidence, meta FROM source_match_links WHERE fixture_id = ?",
        (fid,),
    ).fetchone()
    assert (row["method"], row["evidence"]) == ("primary_key", "names")
    assert mapping.srct_sid_for_fixture_strict(db, fid) == "s1"
    meta = json.loads(
        db.execute(
            "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fid,)
        ).fetchone()[0]
    )
    assert meta["score_check"] == "ok"
    con.close()


def test_strict_read_null_meta_returns_none_not_crash(db) -> None:
    """批 5 correctness F4：SQL NULL meta（可空列）不炸读口/核验。"""
    fid = seed_fixture(db, home="空注记队", away="对手")
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, meta, mapped_at) VALUES (?, 'srct', 's9',"
        " 'kickoff_exact', 'linked', NULL, '2026-11-21T00:00:00+00:00')",
        (fid,),
    )
    db.commit()
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None
    counts = mapping.verify_link_evidence(db, None)
    assert counts["links"] == 1  # 全链路不抛（NULL 当 {} 处理）


# --- 续修 correctness review：全表复核的输入护栏、自愈、候选保留 ---


def test_recheck_on_empty_universe_is_degraded_not_mass_withdrawal(db) -> None:
    """全表复核读得出但为空的 universe（库里已有链）=输入不可信，零动作降级——
    不拿一次空读撤掉整表（爆炸半径曾是整表且不可自愈）。"""
    seed_fixture(db)
    mapping.sync_fixture_links(
        db,
        seed_universe([("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")]),
        live_rows=[],
    )
    assert db.execute("SELECT count(*) FROM source_match_links").fetchone()[0] == 1
    stats = mapping.sync_fixture_links(
        db, seed_universe([]), live_rows=[], recheck_linked=True
    )
    assert stats.degraded is not None
    assert stats.degraded.startswith(
        "fixture_universe empty with 1 universe-backed links"
    )
    assert (stats.fixtures, stats.unmapped) == (0, 0)
    assert db.execute("SELECT count(*) FROM source_match_links").fetchone()[0] == 1


def test_withdrawn_link_is_restored_when_the_universe_row_returns(db) -> None:
    """撤除不是终点：复核集取版本留痕里的「曾有过链」，输入恢复后下一拍即自愈。
    场次放在扫描活窗之外——只有复核集能救它（窗口扫描本来就够不着）。"""
    fixture_id = seed_fixture(db, business_date="2026-09-12")  # 活窗外（-2 天之外）
    row = ("2790001", "主队英超", "客队英超", "2026-09-13 03:00:00")
    other = ("2790009", "无关队", "另一队", "2026-09-13 03:00:00")
    # 首拍带显式 live 窗（老业务日并入扫描窗）建链——模拟其在售期已链
    mapping.sync_fixture_links(
        db,
        seed_universe([row]),
        live_rows=[],
        live_business_dates={"2026-09-12", "2026-09-13"},
    )
    assert mapping.srct_identity(db, fixture_id).state == "confirmed"
    withdrawn = mapping.sync_fixture_links(
        db, seed_universe([other]), live_rows=[], recheck_linked=True
    )
    assert withdrawn.stale_skipped == 0  # 复核集覆盖到了它
    assert (withdrawn.unmapped, mapping.srct_identity(db, fixture_id).state) == (
        1,
        "unlinked",
    )
    mapping.sync_fixture_links(
        db, seed_universe([row, other]), live_rows=[], recheck_linked=True
    )
    identity = mapping.srct_identity(db, fixture_id)
    assert (identity.state, identity.sid) == ("confirmed", "2790001")
    assert [v["reason"] for v in mapping.link_versions(db, fixture_id)] == [
        "linked",
        "withdrawn",
        "linked",
    ]


def test_unresolvable_candidate_is_kept_for_review(db) -> None:
    """证据不足的候选不再解析时保留（规格「证据不足暂留待核」）；已确认的才撤。
    撤掉后复核读不到它、研究读口还会把它当成「完全无链」放开旧查询兜底。"""
    candidate = seed_fixture(db, home="候选队")
    confirmed = seed_fixture(db, away="另一客队")
    mapping.sync_fixture_links(
        db,
        seed_universe(
            [
                ("2790001", "候选队", "别的队", "2026-09-13 03:00:00"),
                ("2790002", "主队英超", "另一客队", "2026-09-13 03:00:00"),
            ]
        ),
        live_rows=[],
    )
    assert mapping.srct_identity(db, candidate).state == "candidate"
    assert mapping.srct_identity(db, confirmed).state == "confirmed"
    gone = seed_universe([("2790009", "无关队", "又一队", "2026-09-13 03:00:00")])
    stats = mapping.sync_fixture_links(db, gone, live_rows=[], recheck_linked=True)
    assert stats.unmapped == 2
    assert mapping.srct_identity(db, confirmed).state == "unlinked"  # 镜像真值
    assert mapping.srct_identity(db, candidate).state == "candidate"  # 留待复核
    assert mapping.srct_sid_for_research(db, candidate) == (None, False)


def test_empty_universe_with_live_rows_keeps_syncing_on_every_beat(db) -> None:
    """在售期「universe 空、live 行在场」是合法形态，且每一拍都得照常同步：
    首拍经当期班落链后，后续复核拍不得因为「universe 空 + 库里有链」被判成
    输入不可信而永久零动作——当期班已知为空时该撤的照撤，新上的场照链。"""
    first_fid = seed_fixture(db)
    live = [
        mapping.UniverseRow(
            sid="3003932",
            home="主队英超",
            away="客队英超",
            kickoff_bj=datetime(2026, 9, 13, 3, 0),
        )
    ]
    duck_con = seed_universe([])
    first = mapping.sync_fixture_links(db, duck_con, live_rows=live)
    assert first.live_linked == 1
    second = mapping.sync_fixture_links(
        db, duck_con, live_rows=live, recheck_linked=True
    )
    assert (second.degraded, second.live_linked) == (None, 1)  # 第二拍不是零动作
    # 当期班已知为空：live 链照撤（护栏只保护依赖 universe 的链）
    mapping.sync_fixture_links(db, duck_con, live_rows=[], recheck_linked=True)
    assert db.execute("SELECT count(*) FROM source_match_links").fetchone()[0] == 0
    fresh_fid = seed_fixture(db, home="新上场", away="新客队")
    third = mapping.sync_fixture_links(
        db,
        duck_con,
        live_rows=[
            *live,
            mapping.UniverseRow(
                sid="3003933",
                home="新上场",
                away="新客队",
                kickoff_bj=datetime(2026, 9, 13, 3, 0),
            ),
        ],
        recheck_linked=True,
    )
    assert (third.degraded, third.live_linked) == (None, 2)  # 新上的场照链
    assert {
        fid for (fid,) in db.execute("SELECT fixture_id FROM source_match_links")
    } == {first_fid, fresh_fid}


# --- 赛事门（quant-data-repair 票 02，ADR-0012 2026-11-30 修订）---


@pytest.mark.parametrize(
    ("runtime", "source", "expected"),
    [
        ("英超", "英超", "same"),  # 直名
        ("欧冠", "欧冠杯", "same"),  # 竞彩↔源T 跨源词形差（登记的对齐对）
        ("欧罗巴", "欧罗巴杯", "same"),
        ("瑞超", "瑞典超", "same"),  # 日页原标签经 leagues 归一
        ("英联赛杯", "英超", "conflict"),  # 两个不同赛事：已证错链的形态
        ("英超", "英冠", "conflict"),
        ("英超", "", "unknown"),  # 源侧标签缺失
        ("英超", None, "unknown"),
        ("", "英超", "unknown"),  # 运行面标签缺失
        (None, "英超", "unknown"),
        (
            "巴甲",
            "巴西甲",
            "same",
        ),  # Ticket 11 Fix B：命中 JC_LEAGUE_TO_CATALOG 单点真源
        ("英联赛杯", "英联杯", "same"),  # Ticket 11 Fix B：命中 JC_LEAGUE_TO_CATALOG
        ("未知联赛A", "未知联赛B", "unknown"),  # 未登记且不在 scope=不可比
        ("巴甲", "未知联赛B", "unknown"),
    ],
)
def test_competition_verdict(
    runtime: str | None, source: str | None, expected: str
) -> None:
    """赛事门判定：归一后同一赛事=佐证；都归一得出却不同=冲突；任一侧缺失或
    源侧不可比=未知（不否决）。"""
    assert mapping.competition_verdict(runtime, source) == expected


def test_runtime_league_aliases_agree_with_research_vocabulary() -> None:
    """运行面对齐表与研究目录词表是同一批跨源词形差（两处口径分叉=身份判定的
    隐性裂缝）；目标域 ⊆ CorpusScope。"""
    from goalx_backend.data.jc_srct_identity import JC_LEAGUE_TO_SCOPE
    from goalx_backend.data.leagues import (
        CORPUS_SCOPE_LEAGUES,
        JC_LEAGUE_ALIASES,
    )

    research = {k: v for k, v in JC_LEAGUE_TO_SCOPE.items() if k not in (v, "瑞超")}
    assert JC_LEAGUE_ALIASES["欧冠"] == research["欧冠"]
    assert JC_LEAGUE_ALIASES["欧罗巴"] == research["欧罗巴"]
    assert set(JC_LEAGUE_ALIASES.values()) <= set(CORPUS_SCOPE_LEAGUES)
