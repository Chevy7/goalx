"""v9 身份面：中立场反向探针、兜底开球纪元门、高风险普查与裁决队列族。

合成数据复刻真树已证错链的三方关系（spec 票 02；队名合成，形态保真）：
杯赛官方 ID（主客顺序与源T 中立场行互倒、与同对阵的联赛场同比分）经
反向探针链到决赛 sid，联赛场保留给它自己的官方 ID。脚手架同
test_jc_srct_catalog（跨文件导入在该 pytest 配置下不可用，本地复制）。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pytest

from goalx_backend import db
from goalx_backend.data import identity_repair
from goalx_backend.data import jc_srct_identity as ib
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.jc_hhad_features import (
    build_jc_hhad_face_full,
    load_bridge_claims,
)

BEIJING = ZoneInfo("Asia/Shanghai")

# ---------------------------------------------------------------------------
# 脚手架（test_jc_srct_catalog 同款）


def create_catalog_table(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE day_catalog (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR, first_day VARCHAR, appearances INTEGER
        )
        """
    )


def make_duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    create_catalog_table(con)
    return con


def seed_catalog(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    *,
    home: str,
    away: str,
    kickoff: str,
    league: str,
    home_goals: int | None = 2,
    away_goals: int | None = 1,
    day: str | None = None,
) -> None:
    resolved_day = day or kickoff[:10]
    con.execute(
        "INSERT INTO day_catalog VALUES (?, ?, ?, ?, ?, ?, ?, 'league', ?, ?, 1)",
        [
            sid,
            league,
            kickoff,
            home,
            away,
            home_goals,
            away_goals,
            resolved_day,
            resolved_day,
        ],
    )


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
    settled: bool = True,
) -> None:
    store.append_bronze(
        "jc",
        "sp_history",
        [
            {
                "provider": "jc",
                "dataset": "sp_history",
                "sid": match_id,
                "fetched_at": "2026-11-21T00:00:00+00:00",
                "parser_version": "jc_sp_v1",
                "raw_sha": "",
                "payload": {
                    "isCancel": 0,
                    "oddsHistory": {
                        "matchId": int(match_id),
                        "homeTeamAllName": home,
                        "awayTeamAllName": away,
                        "homeTeamId": home_id,
                        "awayTeamId": away_id,
                        "leagueAbbName": league,
                        "hadList": [
                            {"updateDate": d, "updateTime": "12:00:00"} for d in dates
                        ],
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


def build(
    store: CorpusStore, duck_con: duckdb.DuckDBPyConnection, **kwargs: Any
) -> tuple[dict[str, Any], sqlite3.Connection]:
    rconn = db.connect_research(":memory:")
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con, **kwargs)
    return report, rconn


def v2row(conn: sqlite3.Connection, match_id: str) -> sqlite3.Row:
    got = conn.execute(
        "SELECT * FROM jc_srct_catalog WHERE jc_match_id = ?", (match_id,)
    ).fetchone()
    assert got is not None
    return got


def meta_of(conn: sqlite3.Connection, match_id: str) -> dict[str, Any]:
    meta: dict[str, Any] = json.loads(str(v2row(conn, match_id)["meta"]))
    return meta


def claimants(conn: sqlite3.Connection, sid: str) -> list[str]:
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT jc_match_id FROM jc_srct_catalog"
            " WHERE sid = ? AND status = 'linked'",
            (sid,),
        )
    ]


def beijing_ms(stamp: str) -> int:
    return int(datetime.fromisoformat(stamp).replace(tzinfo=BEIJING).timestamp() * 1000)


def _universe(
    sid: str, home: str, away: str, day: str, league: str
) -> ib.UniverseMatch:
    return ib.UniverseMatch(
        sid=sid,
        league=league,
        home=home,
        away=away,
        season="2017-18",
        kickoff_day=day,
        home_goals=None,
        away_goals=None,
    )


def _jc_match(home: str, away: str, *, league: str = "英超") -> ib.JcMatch:
    return ib.JcMatch(
        match_id="1",
        league_jc=league,
        league_targets=ib.league_targets(league),
        home=home,
        away=away,
        home_team_id=1,
        away_team_id=2,
        last_change="2018-02-26",
        season="2017-18",
        score="0:3",
        is_cancel=0,
    )


# ---------------------------------------------------------------------------
# 三方关系复刻：杯赛 104510 / 联赛 104609 / 中立场决赛 1496259

#: 真树三方的合成队名（兵工厂=阿森纳、蓝月亮=曼彻斯特城）
CUP_ID, CUP_FINAL_SID = "104510", "1496259"
LEAGUE_ID, LEAGUE_SID = "104609", "1395350"


def _seed_trio(tmp_path: Path, *, cup_score: str = "0:3") -> tuple[CorpusStore, Any]:
    """决赛在轻量赛程（业务日=前一晚、北京凌晨开球）；联赛场 4 天后、同比分。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        LEAGUE_SID,
        home="兵工厂",
        away="蓝月亮",
        kickoff="2018-03-02 03:45:00",
        league="英超",
        home_goals=0,
        away_goals=3,
    )
    seed_catalog(
        duck_con,
        CUP_FINAL_SID,
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff="2018-02-26 00:30:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
        day="2018-02-25",
    )
    seed_jc(
        store,
        CUP_ID,
        home="兵工厂",
        away="蓝月亮",
        league="英联赛杯",
        home_id=1,
        away_id=2,
        dates=["2018-02-26"],
        score=cup_score,
    )
    seed_jc(
        store,
        LEAGUE_ID,
        home="兵工厂",
        away="蓝月亮",
        league="英超",
        home_id=1,
        away_id=2,
        dates=["2018-03-01"],
        score="0:3",
    )
    return store, duck_con


def test_trio_cup_id_links_to_neutral_final_league_keeps_own_sid(
    tmp_path: Path,
) -> None:
    """反向探针把杯赛 ID 链到中立场 sid（日拍、strict=1、换向旗）；联赛 ID
    仍链原 sid 且 strict=1；杯赛 ID 不再认领联赛 sid；反向链不收获别名。"""
    store, duck_con = _seed_trio(tmp_path)
    report, rconn = build(store, duck_con)
    assert report["face_version"] == "jc_srct_catalog_v10"
    cup = v2row(rconn, CUP_ID)
    assert (cup["status"], cup["sid"], cup["method"], cup["tier"]) == (
        "linked",
        CUP_FINAL_SID,
        "name_day",
        "tier1",
    )
    assert (cup["score_check"], cup["strict"]) == ("ok", 1)  # 0:3 对 3–0 换向相符
    assert (cup["home_srct"], cup["away_srct"], cup["kickoff_date"]) == (
        "蓝月亮(中)",
        "兵工厂",
        "2018-02-26",
    )
    cup_meta = meta_of(rconn, CUP_ID)
    assert (cup_meta["reversed_neutral"], cup_meta["orientation_swap"]) == (True, True)
    assert "league_free" not in cup_meta
    league = v2row(rconn, LEAGUE_ID)
    assert (league["sid"], league["method"], league["strict"]) == (
        LEAGUE_SID,
        "name_window",
        1,
    )
    assert "reversed_neutral" not in meta_of(rconn, LEAGUE_ID)
    assert claimants(rconn, LEAGUE_SID) == [LEAGUE_ID]  # 杯赛 ID 不再认领联赛 sid
    # 反向链不收获别名：兵工厂 不得被记成 蓝月亮(中) 的名变体
    assert (
        rconn.execute("SELECT count(*) FROM jc_srct_catalog_variants").fetchone()[0]
        == 0
    )
    assert report["sids_multi_claimed"] == 0
    rconn.close()


def test_trio_gold_face_keeps_league_price_and_admits_final(tmp_path: Path) -> None:
    """修复回归（Gold 桥端到端）：1395350 保留 104609 的本场价；决赛 sid 只在
    轻量赛程，经开球回退入面，104510 的盘口按换向归一到 sid 方向。"""
    store, duck_con = _seed_trio(tmp_path)
    bridge = tmp_path / "research.db"
    rconn = db.connect_research(bridge)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    rconn.close()

    links, swapped, weak, _audit = load_bridge_claims(bridge)
    assert links == {CUP_ID: CUP_FINAL_SID, LEAGUE_ID: LEAGUE_SID}
    assert swapped == {CUP_ID}
    assert weak == frozenset()  # 两条都是联赛门内强认领

    events = make_event_duck()
    # 联赛场只在深度赛程；决赛只在轻量赛程（开球回退的用武之地）
    events.execute(
        "INSERT INTO fixture_universe VALUES (?, '英超', '2017-18', 'a', 'b',"
        " TIMESTAMP '2018-03-02 03:45:00')",
        [LEAGUE_SID],
    )
    seed_catalog(
        events,
        CUP_FINAL_SID,
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff="2018-02-26 00:30:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
        day="2018-02-25",
    )
    seed_tick(events, LEAGUE_ID, "2018-03-01 20:00:00", 2.50, 3.10, 2.80, -1)
    seed_tick(events, CUP_ID, "2018-02-26 00:20:00", 4.05, 3.40, 1.70, -1)

    face, mid_of_sid, audit = build_jc_hhad_face_full(events, bridge)

    assert set(face) == {LEAGUE_SID, CUP_FINAL_SID}
    assert mid_of_sid == {CUP_FINAL_SID: CUP_ID, LEAGUE_SID: LEAGUE_ID}
    assert (audit["kickoff_absent"], audit["orientation_flips"]) == (0, 1)
    # 联赛场：104609 自己的末笔，原售向不动
    assert face[LEAGUE_SID].line == -1.0
    assert face[LEAGUE_SID].as_of_ms == beijing_ms("2018-03-01 20:00:00")
    # 决赛：104510 的盘口换向归一（让球符号翻正、H/A 互换），PIT 时戳不变
    final = face[CUP_FINAL_SID]
    denom = 1 / 4.05 + 1 / 3.40 + 1 / 1.70
    assert final.line == 1.0
    assert final.as_of_ms == beijing_ms("2018-02-26 00:20:00")
    assert final.qh == pytest.approx((1 / 1.70) / denom)
    assert final.qa == pytest.approx((1 / 4.05) / denom)
    assert final.qd == pytest.approx((1 / 3.40) / denom)


def make_event_duck() -> duckdb.DuckDBPyConnection:
    """HHAD 面的 duck 夹具：fixture_universe + day_catalog + jc_sp_change_event。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, league VARCHAR, season VARCHAR,"
        " home VARCHAR, away VARCHAR, kickoff TIMESTAMP)"
    )
    con.execute(
        """
        CREATE TABLE day_catalog (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR, first_day VARCHAR, appearances INTEGER
        )
        """
    )
    con.execute(
        """
        CREATE TABLE jc_sp_change_event (
            match_id VARCHAR, playtype VARCHAR, outcome VARCHAR, goal_line DOUBLE,
            published_at TIMESTAMP WITH TIME ZONE, observed_at TIMESTAMP WITH TIME ZONE,
            source_order INTEGER, odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
            sp DOUBLE, kickoff TIMESTAMP WITH TIME ZONE, league VARCHAR)
        """
    )
    return con


def seed_tick(
    con: duckdb.DuckDBPyConnection,
    mid: str,
    stamp: str,
    odds_h: float,
    odds_d: float,
    odds_a: float,
    line: float,
) -> None:
    """一笔 hhad 事件（published_at=北京墙钟，转成带时区的时间戳）。"""
    con.execute(
        "INSERT INTO jc_sp_change_event VALUES"
        " (?, 'hhad', NULL, ?, ?, NULL, 0, ?, ?, ?, NULL, NULL, '英超')",
        [
            mid,
            line,
            datetime.fromisoformat(stamp).replace(tzinfo=BEIJING),
            odds_h,
            odds_d,
            odds_a,
        ],
    )


# ---------------------------------------------------------------------------
# 反向探针的门槛


def test_index_registers_neutral_key_without_changing_forward_lookup() -> None:
    """中立场行另登记去标记键：前向 pair_hits/pair_hits_exact 语义不变，只有
    pair_hits_reversed 读得到；别名展开同构（客名组配主位）。"""
    index = ib.UniverseIndex.build(
        iter(
            [
                _universe("s-neutral", "蓝月亮(中)", "兵工厂", "2018-02-26", "英联杯"),
                _universe("s-plain", "北队", "南队", "2018-02-26", "瑞典超"),
                _universe("s-swapped", "南队", "北队", "2018-02-27", "瑞典超"),
                _universe("s-alias", "蓝月亮(中)", "兵工厂A", "2018-02-26", "英联杯"),
            ]
        )
    )
    day = ("2018-02-26",)
    assert index.pair_hits("蓝月亮", "兵工厂", day) == []  # 前向不见去标记键
    assert index.pair_hits_exact("蓝月亮", "兵工厂", day) == []
    assert index.pair_hits("蓝月亮(中)", "兵工厂", day) == ["s-neutral"]
    assert index.pair_hits_reversed("兵工厂", "蓝月亮", day) == ["s-neutral"]
    # 普通互倒行走原键
    assert index.pair_hits_reversed("北队", "南队", ("2018-02-27",)) == ["s-swapped"]
    # 别名展开：JC 客名 蓝月亮 的别名配主位、主名 兵工厂 的别名配客位
    index.aliases = {"蓝月亮": set(), "兵工厂": {"兵工厂A"}}
    assert index.pair_hits_reversed("兵工厂", "蓝月亮", day) == ["s-neutral", "s-alias"]
    # 只有带「(中)」的行登记去标记键
    assert index.by_neutral_pair_day == {
        ("蓝月亮", "兵工厂", "2018-02-26"): ["s-neutral"],
        ("蓝月亮", "兵工厂A", "2018-02-26"): ["s-alias"],
    }


def test_reversed_probe_requires_league_gate(tmp_path: Path) -> None:
    """反向命中但联赛不在词表 → 不链（落回原分支=miss）；兜底分支不得产生
    反向链。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 词表内联赛当天另有一场（词表层非空，挂因落 name_unresolved 而非 league_absent）
    seed_catalog(
        duck_con,
        "930002",
        home="丙队",
        away="丁队",
        kickoff="2018-02-26 20:00:00",
        league="英联杯",
    )
    # 互倒行登记在词表外赛事
    seed_catalog(
        duck_con,
        "930001",
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff="2018-02-26 00:30:00",
        league="英格兰联赛杯",
        home_goals=3,
        away_goals=0,
    )
    seed_jc(
        store,
        "920001",
        home="兵工厂",
        away="蓝月亮",
        league="英联赛杯",
        home_id=1,
        away_id=2,
        dates=["2018-02-26"],
        score="0:3",
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "920001")
    assert (row["status"], row["sid"], row["cause"]) == (
        "miss",
        None,
        ib.CAUSE_NAME_UNRESOLVED,
    )
    assert "reversed_neutral" not in meta_of(rconn, "920001")
    rconn.close()


def test_reversed_link_without_score_corroboration_stays_candidate(
    tmp_path: Path,
) -> None:
    """反向链比分对不上（方向归一后仍分歧）→ linked 但 strict=0。"""
    store, duck_con = _seed_trio(tmp_path, cup_score="1:0")
    _report, rconn = build(store, duck_con)
    cup = v2row(rconn, CUP_ID)
    assert (cup["status"], cup["sid"]) == ("linked", CUP_FINAL_SID)
    assert (cup["score_check"], cup["strict"]) == ("mismatch", 0)
    assert meta_of(rconn, CUP_ID)["orientation_swap"] is True
    rconn.close()


def test_reversed_probe_needs_a_unique_league_scoped_hit(tmp_path: Path) -> None:
    """互倒命中在词表内有两个（同对阵同日重复登记）→ 探针不裁决、不链。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "981001",
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff="2018-02-26 00:30:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
    )
    seed_catalog(
        duck_con,
        "981002",
        home="蓝月亮",
        away="兵工厂",
        kickoff="2018-02-26 20:00:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
    )
    seed_jc(
        store,
        "980001",
        home="兵工厂",
        away="蓝月亮",
        league="英联赛杯",
        home_id=1,
        away_id=2,
        dates=["2018-02-26"],
        score="0:3",
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "980001")
    assert (row["status"], row["sid"]) == ("miss", None)
    assert "reversed_neutral" not in meta_of(rconn, "980001")
    rconn.close()


