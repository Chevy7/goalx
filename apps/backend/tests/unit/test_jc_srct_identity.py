"""JC SP↔源T sid 历史身份对齐件测试（feature-mining 票 06）。

四步确定性键（先例 source_match_links 两步法+变体组，ADR-0012——本票是
JC 官方 SP 历史面与源T fixture_universe 的 sid 桥，覆盖十年全量）：
① name_day（主客全名+最后变价北京日精确唯一）；② name_window（同键
窗口 [last, last+7] 唯一）；③ derive（联赛+窗口+单侧全名精确唯一锚，
变体侧过联赛词典门）；④ variant 回放（JC teamId 锚定的变体组再走①②键）。
唯一命中才落链；多候选/零候选挂因队列不硬凑（禁自信合并）。比分对账
（JC sectionsNo999 × universe goals）= report-only 审计，不做门。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import duckdb
import pytest

from goalx_backend import db
from goalx_backend.data import jc_srct_identity as ib
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES

# ---------------------------------------------------------------------------
# 脚手架：内存 duckdb 假语料 fixture_universe + tmp CorpusStore bronze
# jc/sp_history + 内存研究库（迁移链全量，本票三表 v7）。
# ---------------------------------------------------------------------------

_DUCK_SCHEMA = """
CREATE TABLE fixture_universe (
    sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR, away VARCHAR,
    home_goals SMALLINT, away_goals SMALLINT, season VARCHAR
);
"""


def make_duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(_DUCK_SCHEMA)
    return con


def make_research() -> sqlite3.Connection:
    from apps.backend.tests.conftest import seed_retired_archive_tables

    conn = db.connect_research(":memory:")
    seed_retired_archive_tables(
        conn,
        ("jc_srct_identity", "jc_srct_name_variants", "jc_srct_identity_state"),
    )
    return conn


def seed_universe(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    *,
    home: str,
    away: str,
    kickoff: str,
    league: str = "英超",
    season: str = "2020-21",
    home_goals: int | None = 2,
    away_goals: int | None = 1,
) -> None:
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [sid, league, kickoff, home, away, home_goals, away_goals, season],
    )


def _odds_rows(dates: list[str]) -> list[dict[str, str]]:
    return [{"updateDate": d, "updateTime": "12:00:00"} for d in dates]


def seed_jc(
    store: CorpusStore,
    match_id: str,
    *,
    home: str,
    away: str,
    league: str,
    home_id: int,
    away_id: int,
    dates: list[str],
    score: str = "2:1",
    home_abbrev: str | None = None,
    away_abbrev: str | None = None,
    is_cancel: int = 0,
    settled: bool = True,
) -> None:
    """bronze jc/sp_history 一行（oddsHistory 身份字段+hadList 变价日）。

    ``settled``=末版响应是否带开奖组合（批 2 终态闸：数字比分无组合
    =赛中动态截面，score_check 判 unsettled 不判 ok/mismatch）。
    """
    store.append_bronze(
        "jc",
        "sp_history",
        [
            {
                "provider": "jc",
                "dataset": "sp_history",
                "sid": match_id,
                "fetched_at": f"2026-11-15T00:00:0{len(match_id) % 10}+00:00",
                "parser_version": "jc_sp_v1",
                "raw_sha": "",
                "payload": {
                    "isCancel": is_cancel,
                    "oddsHistory": {
                        "matchId": int(match_id),
                        "homeTeamAllName": home,
                        "homeTeamAbbName": home_abbrev or home,
                        "awayTeamAllName": away,
                        "awayTeamAbbName": away_abbrev or away,
                        "homeTeamId": home_id,
                        "awayTeamId": away_id,
                        "leagueAbbName": league,
                        "leagueAllName": league,
                        "leagueId": "1",
                        "hadList": _odds_rows(dates),
                    },
                    "matchResultList": (
                        [{"poolCode": "HAD", "code": "H", "combination": "3"}]
                        if settled
                        else []
                    ),
                    "sectionsNo999": score,
                },
            }
        ],
    )


def rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM jc_srct_identity ORDER BY jc_match_id"
    ).fetchall()


def row(conn: sqlite3.Connection, match_id: str) -> sqlite3.Row:
    got = conn.execute(
        "SELECT * FROM jc_srct_identity WHERE jc_match_id = ?", (match_id,)
    ).fetchone()
    assert got is not None
    return got


# ---------------------------------------------------------------------------
# 表形状（本票三表；链长相对——主链 v7）


def test_research_migration_creates_tables_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.migrate_research(conn)
    db.migrate_research(conn)  # 幂等
    names = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    # v4 Ticket 05 (Ex-C5): retired v1 archive tables are omitted in Schema v2.
    assert {
        "jc_srct_identity",
        "jc_srct_name_variants",
        "jc_srct_identity_state",
    }.isdisjoint(names)


def test_league_scope_map_targets_inside_corpus_scope() -> None:
    """JC 联赛受控词表的目标域 ⊆ CORPUS_SCOPE_LEAGUES（词表纪律）。"""
    assert set(ib.JC_LEAGUE_TO_SCOPE.values()) <= set(CORPUS_SCOPE_LEAGUES)
    # 真树实测的两个跨源词形（欧冠/欧罗巴 vs 欧冠杯/欧罗巴杯）在表内
    assert ib.JC_LEAGUE_TO_SCOPE["欧冠"] == "欧冠杯"
    assert ib.JC_LEAGUE_TO_SCOPE["欧罗巴"] == "欧罗巴杯"


# ---------------------------------------------------------------------------
# 基线链接：四步键 + 比分审计


def test_name_day_links_exact_pair_same_day(tmp_path: Path) -> None:
    """① 全名+同日精确：双侧 canonical 名与最后变价日都吻合一锤定音。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-13", "2020-08-15"],
    )
    rconn = make_research()
    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )
    assert report["mode"] == "build"
    r = row(rconn, "1001")
    assert r["status"] == "linked"
    assert r["sid"] == "s1"
    assert r["method"] == "name_day"
    assert r["tier"] == "tier1"
    assert r["kickoff_date"] == "2020-08-15"
    assert r["home_srct"] == "甲"
    assert r["away_srct"] == "乙"
    assert r["score_check"] == "ok"
    assert r["season"] == "2020-21"


def test_name_window_links_shifted_kickoff(tmp_path: Path) -> None:
    """② 窗口键：开球北京日=最后变价日+3，全名精确在窗内唯一。"""
    duck = make_duck()
    seed_universe(duck, "s2", home="丙", away="丁", kickoff="2020-08-18 03:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1002",
        home="丙",
        away="丁",
        league="英超",
        home_id=12,
        away_id=13,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "1002")
    assert r["status"] == "linked"
    assert r["method"] == "name_window"
    assert r["tier"] == "tier2"


def test_out_of_scope_league_not_in_face(tmp_path: Path) -> None:
    """JC 121 联赛面里 CorpusScope 外（日职/美职/巴甲）不进桥面。"""
    duck = make_duck()
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1003",
        home="甲",
        away="乙",
        league="日职",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )
    assert rows(rconn) == []
    assert report["jc_rows"]["in_scope"] == 0
    assert report["jc_rows"]["out_of_scope"] == 1


def test_degraded_without_duck_zero_action(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1004",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    report = ib.materialize_jc_srct_identity(
        rconn, store, None, now="2026-11-15T00:00:00+00:00"
    )
    assert report["mode"] == "degraded"
    assert rows(rconn) == []


# ---------------------------------------------------------------------------
# 黄金例三分支（先例沿用：同名异国 / 同城德比名近 / 赞助冠名变更）


def test_golden_homonym_teams_two_leagues_same_day(tmp_path: Path) -> None:
    """同名球队异国：同 (主,客) 名同日出现在两个 scope 联赛——联赛门
    定向解析到 JC 所报联赛的那场，不歧义不串联赛。"""
    duck = make_duck()
    seed_universe(
        duck,
        "sA",
        home="阿森纳",
        away="切尔西",
        kickoff="2020-08-15 22:00:00",
        league="英超",
        season="2020-21",
    )
    seed_universe(
        duck,
        "sB",
        home="阿森纳",
        away="切尔西",
        kickoff="2020-08-15 23:00:00",
        league="西甲",
        season="2020-21",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "2001",
        home="阿森纳",
        away="切尔西",
        league="英超",
        home_id=20,
        away_id=21,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "2001")
    assert r["status"] == "linked"
    assert r["sid"] == "sA"
    assert r["method"] == "name_day"


def test_golden_league_label_drift_falls_to_global_unique(tmp_path: Path) -> None:
    """源T 联赛标签漂移：JC 报英超、源T 把该场归到别处——联赛门 miss
    后全域唯一兜底命中（league_free provenance），多候选才歧义。"""
    duck = make_duck()
    seed_universe(
        duck,
        "sA",
        home="阿森纳",
        away="切尔西",
        kickoff="2020-08-15 22:00:00",
        league="西甲",
        season="2020-21",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "2002",
        home="阿森纳",
        away="切尔西",
        league="英超",
        home_id=20,
        away_id=21,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "2002")
    assert r["status"] == "linked"
    assert r["sid"] == "sA"
    assert r["league_srct"] == "西甲"
    assert json.loads(r["meta"])["league_free"] is True