def test_withdraw_strips_reversed_markers(tmp_path: Path) -> None:
    """撤链后的 miss 行不得再带着反向探针/换向的结论。"""
    store, duck_con = _seed_trio(tmp_path)
    _report, rconn = build(store, duck_con)
    assert meta_of(rconn, CUP_ID)["reversed_neutral"] is True
    ib.record_adjudication(
        rconn,
        subject=CUP_ID,
        kind=ib.KIND_CATALOG_LINK,
        decision="withdraw",
        reason="复核撤链",
        evidence_ref="t",
        decided_by="t",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, CUP_ID)
    assert (row["status"], row["sid"], row["cause"]) == (
        "miss",
        None,
        "adjudication_withdrawn",
    )
    assert not {"reversed_neutral", "orientation_swap"} & set(meta_of(rconn, CUP_ID))
    rconn.close()


@pytest.mark.parametrize(("offset", "expected"), [(1, "linked"), (3, "miss")])
def test_reversed_probe_only_trusts_the_normal_epoch(
    tmp_path: Path, offset: int, expected: str
) -> None:
    """探针的位移上限（与兜底同一口径）：互倒行开球在末次变价次日 → 窗拍
    链上；隔 3 天的互倒行（两回合制次回合的形态）不在探针内——不链。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "940001",
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff=f"2018-03-{10 + offset} 00:30:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
    )
    seed_jc(
        store,
        "950001",
        home="兵工厂",
        away="蓝月亮",
        league="英联赛杯",
        home_id=1,
        away_id=2,
        dates=["2018-03-10"],
        score="0:3",
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "950001")
    assert (row["status"], row["method"]) == (
        expected,
        "name_window" if expected == "linked" else None,
    )
    assert (row["sid"] == "940001") is (expected == "linked")
    rconn.close()


def test_plain_reversed_listing_links_with_swap(tmp_path: Path) -> None:
    """不带「(中)」的互倒登记同样走探针（同对阵同日只有一场比赛），链带
    换向旗——此前这类行只能靠人工强制链。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "960001",
        home="乙队",
        away="甲队",
        kickoff="2018-02-26 20:00:00",
        league="瑞典超",
        home_goals=0,
        away_goals=1,
    )
    seed_jc(
        store,
        "970001",
        home="甲队",
        away="乙队",
        league="瑞超",
        home_id=91,
        away_id=92,
        dates=["2018-02-26"],
        score="1:0",
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "970001")
    assert (row["status"], row["sid"], row["method"]) == (
        "linked",
        "960001",
        "name_day",
    )
    assert (row["score_check"], row["strict"]) == ("ok", 1)
    meta = meta_of(rconn, "970001")
    assert (meta["reversed_neutral"], meta["orientation_swap"]) == (True, True)
    assert (
        rconn.execute("SELECT count(*) FROM jc_srct_catalog_variants").fetchone()[0]
        == 0
    )
    rconn.close()