def test_golden_derby_dense_week_anchor_collision(tmp_path: Path) -> None:
    """同城德比名近/密集赛周：JC 主客名各与窗内多场撞车——主锚集 size 2
    拒、客锚唯一但主名在源T联赛词典（另一场真实主队）拒——不硬凑，挂
    name_unresolved 队列带窗内候选。"""
    duck = make_duck()
    # 窗内三场：主锚「甲」撞两场（密集赛周），客锚「乙」唯一但候选场的
    # 主队是源T词典里的另一支队（丙）——两侧锚互相拆台
    seed_universe(
        duck,
        "m1",
        home="甲",
        away="X队",
        kickoff="2020-08-15 22:00:00",
        season="2020-21",
    )
    seed_universe(
        duck,
        "m2",
        home="甲",
        away="Y队",
        kickoff="2020-08-17 22:00:00",
        season="2020-21",
    )
    seed_universe(
        duck,
        "m3",
        home="丙",
        away="乙",
        kickoff="2020-08-16 22:00:00",
        season="2020-21",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "2003",
        home="甲",
        away="乙",
        league="英超",
        home_id=30,
        away_id=31,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "2003")
    assert r["status"] == "miss"
    assert r["cause"] == "name_unresolved"
    meta = json.loads(r["meta"])
    assert set(meta["context_candidates"]) == {"m1", "m2", "m3"}


def test_golden_cross_season_anchors_exclusive(tmp_path: Path) -> None:
    """derive 互斥锚子句（F7）：跨 6/7 月分界，主锚/客锚各自唯一但指向
    不同赛季的两场候选——对侧锚集不空且不同场即互相拆台，双侧 derive
    均拒，挂 name_unresolved 不硬凑。词典门双侧放行（乙/甲不在对方当季
    词典），拒绝只能来自互斥锚子句——本例即该子句的直接单测。"""
    duck = make_duck()
    # 主锚「甲」唯一命中旧赛季收尾场；客锚「乙」唯一命中新赛季揭幕场
    seed_universe(
        duck,
        "c1",
        home="甲",
        away="X队",
        kickoff="2020-07-11 22:00:00",
        season="2019-20",
    )
    seed_universe(
        duck,
        "c2",
        home="Y队",
        away="乙",
        kickoff="2020-07-16 22:00:00",
        season="2020-21",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "2004",
        home="甲",
        away="乙",
        league="英超",
        home_id=32,
        away_id=33,
        dates=["2020-07-10"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "2004")
    assert r["status"] == "miss"
    assert r["cause"] == "name_unresolved"
    assert set(json.loads(r["meta"])["context_candidates"]) == {"c1", "c2"}


def test_golden_sponsor_rename_via_derive_and_replay(tmp_path: Path) -> None:
    """赞助冠名变更：JC 名十年不变（老冠名）、源T 改名（新冠名）——
    ③ 单侧锚 derive 链新场并收获变体对，④ 回放链掉窗内撞车的历史场。"""
    duck = make_duck()
    # 2020 场：源T 名已改「新冠名」；JC 仍叫「老冠名」，对手名两侧一致
    seed_universe(
        duck,
        "r1",
        home="新冠名",
        away="对手",
        kickoff="2020-08-15 22:00:00",
        season="2020-21",
    )
    # 2016 历史场：源T (新冠名 vs 丙)，窗内另有 (丁 vs 丙) 使客锚失去唯一
    seed_universe(
        duck,
        "r2",
        home="新冠名",
        away="丙",
        kickoff="2016-09-20 21:00:00",
        season="2016-17",
    )
    seed_universe(
        duck,
        "r3",
        home="丁",
        away="丙",
        kickoff="2016-09-22 21:00:00",
        season="2016-17",
    )
    store = CorpusStore(tmp_path)
    # JC 2020 场：derive（客锚「对手」唯一）→ 链 r1 + 收获 (900, 老冠名→新冠名)
    seed_jc(
        store,
        "3001",
        home="老冠名",
        away="对手",
        league="英超",
        home_id=900,
        away_id=901,
        dates=["2020-08-14", "2020-08-15"],
        score="2:1",
    )
    # JC 2016 场：客锚「丙」窗内两场 → derive 拒；回放变体组命中 r2
    seed_jc(
        store,
        "3002",
        home="老冠名",
        away="丙",
        league="英超",
        home_id=900,
        away_id=902,
        dates=["2016-09-19"],
        score="1:0",
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r1 = row(rconn, "3001")
    assert r1["status"] == "linked"
    assert r1["sid"] == "r1"
    assert r1["method"] == "derive_away_exact"
    assert r1["tier"] == "tier3"
    r2 = row(rconn, "3002")
    assert r2["status"] == "linked"
    assert r2["sid"] == "r2"
    assert r2["method"] == "variant_window"
    assert r2["tier"] == "tier4"
    # 变体词典件：JC teamId 锚定的 (jc 名, 源T 名) 对入档可审计；
    # 同名对（jc 名==源T 名）不进词典（只收真变体）
    pairs = {
        (r["jc_team_id"], r["jc_name"], r["srct_name"])
        for r in rconn.execute("SELECT * FROM jc_srct_name_variants")
    }
    assert (900, "老冠名", "新冠名") in pairs
    assert (901, "对手", "对手") not in pairs


# ---------------------------------------------------------------------------
# 失败模式：挂因队列（对不上不硬凑）


def test_miss_league_absent_in_corpus(tmp_path: Path) -> None:
    """瑞超型：受控词表内、源T 语料零行——结构性缺口单列挂因。"""
    duck = make_duck()
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "4001",
        home="甲",
        away="乙",
        league="瑞超",
        home_id=40,
        away_id=41,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "4001")
    assert r["status"] == "miss"
    assert r["cause"] == "league_absent"


def test_miss_league_day_empty_in_corpus(tmp_path: Path) -> None:
    """语料洞：联赛在、该周窗内零场（源T 未覆盖该比赛日）。"""
    duck = make_duck()
    seed_universe(
        duck,
        "s9",
        home="甲",
        away="乙",
        kickoff="2019-03-10 22:00:00",
        season="2018-19",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "4002",
        home="丙",
        away="丁",
        league="英超",
        home_id=42,
        away_id=43,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "4002")
    assert r["status"] == "miss"
    assert r["cause"] == "league_day_empty"


def test_ambiguous_records_candidates(tmp_path: Path) -> None:
    """同名对同日跨两联赛且 JC 所报联赛门 miss → 全域两候选 ambiguous。"""
    duck = make_duck()
    seed_universe(
        duck,
        "x1",
        home="国民队",
        away="河床",
        kickoff="2020-08-15 22:00:00",
        league="英超",
        season="2020-21",
    )
    seed_universe(
        duck,
        "x2",
        home="国民队",
        away="河床",
        kickoff="2020-08-15 23:00:00",
        league="西甲",
        season="2020-21",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "4003",
        home="国民队",
        away="河床",
        league="荷甲",
        home_id=44,
        away_id=45,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "4003")
    assert r["status"] == "ambiguous"
    assert r["cause"] == "ambiguous_candidates"
    assert sorted(json.loads(r["meta"])["candidates"]) == ["x1", "x2"]


def test_score_mismatch_report_only(tmp_path: Path) -> None:
    """比分对账 report-only：JC 台账比分与源T 不一致（改判/未结算占位）
    只标记计数，不撤链——键是门，比分是审计透镜。"""
    duck = make_duck()
    seed_universe(
        duck,
        "s5",
        home="甲",
        away="乙",
        kickoff="2020-08-15 22:00:00",
        home_goals=3,
        away_goals=0,
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "5001",
        home="甲",
        away="乙",
        league="英超",
        home_id=50,
        away_id=51,
        dates=["2020-08-15"],
        score="0:0",
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    r = row(rconn, "5001")
    assert r["status"] == "linked"
    assert r["score_check"] == "mismatch"
    account = ib.alignment_account(rconn)
    assert account["score_audit"]["mismatch"] == 1
    assert account["score_audit"]["ok"] == 0


# ---------------------------------------------------------------------------
# 幂等/增量/确定性


def test_incremental_noop_on_unchanged_input(tmp_path: Path) -> None:
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    first = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )
    assert first["mode"] == "build"
    before = [
        tuple(r)
        for r in rconn.execute("SELECT * FROM jc_srct_identity ORDER BY jc_match_id")
    ]
    second = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-12-01T00:00:00+00:00"
    )
    assert second["mode"] == "noop"
    after = [
        tuple(r)
        for r in rconn.execute("SELECT * FROM jc_srct_identity ORDER BY jc_match_id")
    ]
    assert before == after  # 零动作：built_at 不翻新


def test_incremental_rebuild_on_new_bronze(tmp_path: Path) -> None:
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    seed_universe(duck, "s6", home="戊", away="己", kickoff="2020-08-20 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert row(rconn, "1001")["sid"] == "s1"
    # 新场入 bronze → 水位翻新 → 全量重建（幂等：旧行不重复）
    seed_jc(
        store,
        "1006",
        home="戊",
        away="己",
        league="英超",
        home_id=14,
        away_id=15,
        dates=["2020-08-20"],
    )
    third = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert third["mode"] == "build"
    assert len(rows(rconn)) == 2
    assert row(rconn, "1006")["sid"] == "s6"


def test_incremental_rebuild_on_universe_value_backfill(tmp_path: Path) -> None:
    """F1 增量指纹空洞：universe 就地值回填（行数/最大开球不动）由内容
    摘要兜住——goals 改写触发重建，score_check 不陈旧。"""
    duck = make_duck()
    seed_universe(
        duck,
        "s1",
        home="甲",
        away="乙",
        kickoff="2020-08-15 22:00:00",
        home_goals=3,
        away_goals=0,
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
        score="0:0",
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert row(rconn, "1001")["score_check"] == "mismatch"
    # 赛果回填（判负改比分场景）：行数与最大开球都不动 → 摘要变 → 重建
    duck.execute("UPDATE fixture_universe SET home_goals = 0 WHERE sid = 's1'")
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert rerun["mode"] == "build"
    assert row(rconn, "1001")["score_check"] == "ok"


def test_bronze_missing_keeps_old_face(tmp_path: Path) -> None:
    """F2：bronze 缺席/stat 瞬时失败（锚空串）+ 旧面非空 → degraded 零
    动作不清面（空 face 重建清零旧面是红线）；首跑空面照常建。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert len(rows(rconn)) == 1
    before = [
        tuple(r)
        for r in rconn.execute("SELECT * FROM jc_srct_identity ORDER BY jc_match_id")
    ]
    store.bronze_path("jc", "sp_history").unlink()
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert rerun["mode"] == "degraded"
    assert "bronze" in str(rerun["degraded"])
    after = [
        tuple(r)
        for r in rconn.execute("SELECT * FROM jc_srct_identity ORDER BY jc_match_id")
    ]
    assert before == after  # 旧面原样保留
    # 首跑无 bronze（旧面空）= 诚实零行，不属 degraded
    fresh = make_research()
    first = ib.materialize_jc_srct_identity(
        fresh, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert first["mode"] == "build"
    assert rows(fresh) == []


@pytest.mark.parametrize("force", [False, True])
def test_universe_empty_keeps_old_face(
    tmp_path: Path, research_dump, force: bool
) -> None:
    """票 09：fixture_universe 读得出但为空 + 旧面非空 → degraded 零动作不清
    面（与 Bronze 护栏对称——空 universe 的全量重建会把真面整体刷成
    league_absent 挂因）；``force`` 不越过护栏（期末复算走 force=True）。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert row(rconn, "1001")["sid"] == "s1"
    before = research_dump(rconn)
    # 桥在、表在，全集却读成空（桥指向空库 / 银面刚被清）
    duck.execute("DELETE FROM fixture_universe")
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00", force=force
    )
    assert rerun == {
        "face_version": ib.FACE_VERSION,
        "mode": "degraded",
        "degraded": ib.DEGRADED_UNIVERSE_EMPTY,
        "built_at": "2026-11-16T00:00:00+00:00",
    }
    assert research_dump(rconn) == before  # 面原样保留，水位行也没动


def test_universe_empty_first_run_still_builds(tmp_path: Path) -> None:
    """对照：首跑（旧面空）遇全集读空照常建面、不降级（与 Bronze 护栏的首跑
    语义一致）——面如实体现为逐场 league_absent 挂因。"""
    duck = make_duck()  # 桥在，全集为空
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )
    assert report["mode"] == "build"
    assert "degraded" not in report
    got = row(rconn, "1001")
    assert (got["status"], got["cause"], got["sid"]) == (
        "miss",
        ib.CAUSE_LEAGUE_ABSENT,
        None,
    )