def test_orientation_folds_neutral_marker_and_alias() -> None:
    """方向判定前双侧名字过站内规范化：「主队(中)」剥标记后与 JC 名对上。"""
    match = _jc_match("兵工厂", "蓝月亮", league="英联赛杯")
    marked = _universe("s", "蓝月亮(中)", "兵工厂", "2018-02-26", "英联杯")
    assert ib.orientation_of(match, marked, {}) == ib.ORIENTATION_REVERSED
    same_side = _universe("s2", "兵工厂(中)", "蓝月亮", "2018-02-26", "英联杯")
    assert ib.orientation_of(match, same_side, {}) == ib.ORIENTATION_SAME
    # 竞彩名自己带标记、源T 行不带：同样判为互倒
    jc_marked = _jc_match("兵工厂(中)", "蓝月亮", league="英联赛杯")
    plain_swapped = _universe("s3", "蓝月亮", "兵工厂", "2018-02-26", "英联杯")
    assert ib.orientation_of(jc_marked, plain_swapped, {}) == ib.ORIENTATION_REVERSED
    # 受控别名（莱切斯特城=莱斯特城）同样参与身份比较
    aliased = _jc_match("莱切斯特城", "蓝月亮")
    canonical = _universe("s4", "莱斯特城", "蓝月亮", "2018-02-26", "英超")
    assert ib.orientation_of(aliased, canonical, {}) == ib.ORIENTATION_SAME
    unknown = _universe("s5", "丙队", "丁队", "2018-02-26", "英超")
    assert ib.orientation_of(match, unknown, {}) == ib.ORIENTATION_UNKNOWN


# ---------------------------------------------------------------------------
# 竞彩官方终态读口


def test_official_finals_only_trust_published_results(tmp_path: Path) -> None:
    """官方终态：已开奖的数字比分给比分；未开奖的数字比分是赛中截面。

    赛中截面不给比分也不算无效；无效/取消给 void；同场多行后行胜出。
    """
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()

    def row(match_id: str, **payload: object) -> dict[str, object]:
        return {
            "provider": ib.JC_PROVIDER,
            "dataset": ib.JC_SP_DATASET,
            "sid": match_id,
            "fetched_at": "2026-11-01T00:00:00+00:00",
            "parser_version": "jc_v1",
            "raw_sha": "x",
            "payload": payload,
        }

    settled = [{"combination": "3"}]
    store.append_bronze(
        ib.JC_PROVIDER,
        ib.JC_SP_DATASET,
        [
            row("1", sectionsNo999="2:1", matchResultList=settled),
            row("2", sectionsNo999="0:0", matchResultList=[]),
            row("3", sectionsNo999="无效场次", matchResultList=[]),
            row("4", sectionsNo999="1:0", isCancel=1, matchResultList=settled),
            row("5", sectionsNo999="0:0", matchResultList=[]),
            row("5", sectionsNo999="3:2", matchResultList=settled),
        ],
    )
    finals = ib.official_finals(store)
    assert finals["1"] == ib.OfficialFinal("1", 2, 1, False, True, "2:1")
    # 未开奖的数字比分=赛中截面：不是无效场，只是没有可结算的终场比分
    assert finals["2"] == ib.OfficialFinal("2", None, None, False, False, "0:0")
    assert finals["3"] == ib.OfficialFinal("3", None, None, True, False, "无效场次")
    assert finals["4"] == ib.OfficialFinal("4", 1, 0, True, True, "1:0")
    assert finals["5"] == ib.OfficialFinal("5", 3, 2, False, True, "3:2")
    store.close()