@pytest.mark.parametrize(
    ("shape", "reason"),
    [
        ("universe_empty", ib.DEGRADED_UNIVERSE_EMPTY),
        ("bronze_missing", ib.DEGRADED_BRONZE_MISSING),
        ("jc_face_empty", ib.DEGRADED_JC_FACE_EMPTY),
    ],
)
def test_first_run_rechecks_the_empty_old_face_under_the_write_lock(
    tmp_path: Path, interleaved_materialize, zero_jc_bronze, shape: str, reason: str
) -> None:
    """三轴审查 C：「首跑（旧面空）照常建面」的豁免在并发物化下有竞态。

    已提交的旧面为空时：A 读完健康输入、拿到写锁、写入非空面尚未提交；B 此刻判
    「旧面是否为空」读到的是已提交快照（WAL 读不见 A 未提交的行）→ 走首跑分支，
    而 B 的输入是空的；等 A 提交后 B 拿到写锁，DELETE 后重建——A 刚建好的真面被
    清（全集读空时换成全 miss 行，另两种形态清成零行），B 还返回 mode: build。
    修后「旧面为空」的复查挪进写事务：拿到写锁后旧面已非空即回滚、按 degraded
    返回；仍为空才按首跑建。三道护栏的读空形态各验一遍。"""
    t_a, t_b = "2026-11-15T00:00:00+00:00", "2026-11-15T00:30:00+00:00"
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path / "a")  # A 的输入：主场 + 全集，都健康
    store.ensure_tree()
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    duck_b, store_b = duck, store
    if shape == "universe_empty":
        duck_b = make_duck()  # 桥在、视图在，全集却读成空
    elif shape == "bronze_missing":
        store_b = CorpusStore(tmp_path / "b-no-bronze")  # Bronze 文件缺席
    else:  # jc_face_empty：Bronze 在位却读成空面
        store_b = CorpusStore(tmp_path / "b-empty-bronze")
        store_b.ensure_tree()
        zero_jc_bronze(store_b)
    from apps.backend.tests.conftest import seed_retired_archive_tables

    conn_a = db.connect_research(tmp_path / "research.db")
    seed_retired_archive_tables(
        conn_a,
        ("jc_srct_identity", "jc_srct_name_variants", "jc_srct_identity_state"),
    )
    conn_b = db.connect_research(tmp_path / "research.db")
    try:
        conn_a.execute("BEGIN IMMEDIATE")  # A 先拿到写锁
        built = ib.materialize_jc_srct_identity(conn_a, store, duck, now=t_a)
        assert (built["mode"], row(conn_a, "1001")["sid"]) == ("build", "s1")
        # 前提：非空面只在 A 的事务里——B 读到的仍是已提交的空面
        assert (
            conn_b.execute("SELECT count(*) FROM jc_srct_identity").fetchone()[0] == 0
        )

        report = interleaved_materialize(
            ib.materialize_jc_srct_identity,
            conn_a,
            conn_b,
            (store_b, duck_b),
            {"now": t_b},
        )

        assert report == {
            "face_version": ib.FACE_VERSION,
            "mode": "degraded",
            "degraded": reason,
            "built_at": t_b,
        }
        # A 刚建好的真面原样在；B 零写入（回滚前连 DELETE 都没执行），水位行没动
        assert [(r["jc_match_id"], r["sid"], r["status"]) for r in rows(conn_a)] == [
            ("1001", "s1", "linked")
        ]
        assert conn_b.total_changes == 0
        state = conn_a.execute(
            "SELECT last_run_at, last_build_at FROM jc_srct_identity_state WHERE id = 1"
        ).fetchone()
        assert (state["last_run_at"], state["last_build_at"]) == (t_a, t_a)
    finally:
        conn_a.close()
        conn_b.close()