# ---------------------------------------------------------------------------
# 兜底的开球纪元门


def _seed_league_free(
    tmp_path: Path,
    drift: int,
    *,
    league: str = "欧洲杯",
    jc_league: str = "欧预赛",
    last_change: date = date(2017, 4, 10),
) -> Any:
    """JC 一场，源T 把它登记在词表外赛事，开球在末次变价 drift 天后。

    缺省是登记表内的对（欧预赛↔欧洲杯，v10）：词表外**且**表外的对不再落链
    （见 test_jc_srct_cross_label），纪元门 ≤1 天照旧落链的分支要靠表内的对演示。
    """
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    kickoff = (last_change + timedelta(days=drift)).isoformat()
    seed_catalog(
        duck_con,
        "920001",
        home="北队",
        away="南队",
        kickoff=f"{kickoff} 19:00:00",
        league=league,
    )
    seed_jc(
        store,
        "910001",
        home="北队",
        away="南队",
        league=jc_league,
        home_id=1,
        away_id=2,
        dates=[last_change.isoformat()],
        score="2:1",
    )
    return duck_con, store, kickoff


def test_league_free_gate_blocks_cross_season_candidate(tmp_path: Path) -> None:
    """开球纪元门含赛季（8 月界）：末次变价 7-31（16/17 季）、开球 8-1（17/18 季）
    ——漂移只 1 天也对不上，不落链。"""
    duck_con, store, _kickoff = _seed_league_free(
        tmp_path, 1, last_change=date(2017, 7, 31)
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "910001")
    assert (row["status"], row["sid"], row["cause"]) == (
        "ambiguous",
        None,
        ib.CAUSE_LEAGUE_FREE_EPOCH_CONFLICT,
    )