def test_healthy_rebuild_never_consults_the_old_face(
    tmp_path: Path, face_has_rows_spy
) -> None:
    """对照：输入健康时护栏与首跑复查都不发生——「旧面是否为空」零次查询，更不
    多出写入（v1 的 JC 面护栏在 noop 之后才读 Bronze 的纪律也不动）。"""
    store, duck, rconn = _built_v1_face(tmp_path)
    calls = face_has_rows_spy()

    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00", force=True
    )

    assert report["mode"] == "build"
    assert calls == []


def test_first_run_on_an_empty_input_consults_the_old_face_twice(
    tmp_path: Path, face_has_rows_spy
) -> None:
    """对照：首跑（旧面空）遇全集读空——事务外判空一次、拿到写锁后复查一次，
    旧面仍为空才照常建面。"""
    duck = make_duck()  # 桥在，全集为空
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    calls = face_has_rows_spy()

    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )

    assert report["mode"] == "build"
    assert calls == ["jc_srct_identity"] * 2


def test_universe_without_hits_still_rebuilds(tmp_path: Path) -> None:
    """对照：护栏只认「读空」——全集非空时（哪怕本场零命中）照常全量重建、
    不降级，旧行按新输入如实改写。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert row(rconn, "1001")["sid"] == "s1"
    # 全集换血：本场不在了，只剩一场无关比赛（非空）
    duck.execute("DELETE FROM fixture_universe")
    seed_universe(duck, "s9", home="丙", away="丁", kickoff="2020-09-01 22:00:00")
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert rerun["mode"] == "build"
    assert "degraded" not in rerun
    got = row(rconn, "1001")
    assert (got["status"], got["sid"], got["cause"]) == (
        "miss",
        None,
        ib.CAUSE_LEAGUE_DAY_EMPTY,
    )


# ---------------------------------------------------------------------------
# 票 10：Bronze 在位却读成空面（第三道对称护栏）


#: Bronze 在位却读成空面的两种形态
_EMPTY_FACE_SHAPES = ["zero_bytes", "scope_only"]


def _make_bronze_read_empty(
    zero_jc_bronze, store: CorpusStore, empty_shape: str
) -> None:
    """把在位的 Bronze 弄成「读成空面」：``zero_bytes``=截成 0 字节（读出零行）；
    ``scope_only``=截断后只剩 scope 外的行（Bronze 有行，v1 面仍为空）。"""
    zero_jc_bronze(store)
    if empty_shape == "scope_only":
        seed_jc(
            store,
            "1009",
            home="壬",
            away="癸",
            league="日职",
            home_id=16,
            away_id=17,
            dates=["2020-08-15"],
        )


def _built_v1_face(
    tmp_path: Path,
) -> tuple[CorpusStore, duckdb.DuckDBPyConnection, sqlite3.Connection]:
    """一场真链的旧面（1001 甲 vs 乙 ↔ s1）：票 10 护栏测试的共同起点。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    assert row(rconn, "1001")["sid"] == "s1"
    return store, duck, rconn


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("empty_shape", _EMPTY_FACE_SHAPES)
def test_bronze_empty_face_keeps_old_face(
    tmp_path: Path, research_dump, zero_jc_bronze, force: bool, empty_shape: str
) -> None:
    """票 10：Bronze 文件在位却读成空面 + 旧面非空 → degraded 零动作不清面。

    既有 Bronze 护栏只认锚空串（文件缺席）；0 字节文件的锚 "0:mtime" 是非空
    串，护栏不触发，照常重建会把旧面清成零行、mode 仍是 build。``force`` 不
    越过护栏。「面空」看**读出的面**：Bronze 有行但全在 scope 外同样算（这种
    重建一样把旧面清成零行）。"""
    store, duck, rconn = _built_v1_face(tmp_path)
    before = research_dump(rconn)
    _make_bronze_read_empty(zero_jc_bronze, store, empty_shape)
    assert store.bronze_anchor("jc", "sp_history")  # 锚非空串：既有 Bronze 护栏不触发
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00", force=force
    )
    assert rerun == {
        "face_version": ib.FACE_VERSION,
        "mode": "degraded",
        "degraded": ib.DEGRADED_JC_FACE_EMPTY,
        "built_at": "2026-11-16T00:00:00+00:00",
    }
    assert research_dump(rconn) == before  # 面原样保留，水位行也没动