@pytest.mark.parametrize(
    ("drift", "expected"),
    [(0, "linked"), (1, "linked"), (2, "ambiguous"), (4, "ambiguous")],
)
def test_league_free_epoch_gate(tmp_path: Path, drift: int, expected: str) -> None:
    """兜底的开球纪元门：候选开球日距末次变价 ≤1 天照旧落链（登记表内的对，
    v10）；>1 天不落链——ambiguous + league_free_epoch_conflict + 候选 sid，
    不携带目标侧事实（开球/比分/方法）。"""
    duck_con, store, kickoff = _seed_league_free(tmp_path, drift)
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "910001")
    meta = meta_of(rconn, "910001")
    if expected == "linked":
        assert (row["status"], row["sid"], row["score_check"], row["strict"]) == (
            "linked",
            "920001",
            "ok",
            1,
        )
        assert meta["league_free"] is True
        assert row["method"] == ("name_day" if drift == 0 else "name_window")
    else:
        assert (row["status"], row["sid"], row["cause"]) == (
            "ambiguous",
            None,
            ib.CAUSE_LEAGUE_FREE_EPOCH_CONFLICT,
        )
        assert (row["kickoff_date"], row["score_check"], row["strict"]) == (
            None,
            None,
            None,
        )
        assert (row["method"], row["tier"], row["home_srct"]) == (None, None, None)
        assert meta["candidates"] == ["920001"]
        assert meta["epoch_conflict"] == [
            {
                "sid": "920001",
                "league_srct": "欧洲杯",
                "kickoff_date": kickoff,
                "drift_days": drift,
            }
        ]
        assert "league_free" not in meta
    rconn.close()


def test_epoch_gate_leaves_in_league_window_links_alone(tmp_path: Path) -> None:
    """纪元门只管跨赛事兜底：联赛门内的窗内位移（到 7 天）照旧 tier2 strict=1。"""
    duck_con, store, _kickoff = _seed_league_free(
        tmp_path, 4, jc_league="瑞超", league="瑞典超"
    )
    _report, rconn = build(store, duck_con)
    row = v2row(rconn, "910001")
    assert (row["status"], row["sid"], row["method"], row["tier"], row["strict"]) == (
        "linked",
        "920001",
        "name_window",
        "tier2",
        1,
    )
    assert "league_free" not in meta_of(rconn, "910001")
    rconn.close()


# ---------------------------------------------------------------------------
# 裁决队列族与日账门


def test_league_free_epoch_review_family(tmp_path: Path) -> None:
    """进新裁决族（只读、列出候选 sid 与位移证据）；别族裁决不摘，链裁决
    摘（各族共解）；force_link 后行成为 linked，族自然清空。"""
    duck_con, store, kickoff = _seed_league_free(tmp_path, 2)
    _report, rconn = build(store, duck_con)
    queue = identity_repair.adjudication_queue(rconn)
    assert queue["league_free_epoch_review"] == [
        {
            "subject": "910001",
            "league_jc": "欧预赛",
            "last_change_date": "2017-04-10",
            "candidates": [
                {
                    "sid": "920001",
                    "league_srct": "欧洲杯",
                    "kickoff_date": kickoff,
                    "drift_days": 2,
                }
            ],
            "evidence": identity_repair._LEAGUE_FREE_EPOCH_EVIDENCE,
        }
    ]

    ib.record_adjudication(  # 别族裁决：不摘
        rconn,
        subject="910001",
        kind="settlement_conflict",
        decision="confirm",
        reason="t",
        evidence_ref="t",
        decided_by="t",
    )
    queue = identity_repair.adjudication_queue(rconn)
    assert len(queue["league_free_epoch_review"]) == 1

    bookkeeping = ib.record_adjudication(  # 链裁决记账：摘
        rconn,
        subject="910001",
        kind=ib.KIND_CATALOG_LINK,
        decision="confirm",
        reason="跨赛事候选经核非同场",
        evidence_ref="t",
        decided_by="t",
    )
    assert identity_repair.adjudication_queue(rconn)["league_free_epoch_review"] == []

    # 修订为 force_link 到候选：重建后行 linked（人工链），族保持空
    ib.record_adjudication(
        rconn,
        subject="910001",
        kind=ib.KIND_CATALOG_LINK,
        decision="force_link",
        sid="920001",
        reason="经核确为同场",
        evidence_ref="t",
        decided_by="t",
        supersedes=bookkeeping,
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "910001")
    assert (row["status"], row["sid"], row["tier"], row["strict"]) == (
        "linked",
        "920001",
        "manual",
        1,
    )
    assert identity_repair.adjudication_queue(rconn)["league_free_epoch_review"] == []
    rconn.close()


def test_daily_ledger_gates_see_the_epoch_cause(tmp_path: Path) -> None:
    """日账门：纪元门拦下的行是面行（处置账计入、不进处置差额），未处置计数
    与既有 ambiguous 同口径（过窗且无链裁决才计），具名原因进账。"""
    duck_con, store, _kickoff = _seed_league_free(tmp_path, 2)
    # 对照：同面一条正常的 tier1 直链
    seed_catalog(
        duck_con,
        "920002",
        home="东队",
        away="西队",
        kickoff="2017-04-10 20:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(
        store,
        "910002",
        home="东队",
        away="西队",
        league="瑞超",
        home_id=3,
        away_id=4,
        dates=["2017-04-10"],
        score="1:0",
    )
    _report, rconn = build(store, duck_con)
    ids = ib.bronze_id_sets(store)["ids"]
    disposal = ib.catalog_disposal_counts(rconn)
    assert ib.catalog_id_set(rconn) == ids == {"910001", "910002"}
    assert disposal["face_mids"] + disposal["skipped_mids"] == len(ids)  # 无处置差额
    assert disposal == {"face_mids": 2, "skipped_mids": 0}
    # 未处置口径同既有 ambiguous：有具名原因不等于已处置，过窗即计
    assert ib.unaccounted_miss_rows(rconn) == 1
    account = ib.alignment_account(rconn, table="jc_srct_catalog")
    assert account["ambiguous"] == 1
    assert account["causes"][ib.CAUSE_LEAGUE_FREE_EPOCH_CONFLICT] == 1
    ib.record_adjudication(
        rconn,
        subject="910001",
        kind=ib.KIND_CATALOG_LINK,
        decision="confirm",
        reason="t",
        evidence_ref="t",
        decided_by="t",
    )
    assert ib.unaccounted_miss_rows(rconn) == 0
    rconn.close()


# ---------------------------------------------------------------------------
# 普查读口与 CLI


def _seed_census(store: CorpusStore, duck_con: duckdb.DuckDBPyConnection) -> None:
    """高风险各型齐备的一面（各型的预期见 test_league_free_census）。"""

    seeded: set[str] = set()

    def pair(sid: str, mid: str, names: tuple[str, str], day: str, **jc: Any) -> None:
        """一场源T 行（sid 只种一次）+ 一笔认领它的官方 ID。"""
        if sid not in seeded:
            seeded.add(sid)
            seed_catalog(
                duck_con,
                sid,
                home=names[0],
                away=names[1],
                kickoff=f"{day} 20:00:00",
                league="瑞典超",
                home_goals=2,
                away_goals=1,
            )
        seed_jc(
            store,
            mid,
            home=names[0],
            away=names[1],
            league="瑞超",
            home_id=int(sid) % 1000,
            away_id=int(sid) % 1000 + 500,
            dates=[day],
            **jc,
        )

    # (a) 跨赛事兜底、位移 0 天：词表外标签、登记表内的对 → registered_family
    seed_catalog(
        duck_con,
        "920001",
        home="北队",
        away="南队",
        kickoff="2017-04-08 19:00:00",
        league="欧洲杯",
    )
    seed_jc(
        store,
        "910001",
        home="北队",
        away="南队",
        league="欧预赛",
        home_id=1,
        away_id=2,
        dates=["2017-04-08"],
    )
    # (b) 同 sid 多 ID 认领（两个官方 ID 同对阵同日）
    pair("920002", "910002", ("东队", "西队"), "2017-04-09")
    pair("920002", "910003", ("东队", "西队"), "2017-04-09")
    # (c) strict 且比分冲突（联赛门内直链不因比分审计降 strict）
    pair("920004", "910004", ("甲队", "乙队"), "2017-04-10", score="0:0")
    # (d) 反向探针链
    seed_catalog(
        duck_con,
        "920005",
        home="蓝月亮(中)",
        away="兵工厂",
        kickoff="2018-02-26 00:30:00",
        league="英联杯",
        home_goals=3,
        away_goals=0,
    )
    seed_jc(
        store,
        "910005",
        home="兵工厂",
        away="蓝月亮",
        league="英联赛杯",
        home_id=5,
        away_id=6,
        dates=["2018-02-26"],
        score="0:3",
    )
    # (e) 双挂 × 比分冲突（risks 叠加）
    pair("920006", "910006", ("丙队", "丁队"), "2017-04-11")
    pair("920006", "910007", ("丙队", "丁队"), "2017-04-11", score="3:1")
    # (f) 正常行（不进普查）
    pair("920008", "910008", ("戊队", "己队"), "2017-04-12")
    # (g) 开球纪元门拦下的行（ambiguous、不带 sid，不进普查）
    seed_catalog(
        duck_con,
        "920009",
        home="北队",
        away="南队",
        kickoff="2017-04-12 19:00:00",
        league="丹麦杯",
    )
    seed_jc(
        store,
        "910009",
        home="北队",
        away="南队",
        league="瑞超",
        home_id=7,
        away_id=8,
        dates=["2017-04-10"],
    )


_CENSUS_IDS = ["910001", "910002", "910003", "910004", "910005", "910006", "910007"]
_CENSUS_SUMMARY = {
    "rows": 7,
    "by_verdict": {
        "same_competition_label": 5,
        "registered_family": 1,
        "cross_label_unverified": 0,
        "epoch_conflict": 0,
        "reversed_neutral": 1,
    },
    "by_risks": {"dual_claim": 4, "score_conflict": 2, "adjudicated": 0},
}