@pytest.mark.parametrize("empty_shape", _EMPTY_FACE_SHAPES)
def test_bronze_empty_face_first_run_still_builds(
    tmp_path: Path, zero_jc_bronze, empty_shape: str
) -> None:
    """对照：首跑（旧面空）遇 Bronze 读成空面照常建空面、不降级（与另两道
    护栏的首跑语义一致）——面如实为零行，报告按实计入 Bronze 行数。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    store.ensure_tree()
    _make_bronze_read_empty(zero_jc_bronze, store, empty_shape)
    rconn = make_research()
    report = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-15T00:00:00+00:00"
    )
    assert report["mode"] == "build"
    assert "degraded" not in report
    assert rows(rconn) == []
    out_of_scope = 1 if empty_shape == "scope_only" else 0
    assert report["jc_rows"] == {
        "bronze_matches": out_of_scope,
        "in_scope": 0,
        "out_of_scope": out_of_scope,
        "skipped": 0,
    }


def test_bronze_nonempty_face_still_rebuilds(tmp_path: Path, zero_jc_bronze) -> None:
    """对照：护栏只认「面空」——Bronze 在位且读出的面非空时，旧面非空也照常
    全量重建、不降级，旧行按新输入如实改写。"""
    store, duck, rconn = _built_v1_face(tmp_path)
    # Bronze 换血：旧场不在了，只剩一场新的（面非空）
    seed_universe(duck, "s6", home="戊", away="己", kickoff="2020-08-20 22:00:00")
    zero_jc_bronze(store)
    seed_jc(
        store,
        "1006",
        home="戊",
        away="己",
        league="英超",
        home_id=14,
        away_id=15,
        dates=["2020-08-20"],
    )
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert rerun["mode"] == "build"
    assert "degraded" not in rerun
    got = rows(rconn)
    assert [r["jc_match_id"] for r in got] == ["1006"]  # 旧行如实让位
    assert (got[0]["sid"], got[0]["built_at"]) == (
        "s6",
        "2026-11-16T00:00:00+00:00",  # 真重建，不是 noop
    )


def test_bronze_empty_face_recovers_when_bronze_returns(
    tmp_path: Path, research_dump, zero_jc_bronze
) -> None:
    """护栏不冻结：空读被拦后库没动，Bronze 恢复可入面的行，下一拍照常重建
    （不是 noop，也不是继续降级）。"""
    store, duck, rconn = _built_v1_face(tmp_path)
    before = research_dump(rconn)
    seed_universe(duck, "s6", home="戊", away="己", kickoff="2020-08-20 22:00:00")
    zero_jc_bronze(store)
    blocked = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert blocked["mode"] == "degraded"
    assert research_dump(rconn) == before
    seed_jc(
        store,
        "1006",
        home="戊",
        away="己",
        league="英超",
        home_id=14,
        away_id=15,
        dates=["2020-08-20"],
    )
    recovered = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-17T00:00:00+00:00"
    )
    assert recovered["mode"] == "build"
    assert "degraded" not in recovered
    assert [(r["jc_match_id"], r["sid"], r["built_at"]) for r in rows(rconn)] == [
        ("1006", "s6", "2026-11-17T00:00:00+00:00")
    ]


@pytest.mark.parametrize(
    ("bronze_state", "reason"),
    [
        ("missing", ib.DEGRADED_BRONZE_MISSING),
        ("zero_bytes", ib.DEGRADED_UNIVERSE_EMPTY),
    ],
)
def test_guard_reason_priority(
    tmp_path: Path, research_dump, zero_jc_bronze, bronze_state: str, reason: str
) -> None:
    """三道护栏同时成立时只报最靠前的那条原因（与 docstring 一致）：Bronze 锚
    → 全集 → JC 面内容。v1 的 JC 面在全集护栏**之后**才读（读取排在指纹 noop
    之后，noop 路径不为护栏多读一遍 Bronze），所以锚在位时全集读空先报。"""
    store, duck, rconn = _built_v1_face(tmp_path)
    before = research_dump(rconn)
    if bronze_state == "missing":
        store.bronze_path("jc", "sp_history").unlink()
    else:
        zero_jc_bronze(store)
    duck.execute("DELETE FROM fixture_universe")  # 全集也读空
    rerun = ib.materialize_jc_srct_identity(
        rconn, store, duck, now="2026-11-16T00:00:00+00:00"
    )
    assert rerun["mode"] == "degraded"
    assert rerun["degraded"] == reason
    assert research_dump(rconn) == before


def test_determinism_byte_identical(tmp_path: Path) -> None:
    """同输入重跑逐字节一致：两个独立研究库、钉死 now，全列 dump 相等。"""

    def build(root: Path) -> list[tuple]:
        duck = make_duck()
        seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
        seed_universe(duck, "s2", home="丙", away="丁", kickoff="2020-08-18 22:00:00")
        store = CorpusStore(root)
        seed_jc(
            store,
            "1001",
            home="甲",
            away="乙",
            league="英超",
            home_id=10,
            away_id=11,
            dates=["2020-08-15"],
        )
        seed_jc(
            store,
            "1002",
            home="丙",
            away="丁",
            league="英超",
            home_id=12,
            away_id=13,
            dates=["2020-08-15"],
            score="0:0",
        )
        rconn = make_research()
        ib.materialize_jc_srct_identity(
            rconn, store, duck, now="2026-11-15T00:00:00+00:00"
        )
        dump = [
            tuple(r)
            for r in rconn.execute(
                "SELECT * FROM jc_srct_identity ORDER BY jc_match_id"
            )
        ]
        dump += [
            tuple(r)
            for r in rconn.execute(
                "SELECT * FROM jc_srct_name_variants"
                " ORDER BY jc_team_id, jc_name, srct_name"
            )
        ]
        return dump

    assert build(tmp_path / "a") == build(tmp_path / "b")


# ---------------------------------------------------------------------------
# 对齐率账（按季覆盖率 + tier1 占比 + 挂因/多认领审计）


def test_account_per_season_tiers_and_causes(tmp_path: Path) -> None:
    duck = make_duck()
    seed_universe(
        duck,
        "a1",
        home="甲",
        away="乙",
        kickoff="2020-08-15 22:00:00",
        season="2020-21",
    )
    seed_universe(
        duck,
        "a2",
        home="丙",
        away="丁",
        kickoff="2020-08-18 22:00:00",
        season="2020-21",
    )
    seed_universe(
        duck,
        "a3",
        home="戊",
        away="己",
        kickoff="2016-09-20 21:00:00",
        season="2016-17",
    )
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )  # tier1
    seed_jc(
        store,
        "1002",
        home="丙",
        away="丁",
        league="英超",
        home_id=12,
        away_id=13,
        dates=["2020-08-15"],
    )  # tier2 窗口
    seed_jc(
        store,
        "1003",
        home="新军",
        away="客军",
        league="英超",
        home_id=14,
        away_id=15,
        dates=["2016-09-19"],
    )  # miss（双侧无锚）
    seed_jc(
        store,
        "1004",
        home="辛",
        away="壬",
        league="日职",
        home_id=16,
        away_id=17,
        dates=["2020-08-15"],
    )  # scope 外
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    account = ib.alignment_account(rconn)
    assert account["face_version"] == ib.FACE_VERSION
    assert account["total"] == 3
    assert account["linked"] == 2
    assert account["ambiguous"] == 0
    assert account["miss"] == 1
    assert account["aligned_rate"] == round(2 / 3, 4)
    seasons = account["per_season"]
    assert seasons["2020-21"]["total"] == 2
    assert seasons["2020-21"]["linked"] == 2
    assert seasons["2020-21"]["tier1_share"] == 0.5
    assert seasons["2020-21"]["tiers"] == {
        "tier1": 1,
        "tier2": 1,
        "tier3": 0,
        "tier4": 0,
    }
    assert seasons["2016-17"]["total"] == 1
    assert seasons["2016-17"]["linked"] == 0
    assert account["causes"] == {"name_unresolved": 1}
    assert account["per_league"]["英超"]["total"] == 3
    assert account["sids_multi_claimed"] == 0


def test_account_flags_multi_claimed_sid(tmp_path: Path) -> None:
    """JC 重售/改期双挂同一源T 场：合法保留双链，账面计数可见。"""
    duck = make_duck()
    seed_universe(duck, "s1", home="甲", away="乙", kickoff="2020-08-15 22:00:00")
    store = CorpusStore(tmp_path)
    seed_jc(
        store,
        "1001",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    seed_jc(
        store,
        "1002",
        home="甲",
        away="乙",
        league="英超",
        home_id=10,
        away_id=11,
        dates=["2020-08-15"],
    )
    rconn = make_research()
    ib.materialize_jc_srct_identity(rconn, store, duck, now="2026-11-15T00:00:00+00:00")
    account = ib.alignment_account(rconn)
    assert account["linked"] == 2
    assert account["sids_multi_claimed"] == 1


def test_account_empty_face_is_pending_not_pass(tmp_path: Path) -> None:
    """面空 = 从未跑过（sync_pending 诚实计数，不伪装通过）。"""
    rconn = make_research()
    account = ib.alignment_account(rconn)
    assert account["sync_pending"] is True
    assert account["total"] == 0