def test_league_free_census(tmp_path: Path) -> None:
    """普查=高风险来源的并集（一 ID 一行），verdict 与 risks 各归其位。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    _seed_census(store, duck_con)
    _report, rconn = build(store, duck_con)
    assert v2row(rconn, "910009")["cause"] == ib.CAUSE_LEAGUE_FREE_EPOCH_CONFLICT
    census = ib.league_free_census(rconn)
    by_id = {row["jc_match_id"]: row for row in census}
    assert len(census) == len(by_id)  # 去重
    assert set(by_id) == {
        "910001",
        "910002",
        "910003",
        "910004",
        "910005",
        "910006",
        "910007",
    }
    assert [row["jc_match_id"] for row in census] == sorted(by_id)  # 定序
    assert by_id["910001"] == {
        "jc_match_id": "910001",
        "sid": "920001",
        "league_jc": "欧预赛",
        "league_srct": "欧洲杯",
        "season": "2016-17",
        "method": "name_day",
        "tier": "tier1",
        "status": "linked",
        "strict": 1,
        "score_check": "ok",
        "last_change_date": "2017-04-08",
        "kickoff_date": "2017-04-08",
        "drift_days": 0,
        "orientation": {"swap": False, "unknown": False},
        "risks": (),
        "verdict": "registered_family",
    }
    assert (by_id["910002"]["risks"], by_id["910002"]["verdict"]) == (
        ("dual_claim",),
        "same_competition_label",
    )
    assert (by_id["910004"]["risks"], by_id["910004"]["score_check"]) == (
        ("score_conflict",),
        "mismatch",
    )
    reversed_row = by_id["910005"]
    assert (reversed_row["verdict"], reversed_row["risks"]) == ("reversed_neutral", ())
    assert reversed_row["orientation"] == {"swap": True, "unknown": False}
    assert (by_id["910006"]["risks"], by_id["910007"]["risks"]) == (
        ("dual_claim",),
        ("dual_claim", "score_conflict"),
    )
    assert ib.league_free_census_summary(census) == {
        "rows": 7,
        "by_verdict": {
            "same_competition_label": 5,
            "registered_family": 1,
            "cross_label_unverified": 0,
            "epoch_conflict": 0,
            "reversed_neutral": 1,
        },
        "by_risks": {"dual_claim": 4, "score_conflict": 2, "adjudicated": 0},
    }
    rconn.close()


def test_census_epoch_conflict_verdict_and_label_synonyms(tmp_path: Path) -> None:
    """verdict 的归类序与同义标签：纪元冲突只对 league_free 行成立；联赛门内
    的窗内位移不算冲突；scope 名/日页原始标签经 leagues 同义归一后算同赛事。"""
    epoch = ib._census_verdict(
        league_free=True,
        reversed_neutral=False,
        drift_days=4,
        league_jc="瑞超",
        league_srct="挪威杯",
    )
    assert epoch == "epoch_conflict"
    in_league = ib._census_verdict(
        league_free=False,
        reversed_neutral=False,
        drift_days=4,
        league_jc="瑞超",
        league_srct="瑞典超",
    )
    assert in_league == "same_competition_label"
    assert ib.same_competition_label("瑞超", "瑞超")  # scope 名对 JC 名（同义归一）
    assert ib.same_competition_label("瑞超", "瑞典超")  # 日页原始标签对目标标签
    assert not ib.same_competition_label("瑞超", "瑞典女超")
    rconn = db.connect_research(":memory:")
    assert ib.league_free_census(rconn) == []
    assert ib.league_free_census_summary([]) == {
        "rows": 0,
        "by_verdict": dict.fromkeys(ib.CENSUS_VERDICTS, 0),
        "by_risks": dict.fromkeys(ib.CENSUS_RISKS, 0),
    }
    rconn.close()


def test_cli_league_free_census_writes_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI --league-free-census：逐 ID JSONL 落盘，计数进报告；不给该参数时
    报告与接入前一致（无 league_free_census 键、不落文件）。"""
    from goalx_backend import cli

    # CLI 按约定路径开 corpus.duckdb：同一份 day_catalog 落成文件库（只读打开）
    corpus_db = tmp_path / "duckdb" / "corpus.duckdb"
    corpus_db.parent.mkdir(parents=True)
    store = CorpusStore(tmp_path)
    store.ensure_tree()
    file_con = duckdb.connect(str(corpus_db))
    create_catalog_table(file_con)
    _seed_census(store, file_con)
    file_con.close()

    run_db = tmp_path / "goalx.db"
    conn = db.connect(run_db)
    db.migrate(conn)
    conn.close()
    research = tmp_path / "research.db"
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path))
    monkeypatch.setenv("GOALX_DB_PATH", str(run_db))
    monkeypatch.setenv("GOALX_RESEARCH_DB_PATH", str(research))

    census_path = tmp_path / "evidence" / "census.jsonl"
    args = ["srct-identity-reconcile", "--db", str(research)]
    assert cli.main([*args, "--league-free-census", str(census_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    lines = census_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["jc_match_id"] for line in lines] == _CENSUS_IDS
    assert json.loads(lines[3])["risks"] == ["score_conflict"]  # tuple 落 JSON 为数组
    assert payload["league_free_census"] == _CENSUS_SUMMARY
    assert payload["build"]["mode"] == "build"

    # 不给该参数：行为与接入前完全一致（第二轮指纹未变=noop）
    assert cli.main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "league_free_census" not in payload
    assert payload["build"]["mode"] == "noop"
    assert not (tmp_path / "evidence" / "silent.jsonl").exists()
